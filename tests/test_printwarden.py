"""Tests for printwarden.py with small stand-ins for Klipper's objects."""

import ast
import shlex
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import printwarden  # noqa: E402


class ConfigError(Exception):
    pass


class GcodeError(Exception):
    pass


class FakeReactor:
    NEVER = 9e99

    def __init__(self):
        self.callbacks = []
        self.timers = []

    def monotonic(self):
        return time.monotonic()

    def pause(self, waketime):
        time.sleep(max(0.0, min(0.05, waketime - time.monotonic())))

    def register_timer(self, cb, when):
        self.timers.append(cb)
        return cb

    def unregister_timer(self, timer):
        self.timers.remove(timer)

    def register_async_callback(self, cb):
        self.callbacks.append(cb)

    def run_callbacks(self, wait=3.0):
        end = time.time() + wait
        while not self.callbacks and time.time() < end:
            time.sleep(0.02)
        while self.callbacks:
            self.callbacks.pop(0)(0)


class FakeSaveVariables:
    def __init__(self):
        self.allVariables = {}


class FakeGcode:
    def __init__(self, printer):
        self.printer = printer
        self.commands = {}
        self.ready_gcode_handlers = self.commands
        self.scripts = []
        self.raw = []

    def register_command(self, name, func, desc=None):
        old = self.commands.pop(name, None)
        if func is not None:
            self.commands[name] = func
        return old

    def respond_raw(self, msg):
        self.raw.append(msg)

    def run_script_from_command(self, script):
        self.scripts.append(script)
        # Homing and Z moves, as far as the toolhead stand-in needs them
        th = self.printer.objects.get("toolhead")
        for line in script.split("\n"):
            if line == "G28":
                th.homed = "xyz"
            elif line.startswith("G1 Z"):
                th.pos[2] = float(line.split()[1][1:])
        name, _, raw = script.partition(" ")
        if name in self.commands and "PRINT_FILE" in name:
            # Klipper splits extended parameters like a shell (quotes kept together)
            params = dict(p.split("=", 1) for p in shlex.split(raw))
            self.commands[name](FakeGcmd(_raw=raw, **params))
            return
        if not script.startswith("SAVE_VARIABLE"):
            return
        # What Klipper's SAVE_VARIABLE does with VALUE
        parts = dict(p.split("=", 1) for p in script.split(" ")[1:])
        sv = self.printer.objects["save_variables"]
        sv.allVariables[parts["VARIABLE"]] = ast.literal_eval(ast.literal_eval(parts["VALUE"]))


class FakePauseResume:
    def __init__(self, stats):
        self.stats = stats
        self.is_paused = False
        self.calls = []

    def cmd_PAUSE(self, gcmd):
        self.calls.append("pause")
        self.is_paused = True
        self.stats.state = "paused"

    def send_resume_command(self):
        self.calls.append("resume")
        self.stats.state = "printing"


class FakeStats:
    state = "standby"
    filename = ""

    def get_status(self, eventtime):
        return {"state": self.state, "filename": self.filename}


class FakeToolhead:
    def __init__(self):
        self.homed = ""
        self.pos = [0.0, 0.0, 0.0, 0.0]

    def get_status(self, eventtime):
        return {"homed_axes": self.homed}

    def get_position(self):
        return list(self.pos)


class FakePrinter:
    def __init__(self, config_file, save_variables=True):
        self.reactor = FakeReactor()
        self.objects = {}
        self.gcode = FakeGcode(self)
        self.objects["gcode"] = self.gcode
        self.objects["print_stats"] = FakeStats()
        self.objects["toolhead"] = FakeToolhead()
        self.objects["pause_resume"] = FakePauseResume(self.objects["print_stats"])
        self.objects["webhooks"] = FakeWebhooks()
        self.started = []
        self.resumed = []
        self.gcode.commands["SDCARD_PRINT_FILE"] = lambda g: self._start(g)
        self.gcode.commands["RESUME"] = lambda g: self.resumed.append(g)
        if save_variables:
            self.objects["save_variables"] = FakeSaveVariables()
        self.handlers = {}
        self.config_file = config_file

    def _start(self, gcmd):
        self.started.append(gcmd.get("FILENAME"))
        self.objects["print_stats"].state = "printing"

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def register_event_handler(self, event, cb):
        self.handlers[event] = cb

    def get_start_args(self):
        return {"config_file": self.config_file}

    def fire(self, event):
        self.handlers[event]()


