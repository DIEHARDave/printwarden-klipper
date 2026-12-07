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
GATE_POLL = 0.1          # seconds between checks for the server's answer
HELLO_RETRY = 60.0       # seconds before saying hello again after a failure
# Print start commands, outermost first. Zmod: Moonraker's print start runs
# _ZSDCARD_PRINT_FILE (MD5 check, IFS color map, homing), which later runs
# SDCARD_PRINT_FILE (more homing, then Klipper's). Snapmaker U1: Snapmaker
# Orca, the Snapmaker app and Moonraker's start_print_advanced start with
# SDCARD_PRINT_FILE_WITH_PARAMETERS (tool map, flow calibration, filament
# info). The first one that runs asks the server; the ones it runs in turn
# pass straight through.
START_COMMANDS = ("_ZSDCARD_PRINT_FILE", "SDCARD_PRINT_FILE_WITH_PARAMETERS", "SDCARD_PRINT_FILE")
PROMPT_TITLE = "PrintWarden"
CAMERA_SETTLE = 1.5      # seconds after a Z move before the picture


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
        # Z moves for PRINTWARDEN_BED_EMPTY Z= and PRINTWARDEN_CHECK Z=, in mm/s
        self.z_speed = config.getfloat("z_speed", 10.0, minval=1.0, maxval=50.0)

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
        # Bed check at print start: idle, checking, or held (the print waits before
        # it starts, nothing homed, heated or moved, until it is started or dropped)
        self.gate = "idle"
        self.gate_message = ""
        self.gate_result = ""
        self.gate_since = 0.0
        self._held = None          # the print start line being held
        self._skip_next = False
        self._starting = 0         # > 0 while a checked or released start runs
        self._orig_start = {}      # start command -> the handler it replaced
        self._hello_timer = None
        self._orig_resume = None
        self._hello_lock = threading.Lock()
        # A printer screen (the PrintWarden HelixScreen plugin) that shows the bed
        # check and the detection alerts itself holds a lease. While it lasts, no
        # action:prompt is sent, and the server sends its alerts here instead of to
        # the console.
        self._screen = ""
        self._screen_until = 0.0
        self._prompt_open = False
        # The server's last detection alert, for the screen (None = nothing to show)
        self.alert = None
        self._alert_id = 0

        self.printer.register_event_handler("klippy:connect", self._handle_connect)
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        for cmd in ("STATUS", "SET", "PAIR", "UNPAIR", "BED_OK", "CANCEL", "BED_EMPTY", "CHECK"):
            self.gcode.register_command("PRINTWARDEN_" + cmd,
                                        getattr(self, "cmd_PRINTWARDEN_" + cmd),
                                        desc=getattr(self, "cmd_PRINTWARDEN_%s_help" % cmd))
        webhooks = self.printer.lookup_object("webhooks", None)
        if webhooks is not None:
            # printer.printwarden.screen and .alert through Moonraker: no line in the
            # Mainsail or Fluidd console, and no wait on the G-code queue
            webhooks.register_endpoint("printwarden/screen", self._ep_screen)
            webhooks.register_endpoint("printwarden/alert", self._ep_alert)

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
        self._wrap_commands()
        self.hello()

    def _wrap_commands(self):
        """Wrap the print start commands (START_COMMANDS) and RESUME, whatever
        registered them (Klipper, or a firmware macro that renamed Klipper's):
        every print Moonraker starts goes through one of them, before anything
        heats or moves."""
        handlers = getattr(self.gcode, "ready_gcode_handlers", {})
        for name in START_COMMANDS:
            if name in handlers and name not in self._orig_start:
                self._orig_start[name] = self.gcode.register_command(name, None)
                self.gcode.register_command(
                    name, lambda gcmd, name=name: self.cmd_print_start(name, gcmd),
                    desc="Start a print; PrintWarden checks the bed first")
        if "RESUME" in handlers and self._orig_resume is None:
            self._orig_resume = self.gcode.register_command("RESUME", None)
            self.gcode.register_command("RESUME", self.cmd_RESUME,
                                        desc="Resume the print (or start the one PrintWarden"
                                             " is holding)")
        if not self._orig_start:
            logging.warning("printwarden: no SDCARD_PRINT_FILE: no bed check at print start")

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
            "capabilities": ["status", "gate"],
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

    def _post(self, url, body, timeout=HELLO_TIMEOUT):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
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
            # Often the network isn't up yet when Klipper starts: try again.
            if self._hello_timer is None and self.server:
                self._hello_timer = self.reactor.register_timer(
                    self._hello_again, self.reactor.monotonic() + HELLO_RETRY)

    def _hello_again(self, eventtime):
        self.reactor.unregister_timer(self._hello_timer)
        self._hello_timer = None
        if not self.server_ok:
            self.hello()
        return self.reactor.NEVER

    # --- bed check at print start ---

    def ask_gate(self, filename, extra=None):
        """Ask the server about the bed. Returns (ok, answer, error)."""
        body = {"printer_name": self.printer_name, "file": filename, "version": VERSION}
        body.update(extra or {})
        return self._ask("/api/plugin/gate", body)

    def _ask(self, path, body):
        """POST to the server, waiting in Klipper's reactor (like G4) so Klipper
        stays responsive. Returns (ok, answer, error)."""
        url = self.server + path
        box = {}
        done = threading.Event()

        def run():
            box["r"] = self._post(url, body, timeout=self.timeout)
            done.set()

        threading.Thread(target=run, name="printwarden-gate", daemon=True).start()
        end = self.reactor.monotonic() + self.timeout + 1.0
        while not done.is_set():
            now = self.reactor.monotonic()
            if now >= end:
                return False, {}, "no answer in %.0f s" % self.timeout
            self.reactor.pause(now + GATE_POLL)
        return box["r"]

    # --- the bed's height, for pictures and checks taken with the bed in view ---

    def _toolhead_z(self):
        """The bed's Z when Z is homed, else None."""
        toolhead = self.printer.lookup_object("toolhead")
        if "z" not in toolhead.get_status(self.reactor.monotonic()).get("homed_axes", ""):
            return None
        return float(toolhead.get_position()[2])

    def _printing(self):
        stats = self.printer.lookup_object("print_stats", None)
        if stats is None:
            return False
        return stats.get_status(self.reactor.monotonic()).get("state") in ("printing", "paused")

    def _print_file(self):
        stats = self.printer.lookup_object("print_stats", None)
        if stats is None:
            return ""
        return str(stats.get_status(self.reactor.monotonic()).get("filename") or "")

    def _move_z(self, z, home):
        """Move the bed to Z (absolute), homing first when Z isn't homed and home is
        set. Returns False when Z isn't homed and home isn't set."""
        if self._toolhead_z() is None:
            if not home:
                return False
            self.gcode.run_script_from_command("G28")
        self.gcode.run_script_from_command(
            "SAVE_GCODE_STATE NAME=printwarden_z\nG90\nG1 Z%.3f F%d\nM400\n"
            "RESTORE_GCODE_STATE NAME=printwarden_z" % (z, self.z_speed * 60))
        # Let the camera catch up with the bed (its stream lags a little)
        self.reactor.pause(self.reactor.monotonic() + CAMERA_SETTLE)
        return True

    cmd_PRINTWARDEN_BED_EMPTY_help = ("The bed is empty: save the camera picture on PrintWarden"
                                      " [PLATE=<name>] [Z=<height>: home if needed, move there first]")

    def cmd_PRINTWARDEN_BED_EMPTY(self, gcmd):
        if not self.server:
            raise gcmd.error("PrintWarden: not paired with a server (PRINTWARDEN_PAIR)")
        if self._printing():
            raise gcmd.error("PrintWarden: not during a print")
        plate = re.sub(r"[^\w .+-]", "", gcmd.get("PLATE", ""))[:40].strip()
        z = gcmd.get_float("Z", None, minval=0.0)
        if z is not None:
            # The bed is empty (that's what this says), so homing and moving are safe
            gcmd.respond_info("PrintWarden: moving the bed to Z=%g" % z)
            self._move_z(z, home=True)
        gcmd.respond_info("PrintWarden: saving the empty bed...")
        ok, answer, err = self._ask("/api/plugin/bed-empty", {
            "printer_name": self.printer_name, "plate": plate, "z": z, "version": VERSION})
        if not ok or not answer.get("ok"):
            raise gcmd.error("PrintWarden: could not save the empty bed: %s"
                             % (answer.get("error") or err or "no answer"))
        what = ", ".join(x for x in (plate, "Z=%g" % z if z is not None else "") if x)
        gcmd.respond_info("PrintWarden: empty bed saved%s; %d empty-bed pictures%s"
                          % (" (%s)" % what if what else "", answer.get("refs", 0),
                             "" if answer.get("area") else
                             ". Draw the bed area on PrintWarden's page (Bed check)"))

    cmd_PRINTWARDEN_CHECK_help = ("Check the bed now (for the start G-code): [Z=<height>: move"
                                  " there first, when homed]; stops the print if it isn't clear")

    def cmd_PRINTWARDEN_CHECK(self, gcmd):
        z = gcmd.get_float("Z", None, minval=0.0)
        stage = re.sub(r"[^\w-]", "", gcmd.get("STAGE", "check"))[:40] or "check"
        if not self.server:
            gcmd.respond_info("PrintWarden: not paired, so the bed wasn't checked")
            return
        explicit = False
        if z is not None:
            if self._move_z(z, home=False):
                explicit = True
            else:
                gcmd.respond_info("PrintWarden: Z isn't homed, so the bed stays where it is"
                                  " for this check")
        self.gate, self.gate_since, self.gate_message = "checking", time.time(), ""
        gcmd.respond_info("PrintWarden: checking the bed%s..." % (" at Z=%g" % z if explicit else ""))
        try:
            ok, answer, err = self.ask_gate(self._print_file(), {
                "stage": stage, "z": z if explicit else self._toolhead_z(),
                "explicit_z": explicit})
        finally:
            self.gate = "idle"
        self.server_checked = time.time()
        if ok:
            self.server_ok, self.last_error = True, ""
            action = str(answer.get("action", "continue")).lower()
            self.gate_result = str(answer.get("result", ""))[:40]
            message = str(answer.get("message", ""))[:300]
            if action not in ("stop", "pause"):
                if message:
                    gcmd.respond_info("PrintWarden: " + message)
                return
            message = message or "The bed may not be clear."
        else:
            self.server_ok, self.last_error = False, err
            self.gate_result = "unreachable"
            if self.setting("unreachable")[0] != "pause":
                gcmd.respond_info("PrintWarden could not be reached (%s): bed not checked,"
                                  " the print continues." % err)
                return
            message = "PrintWarden could not be reached (%s), so the bed was not checked." % err
        self._stop(gcmd, message)

    def _stop(self, gcmd, message):
        """Stop the running print from inside its start: an error ends the file and
        every macro running it, so nothing after the check runs (a pause would let
        the rest of the start macro run)."""
        self.gate_message = message
        if not self._printing():
            gcmd.respond_info("PrintWarden: %s (No print running, so nothing was stopped.)"
                              % message)
            return
        logging.info("printwarden: stopping the print: %s", message)
        try:
            self.gcode.run_script_from_command("TURN_OFF_HEATERS")
        except Exception:
            logging.exception("printwarden: TURN_OFF_HEATERS failed")
        raise gcmd.error("PrintWarden stopped the print: %s Clear the bed and start it again."
                         % message)

    def _run_start(self, name, gcmd):
        """Run the start command it replaced; start commands it runs in turn pass
        through without a second check."""
        self._starting += 1
        try:
            self._orig_start[name](gcmd)
        finally:
            self._starting -= 1

    def cmd_print_start(self, name, gcmd):
        if self._starting:
            self._orig_start[name](gcmd)   # inside a start that was checked already
            return
        if self.gate == "held":
            self._gate_clear()         # a new print replaces the one being held
        self.alert = None              # alerts were about the last print
        if self._skip_next or not self.server:
            if self._skip_next:
                gcmd.respond_info("PrintWarden: bed check skipped for this print")
            self._skip_next = False
            self._run_start(name, gcmd)
            return
        filename = gcmd.get("FILENAME", "")
        self.gate, self.gate_since, self.gate_message = "checking", time.time(), ""
        gcmd.respond_info("PrintWarden: checking the bed...")
        try:
            ok, answer, err = self.ask_gate(filename)
        finally:
            self.gate = "idle"
        self.server_checked = time.time()
        if ok:
            self.server_ok, self.last_error = True, ""
            action = str(answer.get("action", "continue")).lower()
            self.gate_result = str(answer.get("result", ""))[:40]
            message = str(answer.get("message", ""))[:300]
            if action != "pause":
                if message:
                    gcmd.respond_info("PrintWarden: " + message)
                self._run_start(name, gcmd)
                return
            message = message or "The bed may not be clear."
        else:
            self.server_ok, self.last_error = False, err
            self.gate_result = "unreachable"
            if self.setting("unreachable")[0] != "pause":
                gcmd.respond_info("PrintWarden could not be reached (%s): bed not checked,"
                                  " the print continues." % err)
                self._run_start(name, gcmd)
                return
            message = "PrintWarden could not be reached (%s), so the bed was not checked." % err
        self._hold(name, gcmd, message)

    def _hold(self, name, gcmd, message):
        """Hold the print before it starts: not even the start macro runs, so nothing
        homes, heats or moves (Zmod's print start homes and lifts Z before the file
        starts, and the AD5X homes Z on the bed). Resume starts it as asked."""
        raw = ""
        try:
            raw = gcmd.get_raw_command_parameters()
        except AttributeError:
            pass
        if not raw.strip():
            raw = " ".join('%s="%s"' % (k, v) for k, v in gcmd.get_command_parameters().items())
        self._held = (name + " " + raw.strip()).strip()
        self.gate, self.gate_since, self.gate_message = "held", time.time(), message
        logging.info("printwarden: print held before its start: %s", message)
        gcmd.respond_info("PrintWarden: %s The print waits until you check the bed:"
                          " RESUME or PRINTWARDEN_BED_OK starts it, PRINTWARDEN_CANCEL drops it."
                          % message)
        self._prompt(message + " Check the bed, then start the print or cancel it.")

    def _prompt(self, message):
        """A dialog with the two choices, in Mainsail, Fluidd and HelixScreen. Not
        sent while a screen holds the lease: it shows the hold itself, from gate
        and gate_message."""
        if self._screen_active():
            return
        self._prompt_open = True
        raw = self.gcode.respond_raw
        raw("// action:prompt_begin %s" % PROMPT_TITLE)
        raw("// action:prompt_text %s" % message.replace("\n", " "))
        raw("// action:prompt_footer_button Cancel print|PRINTWARDEN_CANCEL|error")
        raw("// action:prompt_footer_button Bed is clear, start|PRINTWARDEN_BED_OK|primary")
        raw("// action:prompt_show")

    def _prompt_end(self):
        if self._prompt_open:
            self.gcode.respond_raw("// action:prompt_end")
            self._prompt_open = False

    def _gate_clear(self):
        self._prompt_end()
        self.gate, self.gate_message, self._held = "idle", "", None

    # --- printer screen: lease and alerts ---

    def _screen_active(self, eventtime=None):
        if eventtime is None:
            eventtime = self.reactor.monotonic()
        return bool(self._screen) and eventtime < self._screen_until

    def _ep_screen(self, web_request):
        """printer.printwarden.screen {client, lease}: a printer screen shows the
        bed check and the alerts for LEASE seconds and renews it while it runs.
        Lease 0 hands them back (a held print gets its web prompt again)."""
        client = str(web_request.get_str("client", "screen")).strip()[:40] or "screen"
        lease = web_request.get_float("lease", 300.0)
        if not 0.0 <= lease <= 3600.0:
            raise self.printer.command_error("PrintWarden: lease must be 0 to 3600 seconds")
        if lease <= 0.0:
            if client == self._screen:
                self._screen, self._screen_until = "", 0.0
                if self.gate == "held":
                    self._prompt(self.gate_message
                                 + " Check the bed, then start the print or cancel it.")
        else:
            self._screen = client
            self._screen_until = self.reactor.monotonic() + lease
            self._prompt_end()         # a web prompt already up moves to the screen
        web_request.send({"screen": self._screen})

    def _ep_alert(self, web_request):
        """printer.printwarden.alert: the server hands the screen a detection alert
        (title, text, severity info|warning|error, paused, kind), or the screen
        clears it (clear=<id> or clear=all). A new alert replaces the one before,
        so alerts never stack up on the screen."""
        clear = str(web_request.get("clear", ""))
        if clear:
            if self.alert is not None and clear in ("all", str(self.alert["id"])):
                self.alert = None
            web_request.send({"alert": self.alert})
            return
        severity = str(web_request.get("severity", "warning"))
        if severity not in ("info", "warning", "error"):
            severity = "warning"
        self._alert_id += 1
        self.alert = {
            "id": self._alert_id,
            "title": str(web_request.get("title", "PrintWarden")).strip()[:200],
            "text": str(web_request.get("text", "")).strip()[:1000],
            "severity": severity,
            "kind": str(web_request.get("kind", ""))[:40],
            "paused": str(web_request.get("paused", "0")).lower() in ("1", "true"),
            "time": time.time(),
        }
        logging.info("printwarden: alert for the screen: %s", self.alert["title"])
        web_request.send({"alert": self.alert})

    def _release(self, gcmd):
        held = self._held
        self._gate_clear()
        gcmd.respond_info("PrintWarden: starting the print")
        self._starting += 1
        try:
            self.gcode.run_script_from_command(held)
        finally:
            self._starting -= 1

    def cmd_RESUME(self, gcmd):
        if self.gate == "held":
            self._release(gcmd)
            return
        self._orig_resume(gcmd)

    cmd_PRINTWARDEN_BED_OK_help = ("The bed is clear: start the print PrintWarden is holding,"
                                   " or skip the check for the next print")

    def cmd_PRINTWARDEN_BED_OK(self, gcmd):
        if self.gate == "held":
            self._release(gcmd)
            return
        self._skip_next = True
        gcmd.respond_info("PrintWarden: the next print starts without a bed check")

    cmd_PRINTWARDEN_CANCEL_help = "Drop the print PrintWarden is holding"

    def cmd_PRINTWARDEN_CANCEL(self, gcmd):
        if self.gate != "held":
            gcmd.respond_info("PrintWarden: no print is being held")
            return
        self._gate_clear()
        gcmd.respond_info("PrintWarden: print cancelled before it started")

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
            "gate_message": self.gate_message,
            "gate_result": self.gate_result,
            "gate_since": self.gate_since,
            # The printer screen holding the lease ("" = none), and the alert it shows
            "screen": self._screen if self._screen_active(eventtime) else "",
            "alert": self.alert,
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
