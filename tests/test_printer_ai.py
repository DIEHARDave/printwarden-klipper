"""The printer's own AI detection (Sovol M1D's SPAGHETTI_DETECTED)."""

import sys
import time

import pytest

import printwarden
from test_printwarden import FakeGcmd, FakeConfig, FakePrinter, Handler, server  # noqa: F401


class ShellCommand:
    timeout = 10.0

    def __init__(self, log, word, code=0):
        self.command = [sys.executable, "-c",
                        "import sys; open(sys.argv[1], 'a').write(sys.argv[2] + ' ');"
                        " sys.exit(int(sys.argv[3]))", str(log), word, str(code)]


class Stats:
    def __init__(self):
        self.state, self.layer, self.layers, self.duration = "printing", 1, 50, 10.0

    def get_status(self, eventtime):
        return {"state": self.state, "filename": "part.gcode", "print_duration": self.duration,
                "info": {"total_layer": self.layers, "current_layer": self.layer}}


class M1D:
    def __init__(self, tmp_path, monkeypatch, server, mode="alert", start=0, options=None):  # noqa: F811
        self.log = tmp_path / "ran.txt"
        self.sovol_log = tmp_path / "monitor.log"
        monkeypatch.setattr(printwarden, "SOVOL_AI_LOG", str(self.sovol_log))
        self.printer = p = FakePrinter(str(tmp_path / "printer.cfg"))
        self.stats = p.objects["print_stats"] = Stats()
        for name, word, code in (("camera_health_check", "check", 0),
                                 ("spaghetti_monitor_start", "start", start),
                                 ("spaghetti_monitor_stop", "stop", 0)):
            p.objects["gcode_shell_command " + name] = ShellCommand(self.log, word, code)
        self.sovol = []
        p.gcode.commands["SPAGHETTI_DETECTED"] = self.sovol.append
        p.gcode.respond_info = p.gcode.raw.append
        p.gcode.run_script = self.run_script
        options = dict(options or {}, printer_ai=mode, server=server)
        self.pw = printwarden.load_config(FakeConfig(p, options))
        p.fire("klippy:connect")
        p.fire("klippy:ready")
        if server:
            self.settle()
            Handler.received.clear()

    def run_script(self, script):
        if script in self.printer.gcode.commands:
            self.printer.gcode.commands[script](FakeGcmd())
        else:
            self.printer.gcode.scripts.append(script)

    def settle(self):
        self.printer.reactor.run_callbacks(wait=20.0)      # starts real programs: slow on a busy PC

    def detect(self):
        gcmd = FakeGcmd()
        self.printer.gcode.commands["SPAGHETTI_DETECTED"](gcmd)
        return " ".join(gcmd.responses)

    def ran(self):
        return self.log.read_text().split() if self.log.exists() else []


@pytest.fixture
def m1d(tmp_path, monkeypatch, server):  # noqa: F811
    return lambda **kw: M1D(tmp_path, monkeypatch, kw.pop("url", server), **kw)


def test_alert_reports_and_does_not_pause(m1d):
    m = m1d()
    m.sovol_log.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + " [AI][ACTION] confirmed "
                           "spaghetti/abnormal: classification_4_of_5; send SPAGHETTI_DETECTED\n")
    assert "continues" in m.detect()
    m.settle()
    (path, body), = Handler.received
    assert path == "/api/plugin/printer-ai" and m.sovol == []
    assert body["reason"] == "classification_4_of_5" and body["action"] == "alert"
    assert body["file"] == "part.gcode" and body["source"] == "sovol"


def test_pause_reports_and_runs_sovols_macro(m1d):
    m = m1d(mode="pause")
    m.detect()
    m.settle()
    assert len(m.sovol) == 1 and Handler.received[0][1]["action"] == "pause"


def test_old_log_line_is_not_the_reason(m1d):
    m = m1d()
    m.sovol_log.write_text("2026-01-01 00:00:00 [AI][ACTION] confirmed spaghetti/abnormal:"
                           " seg_failed_4_consecutive; send SPAGHETTI_DETECTED\n")
    assert m.pw._ai_reason() == ""


def test_off_or_unpaired_is_sovols_own(m1d):
    m = m1d(mode="off")
    m.detect()
    assert len(m.sovol) == 1 and Handler.received == []
    m.pw._ai_check(1e9)
    assert not m.pw._ai_busy


def test_unpaired_is_sovols_own(m1d):
    m = m1d(url="")
    m.detect()
    assert len(m.sovol) == 1 and Handler.received == []


def test_reports_before_the_part_are_ignored(m1d):
    m = m1d(mode="pause")
    m.stats.layer = 0
    assert "ignored" in m.detect()
    assert m.sovol == [] and Handler.received == []


def test_without_layer_info(m1d):
    m = m1d()
    m.stats.layers = m.stats.layer = None
    assert not m.pw._print_begun()
    m.stats.duration = 300.0
    assert m.pw._print_begun()


@pytest.mark.parametrize("unreachable,paused", [("continue", 0), ("pause", 1)])
def test_undelivered_alert(m1d, unreachable, paused):
    m = m1d(options={"unreachable": unreachable})
    Handler.status = 404
    m.detect()
    m.settle()
    assert len(m.sovol) == paused
    assert any("no alert was sent" in r for r in m.printer.gcode.raw) == (not paused)


