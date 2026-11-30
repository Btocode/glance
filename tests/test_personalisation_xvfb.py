"""Saved tones in the GTK panel, on a private Xvfb (never the user's display)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_xvfb import xvfb  # noqa: F401  (the private Xvfb fixture)

PROBE = Path(__file__).parent / "desktop" / "cards_probe.py"

pytestmark = pytest.mark.skipif(shutil.which("Xvfb") is None, reason="Xvfb is not installed")


def test_saved_tones_wrap_onto_a_second_row_of_the_same_width(xvfb, tmp_path):  # noqa: F811
    env = {**os.environ, "DISPLAY": xvfb, "NO_AT_BRIDGE": "1", "GDK_BACKEND": "x11",
           "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}
    for name in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
        env.pop(name, None)
    done = subprocess.run([sys.executable, str(PROBE)], env=env, capture_output=True,
                          text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    rows = json.loads(done.stdout.strip().splitlines()[-1])["rows"]
    assert [len(r) for r in rows] == [6, 6]  # 3 cards and 3 fillers keep the width
    assert [name for name, _w in rows[1][:3]] == ["card:my:Pirate", "card:my:Poet",
                                                   "card:save_tone"]
    widths = {w for r in rows for _n, w in r}
    assert max(widths) - min(widths) <= 1