class FakeWebhooks:
    def __init__(self):
        self.endpoints = {}

    def register_endpoint(self, path, cb):
        self.endpoints[path] = cb


class FakeWebRequest:
    def __init__(self, **params):
        self.params = params
        self.result = None

    def get(self, key, default=None):
        return self.params.get(key, default)

    def get_str(self, key, default=None):
        return str(self.params.get(key, default))

    def get_float(self, key, default=None):
        return float(self.params.get(key, default))

    def send(self, data):
        self.result = data


def call(printer, path, **params):
    req = FakeWebRequest(**params)
    printer.objects["webhooks"].endpoints[path](req)
    return req.result


class FakeConfig:
    error = ConfigError

    def __init__(self, printer, options=None):
        self.printer = printer
        self.options = options or {}

    def get_printer(self):
        return self.printer

    def get_name(self):
        return "printwarden"

    def get(self, key, default=None):
        return self.options.get(key, default)

    def getfloat(self, key, default=None, minval=None, maxval=None):
        return float(self.options.get(key, default))


class FakeGcmd:
    error = GcodeError

    def __init__(self, _raw=None, **params):
        self.params = params
        self.raw = _raw if _raw is not None else " ".join('%s="%s"' % kv for kv in params.items())
        self.responses = []

    def get_raw_command_parameters(self):
        return self.raw

    def get_command_parameters(self):
        return dict(self.params)

    def get(self, key, default=KeyError):
        if key in self.params:
            return self.params[key]
        if default is KeyError:
            raise GcodeError("missing " + key)
        return default

    def get_float(self, key, default=KeyError, minval=None):
        v = self.get(key, default)
        return None if v is None else float(v)

    def respond_info(self, msg):
        self.responses.append(msg)


def make(tmp_path, options=None, save_variables=True):
    printer = FakePrinter(str(tmp_path / "printer.cfg"), save_variables)
    pw = printwarden.load_config(FakeConfig(printer, options))
    printer.fire("klippy:connect")
    return printer, pw


def test_default_setting(tmp_path):
    _, pw = make(tmp_path)
    assert pw.setting("unreachable") == ("continue", "default")
    st = pw.get_status()
    assert st["paired"] is False and st["settings"]["unreachable"] == "continue"


def test_cfg_option_and_bad_word(tmp_path):
    _, pw = make(tmp_path, {"unreachable": "Pause"})
    assert pw.setting("unreachable") == ("pause", "[printwarden]")
    with pytest.raises(ConfigError):
        make(tmp_path, {"unreachable": "1"})


def test_set_writes_variables_cfg(tmp_path):
    printer, pw = make(tmp_path, {"unreachable": "continue"})
    gcmd = FakeGcmd(UNREACHABLE="PAUSE")
    pw.cmd_PRINTWARDEN_SET(gcmd)
    assert printer.gcode.scripts == ["SAVE_VARIABLE VARIABLE=printwarden_unreachable VALUE='\"pause\"'"]
    assert pw.setting("unreachable") == ("pause", "variables.cfg")
    assert not (tmp_path / "printwarden.json").exists()


def test_set_without_save_variables_uses_state_file(tmp_path):
    _, pw = make(tmp_path, save_variables=False)
    pw.cmd_PRINTWARDEN_SET(FakeGcmd(UNREACHABLE="pause"))
    assert json.loads((tmp_path / "printwarden.json").read_text())["settings"] == {"unreachable": "pause"}
    assert pw.setting("unreachable") == ("pause", "printwarden.json")
    # Survives a restart
    _, pw2 = make(tmp_path, save_variables=False)
    assert pw2.setting("unreachable") == ("pause", "printwarden.json")


def test_set_rejects_numbers_and_unknown(tmp_path):
    _, pw = make(tmp_path)
    with pytest.raises(GcodeError):
        pw.cmd_PRINTWARDEN_SET(FakeGcmd(UNREACHABLE="1"))
    with pytest.raises(GcodeError):
        pw.cmd_PRINTWARDEN_SET(FakeGcmd())


