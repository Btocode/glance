"""Tell Glance's entry on X11 (GTK) on a private Xvfb: the one-line entry with its suggestion
chips, a chip that submits, "Translate…" that waits for the language typed after it, and
Escape. Never the user's display."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from glance.features.tell_route import PLACEHOLDER, SUGGESTIONS

PROBE = Path(__file__).parent / "desktop" / "tell_probe.py"

pytestmark = pytest.mark.skipif(shutil.which("Xvfb") is None, reason="Xvfb is not installed")


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    read_fd, write_fd = os.pipe()
    xvfb = subprocess.Popen(
        ["Xvfb", "-displayfd", str(write_fd), "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
        pass_fds=[write_fd], stderr=subprocess.DEVNULL)
    os.close(write_fd)
    try:
        with os.fdopen(read_fd) as f:
            number = f.readline().strip()
        assert number, "Xvfb did not start"
        shots = Path(os.environ.get("GLANCE_UI_SHOTS") or tmp_path_factory.mktemp("shots"))
        shots.mkdir(parents=True, exist_ok=True)
        home = tmp_path_factory.mktemp("home")
        env = {**os.environ, "DISPLAY": f":{number}", "NO_AT_BRIDGE": "1", "GDK_BACKEND": "x11",
               "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
        env.pop("WAYLAND_DISPLAY", None)
        done = subprocess.run([sys.executable, str(PROBE), "--shots", str(shots)], env=env,
                              capture_output=True, text=True, timeout=60, check=False)
        assert done.returncode == 0, done.stderr[-2000:]
        out = json.loads(done.stdout.strip().splitlines()[-1])
        out["shots_dir"] = str(shots)
        yield out
    finally:
        xvfb.terminate()
        xvfb.wait(timeout=5)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_entry_shows_its_chips_where_asked_and_has_the_keyboard(probe, theme):
    assert probe[f"window_{theme}"][:2] == [200, 180]
    assert probe[f"chips_{theme}"] == [label for label, _t, _s in SUGGESTIONS]
    assert probe[f"chips_focusable_{theme}"] is False  # typing stays in the entry
    assert probe[f"placeholder_{theme}"] == PLACEHOLDER
    assert probe[f"entry_focus_{theme}"] is True
    assert (Path(probe["shots_dir"]) / f"tell-{theme}.png").exists()


def test_closing_answers_nothing(probe):
    assert probe["after_cancel"] == []
    assert probe["escape_answer"] == [] and probe["closed_after_escape"]


def test_a_chip_that_is_the_whole_request_submits_it(probe):
    assert probe["formal_answer"] == [["formal", False]]  # no window manager: no "back"
    assert probe["closed_after_formal"]


def test_translate_waits_for_the_language(probe):
    assert probe["translate_text"] == "translate to "
    assert probe["open_after_translate_chip"] and probe["entry_focus_after_chip"]
    assert probe["translate_typed"] == "translate to Spanish"
    assert probe["translate_answer"] == [["translate to Spanish", False]]
