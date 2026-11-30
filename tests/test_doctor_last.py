"""`glance doctor --last`: glanced's ring of recent decisions (reason codes only, never any
text), the ctl request that hands it out, and the plain-English lines the CLI prints."""
from __future__ import annotations

import json
import threading

import pytest

from glance import decisions
from glance.decisions import CAPACITY, DecisionRing
from glance.doctor import last
from glance.doctor.last import NOT_RUNNING, PAUSED, app_label, explain, line, recent, render, report

SECRET = "my bank password is hunter2"


@pytest.fixture(autouse=True)
def clean_ring():
    decisions.DECISIONS.clear()
    decisions.DECISIONS.set_app_resolver(lambda: None)
    yield
    decisions.DECISIONS.clear()
    decisions.DECISIONS.set_app_resolver(lambda: None)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- the ring


def test_ring_keeps_the_last_entries_only():
    ring = DecisionRing(clock=Clock())
    for i in range(CAPACITY + 5):
        ring.record("selection", "skipped", f"r{i}", app="Slack")
    got = ring.snapshot()
    assert len(got) == CAPACITY == 20
    assert got[0]["reason"] == "r5" and got[-1]["reason"] == f"r{CAPACITY + 4}"


def test_a_repeated_decision_is_one_entry_with_a_count():
    clock = Clock()
    ring = DecisionRing(clock=clock)
    ring.record("selection", "skipped", "not_mouse", app="Slack")
    clock.t += 5
    ring.record("selection", "skipped", "not_mouse", app="Slack")
    assert ring.snapshot() == [{"ts": 1005.0, "app": "Slack", "feature": "selection",
                                "outcome": "skipped", "reason": "not_mouse", "count": 2}]
    ring.record("typing", "shown", "ok", app="Slack")
    assert len(ring.snapshot()) == 2


def test_the_ring_never_holds_text():
    ring = DecisionRing(clock=Clock())
    ring.record("selection", "skipped", SECRET, app=SECRET)
    ring.record("nonsense", "maybe", "ok", app="Google-chrome")
    got = ring.snapshot()
    assert SECRET not in json.dumps(got)
    assert (got[0]["app"], got[0]["reason"]) == ("unknown", "unknown")
    assert (got[1]["feature"], got[1]["outcome"], got[1]["app"]) == (
        "unknown", "unknown", "Google-chrome")


def test_the_app_comes_from_the_resolver_and_its_errors_are_swallowed():
    ring = DecisionRing(clock=Clock())
    ring.set_app_resolver(lambda: "discord")
    ring.record("selection", "skipped", "not_mouse")
    ring.record("selection", "skipped", "not_mouse", app="Slack")  # the caller knows better

    def boom():
        raise RuntimeError("X went away")

    ring.set_app_resolver(boom)
    ring.record("selection", "skipped", "short")
    assert [e["app"] for e in ring.snapshot()] == ["discord", "Slack", "unknown"]