def test_bad_variable_value_falls_back(tmp_path):
    printer, pw = make(tmp_path, {"unreachable": "pause"})
    printer.objects["save_variables"].allVariables["printwarden_unreachable"] = 1
    assert pw.setting("unreachable") == ("pause", "[printwarden]")


def test_pair_validation(tmp_path):
    _, pw = make(tmp_path)
    for bad in ("10.0.1.206:8095", "ftp://x", "http://a b"):
        with pytest.raises(GcodeError):
            pw.cmd_PRINTWARDEN_PAIR(FakeGcmd(SERVER=bad))
    with pytest.raises(GcodeError):
        pw.cmd_PRINTWARDEN_PAIR(FakeGcmd(SERVER="http://x:1", NAME="a;b"))


class Handler(BaseHTTPRequestHandler):
    received = []
    status = 200
    gate = {"action": "continue", "result": "clear"}
    delay = 0.0

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Handler.received.append((self.path, json.loads(body)))
        time.sleep(Handler.delay)
        self.send_response(Handler.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if self.path == "/api/plugin/gate":
            self.wfile.write(json.dumps(Handler.gate).encode())
        elif self.path == "/api/plugin/bed-empty":
            self.wfile.write(b'{"ok": true, "ref": "x_empty.jpg", "refs": 3, "area": false}')
        else:
            self.wfile.write(b'{"ok": true, "server_version": "0.6.0", "printer_name": "AD5X-1"}')

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Handler.received, Handler.status, Handler.delay = [], 200, 0.0
    Handler.gate = {"action": "continue", "result": "clear"}
    yield "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()


def test_pair_and_hello(tmp_path, server):
    printer, pw = make(tmp_path)
    gcmd = FakeGcmd(SERVER=server + "/", NAME="AD5X-1")
    pw.cmd_PRINTWARDEN_PAIR(gcmd)
    printer.reactor.run_callbacks()
    path, body = Handler.received[0]
    assert path == "/api/plugin/hello"
    assert body["printer_name"] == "AD5X-1" and body["version"] == printwarden.VERSION
    assert body["settings"] == {"unreachable": "continue", "printer_ai": "off"}
    st = pw.get_status()
    assert st["paired"] and st["server"] == server and st["server_ok"] is True
    assert pw.server_info["server_version"] == "0.6.0"
    state = json.loads((tmp_path / "printwarden.json").read_text())
    assert state["server"] == server and state["printer_name"] == "AD5X-1"
    # STATUS reads well
    g = FakeGcmd()
    pw.cmd_PRINTWARDEN_STATUS(g)
    assert "answered" in g.responses[0] and "unreachable: continue (from default)" in g.responses[0]
    # Unpair
    pw.cmd_PRINTWARDEN_UNPAIR(FakeGcmd())
    assert pw.get_status()["paired"] is False


def test_hello_unreachable(tmp_path):
    printer, pw = make(tmp_path, {"server": "http://127.0.0.1:9"})
    printer.fire("klippy:ready")
    printer.reactor.run_callbacks(wait=8)
    st = pw.get_status()
    assert st["server_ok"] is False and st["last_error"]
    g = FakeGcmd()
    pw.cmd_PRINTWARDEN_STATUS(g)
    assert "NOT reached" in g.responses[0]


def test_hello_http_error(tmp_path, server):
    Handler.status = 404
    printer, pw = make(tmp_path, {"server": server})
    pw.hello()
    printer.reactor.run_callbacks()
    assert pw.server_ok is False and pw.last_error == "HTTP 404"


def test_pair_without_name_keeps_server_name(tmp_path, server):
    printer, pw = make(tmp_path)
    pw.cmd_PRINTWARDEN_PAIR(FakeGcmd(SERVER=server))
    printer.reactor.run_callbacks()
    assert pw.printer_name == "AD5X-1"
    assert json.loads((tmp_path / "printwarden.json").read_text())["printer_name"] == "AD5X-1"


def test_no_server_no_hello(tmp_path):
    printer, pw = make(tmp_path)
    printer.fire("klippy:ready")
    assert printer.reactor.callbacks == [] and pw.server_ok is None


# --- bed check at print start ---

def ready(tmp_path, options=None, save_variables=True):
    printer, pw = make(tmp_path, options, save_variables)
    printer.fire("klippy:ready")
    if pw.server:
        printer.reactor.run_callbacks(wait=4)   # the hello, so it isn't taken for the gate call
    Handler.received.clear()
    return printer, pw


def start(printer, name="cube.gcode"):
    g = FakeGcmd(FILENAME=name)
    printer.gcode.commands["SDCARD_PRINT_FILE"](g)
    return g


def test_not_paired_prints_without_asking(tmp_path):
    printer, pw = ready(tmp_path)
    start(printer)
    assert printer.started == ["cube.gcode"] and pw.gate == "idle"


def test_gate_clear(tmp_path, server):
    printer, pw = ready(tmp_path, {"server": server, "printer_name": "AD5X-1"})
    g = start(printer)
    path, body = Handler.received[-1]
    assert path == "/api/plugin/gate" and body["file"] == "cube.gcode" and body["printer_name"] == "AD5X-1"
    assert printer.started == ["cube.gcode"] and pw.gate == "idle" and pw.gate_result == "clear"
    assert printer.objects["pause_resume"].calls == []
    assert "checking the bed" in g.responses[0]


def test_gate_hold_then_start(tmp_path, server):
    Handler.gate = {"action": "pause", "result": "not_clear", "message": "Something is on the bed."}
    printer, pw = ready(tmp_path, {"server": server})
    g = start(printer)
    # Held: the start macro (homing!) never ran
    assert printer.started == [] and printer.objects["pause_resume"].calls == []
    st = pw.get_status()
    assert st["gate"] == "held" and st["gate_message"] == "Something is on the bed."
    assert "// action:prompt_begin PrintWarden" in printer.gcode.raw
    assert any("PRINTWARDEN_BED_OK" in r for r in printer.gcode.raw)
    assert any("PRINTWARDEN_CANCEL" in r for r in printer.gcode.raw)
    assert "Something is on the bed." in g.responses[-1]
    # RESUME (screen, Mainsail) starts it as asked, without asking again
    asked = len(Handler.received)
    printer.gcode.commands["RESUME"](FakeGcmd())
    assert printer.started == ["cube.gcode"] and printer.resumed == []
    assert len(Handler.received) == asked
    assert pw.gate == "idle" and "// action:prompt_end" in printer.gcode.raw
    # Later RESUMEs go to the firmware's
    printer.gcode.commands["RESUME"](FakeGcmd())
    assert len(printer.resumed) == 1


def test_screen_lease_takes_the_hold_prompt(tmp_path, server):
    Handler.gate = {"action": "pause", "result": "not_clear"}
    printer, pw = ready(tmp_path, {"server": server})
    assert call(printer, "printwarden/screen", client="helixscreen", lease=300) == {
        "screen": "helixscreen"}
    start(printer)
    st = pw.get_status()
    assert st["gate"] == "held" and st["screen"] == "helixscreen"
    assert not [r for r in printer.gcode.raw if "action:prompt" in r]
    # The screen lets go while the print is held: the web prompt comes back
    call(printer, "printwarden/screen", client="helixscreen", lease=0)
    assert "// action:prompt_begin PrintWarden" in printer.gcode.raw
    assert pw.get_status()["screen"] == ""
    # A screen taking over an open web prompt closes it
    call(printer, "printwarden/screen", client="helixscreen", lease=300)
    assert printer.gcode.raw[-1] == "// action:prompt_end"
    pw.cmd_PRINTWARDEN_BED_OK(FakeGcmd())
    assert printer.started == ["cube.gcode"]
    assert printer.gcode.raw.count("// action:prompt_end") == 1


def test_screen_lease_runs_out(tmp_path):
    printer, pw = make(tmp_path)
    call(printer, "printwarden/screen", client="helixscreen", lease=300)
    assert pw._screen_active()
    pw._screen_until = printer.reactor.monotonic() - 1
    assert pw.get_status()["screen"] == "" and not pw._screen_active()


def test_alert_replaces_and_clears(tmp_path):
    printer, pw = make(tmp_path)
    assert pw.get_status()["alert"] is None
    a1 = call(printer, "printwarden/alert", title="Possible print failure", text="cube at 40%",
              severity="warning", kind="warning", paused="0")["alert"]
    a2 = call(printer, "printwarden/alert", title="Print paused: likely failure",
              text="cube at 41%", severity="error", kind="paused", paused="1")["alert"]
    assert a2["id"] == a1["id"] + 1 and a2["paused"] is True and a1["paused"] is False
    assert pw.get_status()["alert"]["title"] == "Print paused: likely failure"
    # Clearing an older id leaves the newer alert
    assert call(printer, "printwarden/alert", clear=str(a1["id"]))["alert"] == a2
    assert call(printer, "printwarden/alert", clear=str(a2["id"]))["alert"] is None
    call(printer, "printwarden/alert", title="x", severity="bogus")
    assert pw.alert["severity"] == "warning"
    assert call(printer, "printwarden/alert", clear="all")["alert"] is None


def test_new_print_clears_the_alert(tmp_path):
    printer, pw = make(tmp_path)
    printer.fire("klippy:ready")
    call(printer, "printwarden/alert", title="old")
    start(printer)
    assert pw.alert is None


def test_gate_hold_bed_ok_and_cancel(tmp_path, server):
    Handler.gate = {"action": "pause", "result": "not_clear"}
    printer, pw = ready(tmp_path, {"server": server})
    start(printer)
    pw.cmd_PRINTWARDEN_BED_OK(FakeGcmd())
    assert pw.gate == "idle" and printer.started == ["cube.gcode"]
    start(printer, "two.gcode")
    assert pw.gate == "held"
    g = FakeGcmd()
    pw.cmd_PRINTWARDEN_CANCEL(g)
    assert pw.gate == "idle" and printer.started == ["cube.gcode"]
    assert printer.gcode.raw[-1] == "// action:prompt_end" and "cancelled" in g.responses[0]
    # A new print replaces a held one
    start(printer, "three.gcode")
    start(printer, "four.gcode")
    assert pw._held == 'SDCARD_PRINT_FILE FILENAME="four.gcode"'


def test_bed_ok_skips_next_check(tmp_path, server):
    Handler.gate = {"action": "pause", "result": "not_clear"}
    printer, pw = ready(tmp_path, {"server": server})
    pw.cmd_PRINTWARDEN_BED_OK(FakeGcmd())
    start(printer)
    assert pw.gate == "idle" and Handler.received == [] and printer.started == ["cube.gcode"]
    start(printer, "two.gcode")         # only the next one
    assert pw.gate == "held"


def test_unreachable_continue_and_pause(tmp_path):
    printer, pw = ready(tmp_path, {"server": "http://127.0.0.1:9", "timeout": "2"})
    g = start(printer)
    assert printer.started == ["cube.gcode"] and pw.gate == "idle"
    assert "could not be reached" in g.responses[-1] and "continues" in g.responses[-1]
    assert pw.get_status()["server_ok"] is False
    pw.cmd_PRINTWARDEN_SET(FakeGcmd(UNREACHABLE="pause"))
    start(printer, "two.gcode")
    assert pw.gate == "held" and "could not be reached" in pw.gate_message
    assert printer.started == ["cube.gcode"]


def test_gate_timeout(tmp_path, server):
    Handler.delay = 3.5
    printer, pw = ready(tmp_path, {"server": server, "timeout": "2"})
    g = start(printer)
    assert printer.started == ["cube.gcode"] and pw.gate_result == "unreachable"
    assert "could not be reached" in g.responses[-1]


# --- Zmod: the print start runs _ZSDCARD_PRINT_FILE, which runs SDCARD_PRINT_FILE ---

def zmod_ready(tmp_path, options):
    printer, pw = make(tmp_path, options)
    homed = []
    printer.homed = homed

    def zsdcard(g):
        homed.append(g.get("FILENAME"))      # Zmod homes here (IFS color map)
        printer.gcode.commands["SDCARD_PRINT_FILE"](FakeGcmd(FILENAME=g.get("FILENAME")))
    printer.gcode.commands["_ZSDCARD_PRINT_FILE"] = zsdcard
    printer.fire("klippy:ready")
    printer.reactor.run_callbacks(wait=4)
    Handler.received.clear()
    return printer, pw


def test_zmod_gate_on_outermost_start(tmp_path, server):
    Handler.gate = {"action": "pause", "result": "not_clear"}
    printer, pw = zmod_ready(tmp_path, {"server": server})
    printer.gcode.commands["_ZSDCARD_PRINT_FILE"](FakeGcmd(FILENAME="cube.gcode"))
    # Held before Zmod's macro homed anything
    assert pw.gate == "held" and printer.homed == [] and printer.started == []
    assert pw._held.startswith("_ZSDCARD_PRINT_FILE ") and "cube.gcode" in pw._held
    assert len(Handler.received) == 1
    pw.cmd_PRINTWARDEN_BED_OK(FakeGcmd())
    # Released: the whole chain runs, the inner SDCARD_PRINT_FILE isn't asked again
    assert printer.homed == ["cube.gcode"] and printer.started == ["cube.gcode"]
    assert len(Handler.received) == 1 and pw.gate == "idle" and pw._starting == 0


def test_zmod_clear_asks_once(tmp_path, server):
    Handler.gate = {"action": "continue", "result": "clear"}
    printer, pw = zmod_ready(tmp_path, {"server": server})
    printer.gcode.commands["_ZSDCARD_PRINT_FILE"](FakeGcmd(FILENAME="cube.gcode"))
    assert printer.started == ["cube.gcode"] and len(Handler.received) == 1
    assert pw._starting == 0
    # A later plain SDCARD_PRINT_FILE is checked again
    start(printer, "two.gcode")
    assert len(Handler.received) == 2


def test_hello_retries_after_failure(tmp_path):
    printer, pw = make(tmp_path, {"server": "http://127.0.0.1:9"})
    printer.fire("klippy:ready")
    printer.reactor.run_callbacks(wait=6)
    assert pw.server_ok is False and len(printer.reactor.timers) == 1
    printer.reactor.timers[0](0)                 # the retry fires
    assert printer.reactor.timers == []
    printer.reactor.run_callbacks(wait=6)
    assert pw.server_ok is False and len(printer.reactor.timers) == 1


# --- Snapmaker U1: Snapmaker Orca and the app start with SDCARD_PRINT_FILE_WITH_PARAMETERS ---

U1_PARAMS = ('FILENAME="Mario.gcode" BED_LEVEL="0" FLOW_CALIBRATE="1"'
             " MAP_TABLE=\"[[0, 2], [1, 3], [5, 0]]\" FILAMENT_TYPE=\"['PLA', 'PLA']\"")


def u1_ready(tmp_path, options):
    printer, pw = make(tmp_path, options)
    started = []
    printer.u1_started = started
    printer.gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"] = lambda g: started.append(
        g.get_command_parameters())
    printer.fire("klippy:ready")
    printer.reactor.run_callbacks(wait=4)
    Handler.received.clear()
    return printer, pw


