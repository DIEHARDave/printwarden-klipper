# PrintWarden printer plugin: the printer side of PrintWarden
# (https://github.com/DIEHARDave/PrintWarden).
#
# The PrintWarden server watches the printer from outside, through Moonraker
# and the camera. This module covers what only the printer can do: run code
# at a fixed point in a print and talk to the server while doing so. This
# first version is the skeleton: settings, pairing with the server, and a
# status object (printer.printwarden) for the server and the web UIs.
#
# Klipper does not reload this file on RESTART: after an update, restart the
# Klipper service (or reboot the printer).
#
# Standard library only, Python 3.7 and later: it runs on Zmod, Kiln OS, the
# FLSUN T1 and the Snapmaker U1, where pip packages are hard to install.
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request

VERSION = "0.1.0-dev"

# What to do when the server can't be reached at a print start. Words, not
# numbers: the setting explains itself in variables.cfg, and a new mode is a
# new word. The first is the default.
UNREACHABLE_MODES = ("continue", "pause")
VARIABLE_PREFIX = "printwarden_"
SETTINGS = {
    # name: (allowed words, default)
    "unreachable": (UNREACHABLE_MODES, "continue"),
}

STATE_FILE = "printwarden.json"
NAME_RE = re.compile(r"^[\w][\w .-]{0,62}$")
URL_RE = re.compile(r"^https?://[^\s/?#]+(:\d+)?(/[^\s?#]*)?$")
HELLO_TIMEOUT = 5.0


def detect_platform():
    """Which firmware this is, from paths each one has. Used in status and in
    the hello to the server; nothing in the plugin depends on it yet."""
    checks = (
        ("zmod", "/usr/data/zmod"),
        ("kiln", "/data/ad5x"),
        ("snapmaker_u1", "/usr/local/share/firmware-config"),
        ("flsun", "/home/pi/flsun_func"),
    )
    for name, path in checks:
        if os.path.exists(path):
            return name
    return "klipper"