def test_turned_on_once_per_print(m1d):
    m = m1d()
    m.stats.layer = 0
    m.pw._ai_check(100.0)
    assert not m.pw._ai_busy                # heating up
    m.stats.layer = 1
    m.pw._ai_check(105.0)
    m.settle()
    assert m.ran() == ["stop", "start"] and m.pw._ai_on
    assert m.printer.gcode.scripts == ["SAVE_VARIABLE VARIABLE=spaghetti_detection VALUE=True"]
    m.pw._ai_check(500.0)
    assert not m.pw._ai_busy
    m.stats.state = "complete"
    m.pw._ai_check(505.0)
    m.stats.state = "printing"
    m.pw._ai_check(510.0)
    m.settle()
    assert m.ran() == ["stop", "start"] * 2


def test_failed_start_is_tried_three_times(m1d):
    m = m1d(start=2)
    now = 100.0
    for _ in range(5):
        m.pw._ai_check(now)
        if m.pw._ai_busy:
            m.settle()
        now += 61
    assert m.ran() == ["stop", "start"] * 3 and not m.pw._ai_on
    assert any("could not be turned on" in r for r in m.printer.gcode.raw)


def test_print_ended_while_starting(m1d):
    m = m1d()
    m.pw._ai_check(100.0)
    m.stats.state = "complete"
    m.settle()
    m.settle()
    assert m.ran() == ["stop", "start", "stop"] and not m.pw._ai_on


def test_set_off_stops_it(m1d):
    m = m1d()
    m.pw._ai_check(100.0)
    m.settle()
    m.pw.cmd_PRINTWARDEN_SET(FakeGcmd(PRINTER_AI="off"))
    end = time.time() + 5
    while m.ran()[-1] != "stop" and time.time() < end:
        time.sleep(0.05)
    assert m.ran()[-1] == "stop" and not m.pw._ai_on


def test_klipper_starts_no_program_during_a_print(m1d, monkeypatch):
    m = m1d()

    def refuse(*args, **kw):
        raise AssertionError("a program was started from Klipper during a print")
    monkeypatch.setattr(printwarden.subprocess, "Popen", refuse)
    m.pw._ai_check(100.0)
    m.settle()
    assert m.ran() == ["stop", "start"] and m.pw._ai_on


def test_switch_is_saved_only_when_it_changes(m1d):
    m = m1d()
    m.pw.save_variables = type("Vars", (), {"allVariables": {"spaghetti_detection": True}})()
    m.pw._ai_save_switch(True)
    assert m.printer.gcode.scripts == []
    m.pw._ai_save_switch(False)
    assert len(m.printer.gcode.scripts) == 1


def test_helper_ends_with_klipper(m1d):
    m = m1d()
    m.printer.fire("klippy:disconnect")
    assert m.pw._ai_helper._proc.wait(10) == 0
    m.pw._ai_check(100.0)
    m.settle()
    assert not m.pw._ai_on and not m.pw._ai_busy


def zmod(tmp_path, monkeypatch, server, mode, installed=True):  # noqa: F811
    program = tmp_path / "spaghetti-standard"
    if installed:
        program.write_text("")
    monkeypatch.setattr(printwarden, "ZMOD_AI_PROGRAMS", (str(program),))
    p = FakePrinter(str(tmp_path / "printer.cfg"))
    p.objects["print_stats"] = Stats()
    ran = []
    p.gcode.commands["_SPAGHETTI_DETECTED"] = ran.append
    pw = printwarden.load_config(FakeConfig(p, {"server": server, "printer_ai": mode}))
    p.fire("klippy:connect")
    p.fire("klippy:ready")
    p.reactor.run_callbacks()
    Handler.received.clear()
    return p, pw, ran


@pytest.mark.parametrize("mode,paused", [("alert", 0), ("pause", 1)])
def test_zmod_detector(tmp_path, monkeypatch, server, mode, paused):  # noqa: F811
    p, pw, ran = zmod(tmp_path, monkeypatch, server, mode)
    assert pw.get_status()["printer_ai"] == "zmod" and pw._ai_timer is None
    p.gcode.commands["_SPAGHETTI_DETECTED"](FakeGcmd())
    p.reactor.run_callbacks()
    (path, body), = Handler.received
    assert path == "/api/plugin/printer-ai" and len(ran) == paused
    assert body["source"] == "zmod" and body["reason"] == "" and body["action"] == mode


def test_zmod_undelivered_alert_can_pause(tmp_path, monkeypatch, server):  # noqa: F811
    p, pw, ran = zmod(tmp_path, monkeypatch, server, "alert")
    pw.cfg_settings["unreachable"] = "pause"
    p.gcode.run_script = lambda s: p.gcode.commands[s](FakeGcmd())
    Handler.status = 500
    p.gcode.commands["_SPAGHETTI_DETECTED"](FakeGcmd())
    p.reactor.run_callbacks()
    assert len(ran) == 1


def test_zmod_without_the_detector(tmp_path, monkeypatch, server):  # noqa: F811
    p, pw, ran = zmod(tmp_path, monkeypatch, server, "alert", installed=False)
    assert pw.get_status()["printer_ai"] == ""
    p.gcode.commands["_SPAGHETTI_DETECTED"](FakeGcmd())
    assert len(ran) == 1


def test_other_printers_have_none(tmp_path):
    p = FakePrinter(str(tmp_path / "printer.cfg"))
    pw = printwarden.load_config(FakeConfig(p))
    p.fire("klippy:connect")
    p.fire("klippy:ready")
    assert pw.get_status()["printer_ai"] == "" and pw._ai_timer is None
