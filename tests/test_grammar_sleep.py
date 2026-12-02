"""The local grammar checker sleeps when idle (`[general] grammar_sleep_min`): its process
is stopped, so its memory goes back to the system, and the next check starts it again."""
import os
import time
from pathlib import Path

import pytest

from glance.config import Config, ConfigError, load_config
from glance.daemon.main import SupervisedHarper
from glance.grammar.harper_native import make_client

HARPER = Path.home() / ".local/share/glance/bin/harper-ls"
TEXT = "hey team i think its fine to ship friday but we needs the tests fixed asap"


class _Client:
    """A grammar client that counts its starts and stops."""

    def __init__(self) -> None:
        self.alive, self.starts, self.stops = False, 0, 0

    def start(self) -> None:
        self.starts += 1
        self.alive = True

    def stop(self) -> None:
        if self.alive:
            self.stops += 1
        self.alive = False

    def check(self, text: str) -> list[str]:
        assert self.alive
        return [text]


class _Timers:
    def __init__(self) -> None:
        self.due: list = []

    def __call__(self, delay_s, fn):
        entry = [delay_s, fn, False]
        self.due.append(entry)

        class _H:
            def cancel(self_) -> None:
                entry[2] = True

        return _H()

    def fire(self) -> None:
        for _delay, fn, cancelled in list(self.due):
            if not cancelled:
                fn()
        self.due.clear()


def _harper(client, sleep_s=300.0):
    now, timers = [0.0], _Timers()
    h = SupervisedHarper(client, lambda: None, run_thread=lambda fn: fn(), sleep_s=sleep_s,
                         now=lambda: now[0], timer=timers)
    run = h.spawn()  # as the ChildSupervisor does
    return h, run, now, timers


def test_idle_checker_sleeps_and_the_next_check_wakes_it():
    c = _Client()
    h, run, now, timers = _harper(c)
    assert h.alive and c.starts == 1 and h.check("a") == ["a"]
    now[0] = 299.0
    timers.fire()  # a timer from before the last check: not idle long enough
    assert not h.asleep and c.alive
    h.check("b")
    now[0] = 299.0 + 300.0
    timers.fire()
    assert h.asleep and not c.alive and c.stops == 1
    assert h.alive and run.poll() is None  # asleep is healthy: no "degraded", no restart
    assert h.check("c") == ["c"] and c.starts == 2 and not h.asleep


def test_no_sleep_when_off():
    c = _Client()
    h, _run, now, timers = _harper(c, sleep_s=0.0)
    h.check("a")
    now[0] = 10_000.0
    timers.fire()
    assert timers.due == [] and c.alive and not h.asleep


def test_config_bounds(tmp_path):
    assert Config().general.grammar_sleep_min == 5
    path = tmp_path / "config.toml"
    for value, want in (("0", 0), ("30", 30), ("-1", 5), ("100000", 5)):
        path.write_text(f"[general]\ngrammar_sleep_min = {value}\n")
        try:
            assert load_config(path).general.grammar_sleep_min == want
        except ConfigError:
            pytest.fail(f"{value} should be ignored, not an error")


def test_an_explicit_native_choice_keeps_grammar_in_process(tmp_path):
    fake = tmp_path / "harper-ls"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    from glance.grammar.harper import HarperClient

    assert isinstance(make_client(fake, tmp_path / "d.txt", {}, sleeps=True), HarperClient)
    native = make_client(fake, tmp_path / "d.txt", {"GLANCE_GRAMMAR": "native"}, sleeps=True)
    assert not isinstance(native, HarperClient)
    absent = make_client(tmp_path / "none", tmp_path / "d.txt", {}, sleeps=True)
    assert not isinstance(absent, HarperClient)  # no harper-ls installed: in process


@pytest.mark.skipif(not HARPER.exists(), reason="harper-ls is not installed")
def test_real_harper_ls_process_is_gone_while_asleep_and_comes_back(tmp_path):
    client = make_client(HARPER, tmp_path / "dict.txt", {}, sleeps=True)
    assert client.engine == "harper-ls"
    h = SupervisedHarper(client, lambda: None, run_thread=lambda fn: fn(), sleep_s=0.3)
    h.spawn()
    first = h.check(TEXT)
    assert len(first) >= 3
    pid = client._proc.pid
    deadline = time.monotonic() + 5
    while not h.asleep and time.monotonic() < deadline:
        time.sleep(0.05)
    assert h.asleep
    deadline = time.monotonic() + 3  # its memory is back: the process is gone
    while os.path.exists(f"/proc/{pid}") and time.monotonic() < deadline:
        time.sleep(0.05)
    stat = Path(f"/proc/{pid}/stat")
    assert not stat.exists() or stat.read_text().split()[2] == "Z"  # gone (or a zombie)
    t0 = time.monotonic()
    again = h.check(TEXT)  # wakes it: a new process, the same findings
    assert [i.message for i in again] == [i.message for i in first]
    assert client._proc.pid != pid and time.monotonic() - t0 < 5
    client.stop()