class PrintWarden:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        self.name = config.get_name()
        # Options in [printwarden]: the fallback for each setting, and for
        # printers that are set up by hand instead of paired.
        self.cfg_server = config.get("server", "").strip().rstrip("/")
        self.cfg_printer_name = config.get("printer_name", "").strip()
        self.cfg_settings = {}
        for key, (words, _default) in SETTINGS.items():
            value = config.get(key, "").strip().lower()
            if value and value not in words:
                raise config.error("[printwarden] %s: %r is not one of %s"
                                   % (key, value, ", ".join(words)))
            if value:
                self.cfg_settings[key] = value
        self.timeout = config.getfloat("timeout", 20.0, minval=2.0, maxval=120.0)

        config_file = self.printer.get_start_args().get("config_file", "")
        self.state_path = os.path.join(os.path.dirname(os.path.abspath(config_file))
                                       if config_file else os.getcwd(), STATE_FILE)
        self.state = self._load_state()
        self.platform = detect_platform()
        self.save_variables = None

        # What the server last said; None = not asked yet
        self.server_ok = None
        self.server_checked = 0.0
        self.server_info = {}
        self.last_error = ""
        self.gate = "idle"
        self._hello_lock = threading.Lock()

        self.printer.register_event_handler("klippy:connect", self._handle_connect)
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        for cmd in ("STATUS", "SET", "PAIR", "UNPAIR"):
            self.gcode.register_command("PRINTWARDEN_" + cmd,
                                        getattr(self, "cmd_PRINTWARDEN_" + cmd),
                                        desc=getattr(self, "cmd_PRINTWARDEN_%s_help" % cmd))

    # --- state file (pairing, and settings on printers without [save_variables]) ---

    def _load_state(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            logging.warning("printwarden: could not read %s: %s", self.state_path, e)
            return {}

    def _save_state(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=1, sort_keys=True)
            f.write("\n")
        os.replace(tmp, self.state_path)

    # --- settings ---

    def setting(self, key):
        """(value, where it came from) for one setting. Order: variables.cfg
        ([save_variables]), else this plugin's state file, then the
        [printwarden] option, then the default. A value that isn't one of the
        allowed words is skipped with a warning in the log."""
        words, default = SETTINGS[key]
        candidates = []
        if self.save_variables is not None:
            variables = getattr(self.save_variables, "allVariables", None) or {}
            candidates.append((variables.get(VARIABLE_PREFIX + key), "variables.cfg"))
        else:
            candidates.append(((self.state.get("settings") or {}).get(key), STATE_FILE))
        candidates.append((self.cfg_settings.get(key), "[printwarden]"))
        for value, source in candidates:
            if value is None:
                continue
            value = str(value).strip().lower()
            if value in words:
                return value, source
            logging.warning("printwarden: %s in %s is %r, not one of %s; ignored",
                            key, source, value, ", ".join(words))
        return default, "default"

    def set_setting(self, gcmd, key, value):
        words, _default = SETTINGS[key]
        value = value.strip().lower()
        if value not in words:
            raise gcmd.error("%s must be one of: %s" % (key.upper(), ", ".join(words)))
        if self.save_variables is not None:
            # SAVE_VARIABLE reads the value as a Python literal: the quotes
            # make it a string, so users never have to type them.
            self.gcode.run_script_from_command(
                "SAVE_VARIABLE VARIABLE=%s%s VALUE='\"%s\"'" % (VARIABLE_PREFIX, key, value))
            return "variables.cfg"
        self.state.setdefault("settings", {})[key] = value
        self._save_state()
        return STATE_FILE

    # --- pairing ---

    @property
    def server(self):
        return (self.state.get("server") or self.cfg_server or "").rstrip("/")

    @property
    def printer_name(self):
        return self.state.get("printer_name") or self.cfg_printer_name

    # --- events ---

    def _handle_connect(self):
        self.save_variables = self.printer.lookup_object("save_variables", None)

    def _handle_ready(self):
        self.hello()

    # --- talking to the server ---

    def hello(self):
        """Tell the server this plugin is here (version, firmware, settings),
        in a thread: Klipper never waits on the network. The answer lands in
        the status object."""
        if not self.server:
            self.server_ok, self.last_error = None, ""
            return
        if not self._hello_lock.acquire(blocking=False):
            return      # one already running
        body = {
            "printer_name": self.printer_name, "version": VERSION, "platform": self.platform,
            "settings": {k: self.setting(k)[0] for k in SETTINGS},
            "capabilities": ["status"],
        }
        url = self.server + "/api/plugin/hello"

        def run():
            try:
                ok, info, err = self._post(url, body)
            finally:
                self._hello_lock.release()
            self.reactor.register_async_callback(
                lambda et: self._hello_done(ok, info, err))

        threading.Thread(target=run, name="printwarden-hello", daemon=True).start()

    def _post(self, url, body):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=HELLO_TIMEOUT) as resp:
                raw = resp.read(65536)
            try:
                info = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                info = {}
            return True, info if isinstance(info, dict) else {}, ""
        except urllib.error.HTTPError as e:
            return False, {}, "HTTP %d" % e.code
        except (urllib.error.URLError, OSError, ValueError) as e:
            reason = getattr(e, "reason", None) or e
            return False, {}, str(reason) or type(e).__name__

    def _hello_done(self, ok, info, err):
        self.server_ok, self.server_info, self.last_error = ok, info, err
        self.server_checked = time.time()
        if ok:
            logging.info("printwarden: server %s answered", self.server)
            # Paired without a name: the server found the printer by its address and
            # says which one it is. Keep that, so the next hello names it.
            name = str(info.get("printer_name") or "")
            if name and not self.printer_name and NAME_RE.match(name):
                self.state["printer_name"] = name
                try:
                    self._save_state()
                except OSError as e:
                    logging.warning("printwarden: could not save %s: %s", self.state_path, e)
        else:
            logging.warning("printwarden: server %s could not be reached: %s", self.server, err)

    # --- status (printer.printwarden) ---

    def get_status(self, eventtime=None):
        settings = {}
        sources = {}
        for key in SETTINGS:
            settings[key], sources[key] = self.setting(key)
        return {
            "version": VERSION,
            "platform": self.platform,
            "paired": bool(self.server),
            "server": self.server,
            "printer_name": self.printer_name,
            "server_ok": self.server_ok,
            "server_checked": self.server_checked,
            "last_error": self.last_error,
            "gate": self.gate,
            "settings": settings,
            "setting_sources": sources,
        }

    # --- commands ---

    cmd_PRINTWARDEN_STATUS_help = "Show the PrintWarden plugin's state and settings"

    def cmd_PRINTWARDEN_STATUS(self, gcmd):
        st = self.get_status()
        if not st["paired"]:
            server = "not paired (PrintWarden pairs itself, or PRINTWARDEN_PAIR SERVER=...)"
        elif st["server_ok"] is None:
            server = "%s, not asked yet" % st["server"]
        elif st["server_ok"]:
            server = "%s, answered %s" % (st["server"], time.strftime(
                "%H:%M:%S", time.localtime(st["server_checked"])))
        else:
            server = "%s, NOT reached: %s" % (st["server"], st["last_error"])
        lines = ["PrintWarden plugin %s (%s)" % (VERSION, self.platform),
                 "Server: " + server]
        if st["printer_name"]:
            lines.append("Printer name on the server: " + st["printer_name"])
        for key in SETTINGS:
            lines.append("%s: %s (from %s)" % (key, st["settings"][key],
                                              st["setting_sources"][key]))
        gcmd.respond_info("\n".join(lines))

    cmd_PRINTWARDEN_SET_help = "Change a PrintWarden setting, e.g. UNREACHABLE=pause"

    def cmd_PRINTWARDEN_SET(self, gcmd):
        changed = []
        for key in SETTINGS:
            value = gcmd.get(key.upper(), None)
            if value is None:
                continue
            where = self.set_setting(gcmd, key, value)
            changed.append("%s = %s (saved in %s)" % (key, value.strip().lower(), where))
        if not changed:
            raise gcmd.error("Nothing to set. Settings: %s" % ", ".join(
                "%s=%s" % (k.upper(), "|".join(w)) for k, (w, _d) in SETTINGS.items()))
        gcmd.respond_info("\n".join(changed))
        self.hello()

    cmd_PRINTWARDEN_PAIR_help = "Pair with a PrintWarden server: SERVER=http://host:8095 NAME=<printer>"

    def cmd_PRINTWARDEN_PAIR(self, gcmd):
        server = gcmd.get("SERVER").strip().rstrip("/")
        if not URL_RE.match(server):
            raise gcmd.error("SERVER must look like http://192.168.1.10:8095")
        name = gcmd.get("NAME", "").strip()
        if name and not NAME_RE.match(name):
            raise gcmd.error("NAME: letters, digits, space, '.', '-' and '_' only")
        self.state["server"] = server
        if name:
            self.state["printer_name"] = name
        self.state["paired_at"] = time.time()
        self._save_state()
        self.server_ok, self.last_error = None, ""
        gcmd.respond_info("PrintWarden: paired with %s%s" % (
            server, " as %s" % name if name else ""))
        self.hello()

    cmd_PRINTWARDEN_UNPAIR_help = "Forget the PrintWarden server"

    def cmd_PRINTWARDEN_UNPAIR(self, gcmd):
        for key in ("server", "printer_name", "paired_at"):
            self.state.pop(key, None)
        self._save_state()
        self.server_ok, self.server_info, self.last_error = None, {}, ""
        msg = "PrintWarden: unpaired"
        if self.cfg_server:
            msg += " (the server in [printwarden] still applies: %s)" % self.cfg_server
        gcmd.respond_info(msg)


def load_config(config):
    return PrintWarden(config)