def test_record_from_threads():
    ring = DecisionRing(capacity=100, clock=Clock())
    ts = [threading.Thread(target=lambda i=i: ring.record("typing", "shown", f"r{i % 3}"))
          for i in range(30)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sum(e["count"] for e in ring.snapshot()) == 30


# ---------------------------------------------------------------- the ctl request


class FakeController:
    def __init__(self, paused=False):
        self.paused = paused

    def status(self):
        return {"paused": self.paused}


def test_ctl_decisions_request():
    from glance.daemon.control import handle_control

    decisions.record("selection", "skipped", "not_mouse", app="Slack")
    reply = handle_control(FakeController(paused=True), "decisions", {})
    assert reply["ok"] is True and reply["paused"] is True
    assert isinstance(reply["now"], float)
    assert [(d["app"], d["reason"]) for d in reply["decisions"]] == [("Slack", "not_mouse")]


# ---------------------------------------------------------------- the messages


def test_app_labels():
    assert app_label("Google-chrome") == "Chrome"
    assert app_label("Slack") == "Slack"
    assert app_label("gnome-terminal-server") == "Terminal"
    assert app_label("org.gnome.Ptyxis") == "Terminal"
    assert app_label("org.example.Notes") == "Notes"
    assert app_label("zed") == "Zed"
    assert app_label(None) == app_label("unknown") == "Unknown app"


def test_the_examples_read_as_promised():
    assert line({"app": "Slack", "feature": "selection", "reason": "not_mouse"}).startswith(
        "Slack: the selection was made with the keyboard; Glance only reacts to mouse "
        "selections")
    assert line({"app": "gnome-terminal-server", "feature": "selection",
                 "reason": "terminal"}).startswith("Terminal: Glance stays out of terminals")
    assert line({"app": "kgx", "feature": "typing", "reason": "terminal"}).startswith(
        "Terminal: Glance stays out of terminals")
    assert "resume from the tray" in line({"app": "gedit", "feature": "typing",
                                           "reason": "paused"})
    assert "glance backend list" in line({"app": "gedit", "feature": "typing",
                                          "reason": "no_ai"})


# Every code glanced records; each must have its own line (not the unknown-code fallback).
KNOWN = {
    "typing": ["ok", "paused", "no_ai", "ai_limit", "unreadable", "password", "app_denylist",
               "incognito", "url_denylist", "url_unknown", "title_unknown", "terminal",
               "app_disabled", "too_long", "not_editable"],
    "selection": ["ok", "paused", "selection_off", "panel_open", "typing", "short",
                  "not_mouse", "other_window", "no_owner", "password", "terminal", "moved_on",
                  "app_denylist", "incognito", "url_denylist", "url_unknown", "private"],
    "shot": ["ok", "shot_off", "cancelled"],
}


@pytest.mark.parametrize("feature,reason",
                         [(f, r) for f, rs in KNOWN.items() for r in rs])
def test_every_known_reason_has_its_own_line(feature, reason):
    what, todo = explain(feature, reason)
    assert "(reason:" not in what and what
    assert todo is None or todo[0].islower()  # it reads on after a semicolon


def test_an_unknown_reason_still_reads():
    what, todo = explain("typing", "brand_new")
    assert "brand_new" in what and "glance doctor" in todo


def test_the_gate_reasons_are_all_covered():
    """A new privacy-gate reason must get a line here."""
    import inspect
    import re

    from glance.capture.tracker import FocusTracker
    from glance.privacy.gate import PrivacyGate

    src = inspect.getsource(PrivacyGate._reason) + inspect.getsource(FocusTracker._gate_reason)
    for reason in re.findall(r'return "([a-z_]+)"', src):
        assert "(reason:" not in explain("typing", reason)[0], reason


# ---------------------------------------------------------------- picking and printing


def entry(ts, app, feature, reason, outcome="skipped", count=1):
    return {"ts": ts, "app": app, "feature": feature, "outcome": outcome,
            "reason": reason, "count": count}


def test_recent_is_newest_first_one_per_app_and_feature_and_at_most_three_apps():
    ring = [entry(1, "gedit", "typing", "ok", "shown"),
            entry(2, "Slack", "typing", "ok", "shown"),
            entry(3, "discord", "selection", "short"),
            entry(4, "Slack", "selection", "typing"),
            entry(5, "Slack", "selection", "not_mouse", count=3),
            entry(6, "kgx", "typing", "terminal")]
    got = [(e["app"], e["feature"], e["reason"]) for e in recent(ring)]
    assert got == [("kgx", "typing", "terminal"), ("Slack", "selection", "not_mouse"),
                   ("discord", "selection", "short"), ("Slack", "typing", "ok")]


def test_report_and_render():
    reply = {"ok": True, "now": 200.0, "paused": True, "decisions": [
        entry(80, "Slack", "selection", "not_mouse", count=3),
        entry(195, "gedit", "typing", "ok", "shown")]}
    rep = report(reply)
    assert rep["running"] and rep["paused"]
    assert [(r["app_label"], r["age_s"]) for r in rep["decisions"]] == [("gedit", 5),
                                                                       ("Slack", 120)]
    out = render(rep)
    assert out[0] == PAUSED
    assert out[1] == "gedit: the typing icon was shown (5s ago)"
    assert out[2].startswith("Slack: the selection was made with the keyboard")
    assert out[2].endswith("(2 min ago, 3 times)")
    # Slack is Electron and no field of it was seen: the accessibility hint
    assert any(o.startswith("Slack: if the typing icon never shows up") for o in out)


def test_nothing_recorded_yet():
    out = render(report({"ok": True, "now": 1.0, "paused": False, "decisions": []}))
    assert out == [last.NOTHING_YET]


def test_daemon_down():
    assert render(report(None)) == [NOT_RUNNING]
    assert NOT_RUNNING == "Glance is not running; run `glance start`"


def test_main_with_a_fake_daemon():
    seen, out = [], []

    def request(msg_type, payload):
        seen.append(msg_type)
        return {"ok": True, "now": 10.0, "paused": False,
                "decisions": [entry(9, "Slack", "selection", "not_mouse")]}

    assert last.main(request, False, out.append) == 0
    assert seen == ["decisions"] and out[0].startswith("Slack: the selection was made")
    out.clear()
    assert last.main(request, True, out.append) == 0
    doc = json.loads(out[0])
    assert doc["decisions"][0]["reason"] == "not_mouse" and doc["running"] is True


def test_main_daemon_down_and_old_daemon():
    out = []
    assert last.main(lambda t, p: None, False, out.append) == 3
    assert out == [NOT_RUNNING]
    out.clear()
    assert last.main(lambda t, p: None, True, out.append) == 3
    assert json.loads(out[0])["running"] is False
    out.clear()
    assert last.main(lambda t, p: {"ok": False, "error": "unknown request"}, False,
                     out.append) == 1


# ---------------------------------------------------------------- through the CLI


def test_cli_doctor_last_daemon_down(tmp_path, monkeypatch, capsys):
    from glance.cli import main

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert main(["doctor", "--last"]) == 3
    assert capsys.readouterr().out.strip() == NOT_RUNNING


def test_cli_doctor_last_over_the_socket(tmp_path, monkeypatch, capsys):
    from glance.cli import main
    from glance.ipc import JsonLineServer

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    decisions.record("selection", "skipped", "not_mouse", app="Slack")

    def on_message(conn, msg_type, payload):
        from glance.daemon.control import handle_control

        conn.send(msg_type, {"id": payload["id"],
                             **handle_control(FakeController(), msg_type, payload)})

    server = JsonLineServer(tmp_path / "glance" / "ctl.sock", on_message)
    server.start()
    try:
        assert main(["doctor", "--last", "--json"]) == 0
        doc = json.loads(capsys.readouterr().out)
        assert [r["reason"] for r in doc["decisions"]] == ["not_mouse"]
        assert main(["doctor", "--last"]) == 0
        assert capsys.readouterr().out.startswith("Slack: the selection was made")
    finally:
        server.stop()


def test_cli_last_and_fix_do_not_mix(capsys):
    from glance.cli import main

    with pytest.raises(SystemExit):
        main(["doctor", "--last", "--fix"])


# ---------------------------------------------------------------- where glanced records


def test_the_controller_records_the_typing_icon_without_text(tmp_path):
    from tests.test_controller import Rig, snap

    rig = Rig(tmp_path)
    rig.c.handle_snapshot(snap(SECRET, wm_class="gedit"))
    rig.c.handle_snapshot(snap(SECRET + "!", wm_class="gedit"))  # same field: no new entry
    rig.c.handle_snapshot(snap("", field_id="f2", gated="password", wm_class="Google-chrome"))
    rig.c.toggle_pause()
    rig.c.handle_snapshot(snap("hi", field_id="f3", wm_class="Slack"))
    rig.c.handle_focus_lost("timeout")
    got = decisions.DECISIONS.snapshot()
    assert SECRET not in json.dumps(got)
    assert [(e["app"], e["feature"], e["outcome"], e["reason"]) for e in got] == [
        ("gedit", "typing", "shown", "ok"),
        ("Google-chrome", "typing", "skipped", "password"),
        ("Slack", "typing", "skipped", "paused"),
        ("Slack", "typing", "skipped", "unreadable")]


def test_the_selection_mark_records_why_it_stayed_away(tmp_path):
    from dataclasses import replace

    from tests.test_selection_mark import Bar

    b = Bar(tmp_path)
    b.select(wm_class="Slack")
    b.settle(length=1)
    b.settle()
    b.select(wm_class="com.mitchellh.ghostty", title="~")
    b.settle()
    b.bar.hide()
    b.rig.c.toggle_pause()
    b.settle()
    b.rig.c.resume()
    b.rig.cfg = replace(b.rig.cfg, selection=replace(b.rig.cfg.selection, enabled=False))
    b.bar.on_settled(1, 1)
    got = [(e["app"], e["outcome"], e["reason"]) for e in decisions.DECISIONS.snapshot()
           if e["feature"] == "selection"]
    assert got == [("unknown", "skipped", "short"), ("Slack", "shown", "ok"),
                   ("com.mitchellh.ghostty", "skipped", "terminal"),
                   ("unknown", "skipped", "paused"), ("unknown", "skipped", "selection_off")]


def test_a_keyboard_selection_is_recorded():
    from tests.test_selection_mark import _xwatch

    w, _clock, _out = _xwatch()
    w._owner_changed(0x400001)
    assert [e["reason"] for e in decisions.DECISIONS.snapshot()] == ["not_mouse"]


def test_the_terminal_the_command_runs_in_is_left_out():
    from glance.doctor.last import report

    reply = {"now": 100.0, "paused": False, "decisions": [
        {"ts": 40.0, "app": "Slack", "feature": "selection", "outcome": "skipped",
         "reason": "short"},
        {"ts": 97.0, "app": "gnome-terminal-server", "feature": "selection",
         "outcome": "skipped", "reason": "terminal"}]}
    rows = report(reply)["decisions"]
    assert [r["app"] for r in rows] == ["Slack"]
    reply["now"] = 200.0  # an old terminal skip is still worth a line
    assert len(report(reply)["decisions"]) == 2