def u1_start(printer):
    params = dict(p.split("=", 1) for p in shlex.split(U1_PARAMS))
    printer.gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](FakeGcmd(_raw=U1_PARAMS, **params))
    return params


def test_u1_params_start_held_then_started_as_sent(tmp_path, server):
    Handler.gate = {"action": "pause", "result": "not_clear"}
    printer, pw = u1_ready(tmp_path, {"server": server})
    params = u1_start(printer)
    path, body = Handler.received[-1]
    assert path == "/api/plugin/gate" and body["file"] == "Mario.gcode"
    assert pw.gate == "held" and printer.u1_started == []
    assert pw._held == "SDCARD_PRINT_FILE_WITH_PARAMETERS " + U1_PARAMS
    printer.gcode.commands["RESUME"](FakeGcmd())
    # Every parameter comes back as Snapmaker Orca sent it (lists with spaces too)
    assert printer.u1_started == [params] and params["MAP_TABLE"] == "[[0, 2], [1, 3], [5, 0]]"
    assert len(Handler.received) == 1 and pw.gate == "idle"


def test_u1_params_start_clear(tmp_path, server):
    Handler.gate = {"action": "continue", "result": "clear"}
    printer, pw = u1_ready(tmp_path, {"server": server})
    params = u1_start(printer)
    assert printer.u1_started == [params] and len(Handler.received) == 1 and pw._starting == 0


