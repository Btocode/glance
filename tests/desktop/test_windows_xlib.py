"""XlibScreen against a private Xvfb with mini_wm (never the user's display)."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.desktop
HERE = Path(__file__).parent


def _pump(screen, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        screen._pump()
        time.sleep(0.02)


def test_active_window_class_pid_geometry_and_switch():
    if not os.environ.get("DISPLAY"):
        pytest.skip("needs a (private) X display")
    from Xlib import X, display

    from glance.capture.windows_xlib import XlibScreen

    d = display.Display()
    wins = []
    for i, cls in enumerate(("FirstApp", "SecondApp")):
        w = d.screen().root.create_window(40 + i * 300, 50, 200 + i * 10, 120, 0,
                                          d.screen().root_depth)
        w.set_wm_class(cls.lower(), cls)
        w.change_property(d.intern_atom("_NET_WM_PID"), d.intern_atom("CARDINAL"), 32,
                          [os.getpid()])
        w.map()
        d.sync()
        wins.append(w)
        time.sleep(0.3)  # mini_wm activates a newly mapped window
    events = []
    screen = XlibScreen(watch_fd=lambda fd, fn: None, idle=lambda fn: None)
    screen.connect("active-window-changed", lambda s, prev: events.append(prev))
    active = screen.get_active_window()
    if active is None or active.get_class_group_name() != "SecondApp":
        pytest.skip("no EWMH window manager on this display (run mini_wm)")
    assert active.get_class_instance_name() == "secondapp" and active.get_pid() == os.getpid()
    x, y, w, h = active.get_geometry()
    assert (w, h) == (210, 120) and x >= 0 and y >= 0
    moved = []
    active.connect("geometry-changed", lambda win: moved.append(win))
    wins[1].configure(x=500, y=200)
    d.sync()
    _pump(screen, 0.5)
    assert moved and screen.get_active_window().get_geometry()[:2] == (500, 200)
    # another window gets the focus: the signal, with the one before
    root = d.screen().root
    from Xlib.protocol import event as xev

    ev = xev.ClientMessage(window=wins[0], client_type=d.intern_atom("_NET_ACTIVE_WINDOW"),
                           data=(32, [1, X.CurrentTime, 0, 0, 0]))
    root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
    d.sync()
    _pump(screen, 0.5)
    assert screen.get_active_window().get_class_group_name() == "FirstApp"
    assert events and events[-1] is active
    assert {win.get_class_group_name() for win in screen.get_windows_stacked()} >= {
        "FirstApp", "SecondApp"}
    for w in wins:
        w.destroy()
    d.sync()
    screen.close()
