"""Drives Tell Glance's entry (GtkOverlay.ask_text with its suggestion chips) on whatever
$DISPLAY is; prints one JSON line.

    tell_probe.py [--shots DIR]

Run by tests/test_tell_xvfb.py against a private Xvfb server: it clicks and types with XTEST,
so never point it at a display somebody is using. With --shots it saves tell-<theme>.png
(light and dark) in DIR.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk
from Xlib import XK, X, display
from Xlib.ext import xtest

from glance.features.tell_route import PLACEHOLDER, PROMPT, SUGGESTIONS
from glance.ui.overlay_gtk import GtkOverlay

AT = (200, 180)


def pump(seconds: float) -> None:
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


def walk(widget, kind):
    if isinstance(widget, kind):
        yield widget
    if isinstance(widget, Gtk.Container):
        for c in widget.get_children():
            yield from walk(c, kind)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots")
    args = ap.parse_args()
    overlay = GtkOverlay(lambda: None, lambda _action, _args: None)
    d = display.Display()
    out: dict = {}
    answers: list = []

    def click(widget: Gtk.Widget) -> None:
        win = widget.get_toplevel()
        wx, wy = win.get_window().get_origin()[1:]
        bx, by = widget.translate_coordinates(win, 0, 0)
        a = widget.get_allocation()
        xtest.fake_input(d, X.MotionNotify, x=wx + bx + a.width // 2, y=wy + by + a.height // 2)
        xtest.fake_input(d, X.ButtonPress, 1)
        xtest.fake_input(d, X.ButtonRelease, 1)
        d.sync()
        pump(0.3)
        # Off the entry again: with no window manager here, X gives the focus to whatever
        # window is under the pointer, and a new entry opened under it would lose it.
        xtest.fake_input(d, X.MotionNotify, x=5, y=5)
        d.sync()
        pump(0.1)

    def key(name: str) -> None:
        code = d.keysym_to_keycode(XK.string_to_keysym(name))
        xtest.fake_input(d, X.KeyPress, code)
        xtest.fake_input(d, X.KeyRelease, code)
        d.sync()

    def typed(text: str) -> None:
        for ch in text:
            shift = ch.isupper()
            if shift:
                xtest.fake_input(d, X.KeyPress, d.keysym_to_keycode(XK.XK_Shift_L))
            key(ch.lower() if ch != " " else "space")
            if shift:
                xtest.fake_input(d, X.KeyRelease, d.keysym_to_keycode(XK.XK_Shift_L))
                d.sync()
        pump(0.2)

    def ask() -> Gtk.Window:
        overlay.ask_text(PROMPT, lambda text, back: answers.append([text, back]), at=AT,
                         placeholder=PLACEHOLDER, chips=SUGGESTIONS)
        pump(0.4)
        return overlay.ask_window

    def chip(win: Gtk.Window, label: str) -> Gtk.Button:
        return next(b for b in walk(win, Gtk.Button) if b.get_label() == label)

    for dark in (False, True):
        theme = "dark" if dark else "light"
        overlay._theme.force(dark)
        pump(0.1)
        win = ask()
        entry = next(walk(win, Gtk.Entry))
        x, y = win.get_window().get_origin()[1:]
        w, h = win.get_size()
        out[f"window_{theme}"] = [x, y, w, h]
        out[f"chips_{theme}"] = [b.get_label() for b in walk(win, Gtk.Button)]
        out[f"chips_focusable_{theme}"] = any(b.get_can_focus() for b in walk(win, Gtk.Button))
        out[f"placeholder_{theme}"] = entry.get_placeholder_text()
        out[f"entry_focus_{theme}"] = entry.is_focus()
        if args.shots:
            pad = 16
            pix = Gdk.pixbuf_get_from_window(Gdk.get_default_root_window(), max(0, x - pad),
                                             max(0, y - pad), w + 2 * pad, h + 2 * pad)
            pix.savev(str(Path(args.shots) / f"tell-{theme}.png"), "png", [], [])
        overlay._ask_close()  # Esc's path: nothing is answered
        pump(0.2)

    out["after_cancel"] = list(answers)

    # A chip that is the whole request submits it at once.
    win = ask()
    click(chip(win, "Formal"))
    out["formal_answer"] = list(answers)
    out["closed_after_formal"] = overlay.ask_window is None
    answers.clear()

    # "Translate…" fills the entry in and waits for the language, typed with the keyboard.
    win = ask()
    entry = next(walk(win, Gtk.Entry))
    click(chip(win, "Translate…"))
    out["translate_text"] = entry.get_text()
    out["open_after_translate_chip"] = overlay.ask_window is win
    out["entry_focus_after_chip"] = entry.is_focus()
    typed("Spanish")
    out["translate_typed"] = entry.get_text()
    key("Return")
    pump(0.4)
    out["translate_answer"] = list(answers)
    answers.clear()

    # Escape closes it without an answer.
    win = ask()
    typed("shorter")
    key("Escape")
    pump(0.3)
    out["escape_answer"] = list(answers)
    out["closed_after_escape"] = overlay.ask_window is None

    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