# --- PRINTWARDEN_BED_EMPTY and PRINTWARDEN_CHECK ---

def test_bed_empty_homes_moves_and_saves(tmp_path, server):
    printer, pw = ready(tmp_path, {"server": server, "printer_name": "AD5X-1"})
    th = printer.objects["toolhead"]
    g = FakeGcmd(PLATE="Textured PEI", Z="120")
    pw.cmd_PRINTWARDEN_BED_EMPTY(g)
    assert th.homed == "xyz" and th.pos[2] == 120.0            # homed, then moved
    assert printer.gcode.scripts[0] == "G28"
    path, body = Handler.received[-1]
    assert path == "/api/plugin/bed-empty" and body["plate"] == "Textured PEI" and body["z"] == 120.0
    assert "empty bed saved (Textured PEI, Z=120); 3 empty-bed pictures" in g.responses[-1]
    assert "Draw the bed area" in g.responses[-1]
    # Without Z nothing moves
    printer.gcode.scripts.clear()
    pw.cmd_PRINTWARDEN_BED_EMPTY(FakeGcmd())
    assert printer.gcode.scripts == [] and Handler.received[-1][1]["z"] is None
    # Never during a print
    printer.objects["print_stats"].state = "printing"
    with pytest.raises(GcodeError):
        pw.cmd_PRINTWARDEN_BED_EMPTY(FakeGcmd(Z="120"))


