"""Tests for printwarden.py with small stand-ins for Klipper's objects."""

import ast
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
    def __init__(self):
        self.callbacks = []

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
        self.scripts = []

    def register_command(self, name, func, desc=None):
        self.commands[name] = func

    def run_script_from_command(self, script):
        self.scripts.append(script)
        # What Klipper's SAVE_VARIABLE does with VALUE
        parts = dict(p.split("=", 1) for p in script.split(" ")[1:])
        sv = self.printer.objects["save_variables"]
        sv.allVariables[parts["VARIABLE"]] = ast.literal_eval(ast.literal_eval(parts["VALUE"]))


class FakePrinter:
    def __init__(self, config_file, save_variables=True):
        self.reactor = FakeReactor()
        self.objects = {}
        self.gcode = FakeGcode(self)
        self.objects["gcode"] = self.gcode
        if save_variables:
            self.objects["save_variables"] = FakeSaveVariables()
        self.handlers = {}
        self.config_file = config_file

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

    def __init__(self, **params):
        self.params = params
        self.responses = []

    def get(self, key, default=KeyError):
        if key in self.params:
            return self.params[key]
        if default is KeyError:
            raise GcodeError("missing " + key)
        return default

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

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Handler.received.append((self.path, json.loads(body)))
        self.send_response(Handler.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true, "server_version": "0.6.0", "printer_name": "AD5X-1"}')

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Handler.received, Handler.status = [], 200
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
    assert body["settings"] == {"unreachable": "continue"}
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