def test_check_clear_continues(tmp_path, server):
    printer, pw = ready(tmp_path, {"server": server})
    th = printer.objects["toolhead"]
    th.homed, th.pos[2] = "xyz", 5.0
    printer.objects["print_stats"].state = "printing"
    printer.objects["print_stats"].filename = "cube.gcode"
    g = FakeGcmd(Z="120")
    pw.cmd_PRINTWARDEN_CHECK(g)
    path, body = Handler.received[-1]
    assert body["stage"] == "check" and body["z"] == 120.0 and body["explicit_z"] is True
    assert body["file"] == "cube.gcode" and th.pos[2] == 120.0 and pw.gate == "idle"


def test_check_not_clear_stops_the_print(tmp_path, server):
    Handler.gate = {"action": "stop", "result": "not_clear", "message": "Something may be on the bed."}
    printer, pw = ready(tmp_path, {"server": server})
    th = printer.objects["toolhead"]
    th.homed = "xyz"
    printer.objects["print_stats"].state = "printing"
    with pytest.raises(GcodeError) as e:
        pw.cmd_PRINTWARDEN_CHECK(FakeGcmd(Z="120"))
    assert "stopped the print" in str(e.value) and "TURN_OFF_HEATERS" in printer.gcode.scripts
    # Not printing (run by hand): says so, stops nothing
    printer.objects["print_stats"].state = "standby"
    g = FakeGcmd()
    pw.cmd_PRINTWARDEN_CHECK(g)
    assert "nothing was stopped" in g.responses[-1]


def test_check_not_homed_does_not_move(tmp_path, server):
    printer, pw = ready(tmp_path, {"server": server})
    g = FakeGcmd(Z="120")
    pw.cmd_PRINTWARDEN_CHECK(g)
    assert printer.gcode.scripts == [] and "isn't homed" in g.responses[0]
    body = Handler.received[-1][1]
    assert body["explicit_z"] is False and body["z"] is None


def test_check_unreachable(tmp_path):
    printer, pw = ready(tmp_path, {"server": "http://127.0.0.1:9", "timeout": 2})
    printer.objects["print_stats"].state = "printing"
    g = FakeGcmd()
    pw.cmd_PRINTWARDEN_CHECK(g)                 # continue: a warning only
    assert "the print continues" in g.responses[-1]
    pw.state["settings"] = {}
    printer.objects["save_variables"].allVariables["printwarden_unreachable"] = "pause"
    with pytest.raises(GcodeError):
        pw.cmd_PRINTWARDEN_CHECK(FakeGcmd())
