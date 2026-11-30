"""The "Keyboard shortcuts" window (the tray's item): Glance's chords as keycap rows. Main
thread only; it opens only when asked and takes nothing away from the app being written in
until then."""
from __future__ import annotations

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk

from glance.ui.overlay_gtk import _classes, _keycaps, _label, _mark, glyph_path
from glance.ui.shortcut_table import ICON_TIP
from glance.ui.theme import install, rgb
from glance.ui.tour import TITLE as TOUR_TITLE
from glance.ui.tour import WELCOME_TITLE, Step

TITLE = "Keyboard shortcuts"
COLUMNS = 2


class ShortcutsWindow:
    """`show(rows)`: rows of (keycaps, what it does), from `shortcut_table.glance_shortcuts`."""

    def __init__(self) -> None:
        install()  # the same look as the other windows
        w = self.window = Gtk.Window(title=f"Glance — {TITLE}")
        w.set_resizable(False)
        w.set_border_width(0)
        w.set_position(Gtk.WindowPosition.CENTER)
        _classes(w, "glance-root", "glance-window")
        w.connect("delete-event", self._on_delete)
        w.connect("key-press-event", self._on_key)
        self._box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self._box.set_margin_start(22)
        self._box.set_margin_end(22)
        self._box.set_margin_top(18)
        self._box.set_margin_bottom(18)
        w.add(self._box)

    def show(self, rows: list[tuple[list[str], str]], steps: tuple[Step, ...] = (),
             welcome: bool = False) -> None:
        """`steps`: the tour (`tour.steps`) above the shortcuts; `welcome`: the first run's
        title."""
        for child in self._box.get_children():
            self._box.remove(child)
            child.destroy()
        header = Gtk.Box(spacing=10)
        header.pack_start(_mark(22), False, False, 0)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = (WELCOME_TITLE if welcome else TOUR_TITLE) if steps else TITLE
        self.window.set_title(f"Glance — {title}")
        titles.pack_start(_label(title, "glance-title", wrap=False), False, False, 0)
        sub = ("What Glance does, and the keys for each." if steps
               else "Glance works with the keyboard first.")
        titles.pack_start(_label(sub, "glance-meta", wrap=False), False, False, 0)
        header.pack_start(titles, True, True, 0)
        self._box.pack_start(header, False, False, 0)
        if steps:
            self._box.pack_start(self._steps(steps), False, False, 0)
            self._box.pack_start(_label(TITLE, "glance-what", wrap=False), False, False, 0)
        grid = Gtk.Grid(row_spacing=10, column_spacing=14)
        per = (len(rows) + COLUMNS - 1) // COLUMNS
        for i, (keys, what) in enumerate(rows):
            col, row = divmod(i, per)
            caps = _keycaps(keys, plus=True)
            caps.set_halign(Gtk.Align.START)
            grid.attach(caps, col * 2, row, 1, 1)
            label = _label(what, "glance-what", wrap=False)
            label.set_margin_end(18 if col < COLUMNS - 1 else 0)
            grid.attach(label, col * 2 + 1, row, 1, 1)
        self._box.pack_start(grid, False, False, 0)
        tip = _label(ICON_TIP, "glance-meta", chars=90)
        tip.set_max_width_chars(90)
        self._box.pack_start(tip, False, False, 0)
        bar = Gtk.Box()
        close = _classes(Gtk.Button(label="Close"), "glance-secondary")
        close.connect("clicked", lambda _b: self.window.hide())
        bar.pack_end(close, False, False, 0)
        self._box.pack_start(bar, False, False, 0)
        self._box.show_all()
        self.window.show()
        self.window.present()

    def _steps(self, steps: tuple[Step, ...]) -> Gtk.Widget:
        grid = Gtk.Grid(row_spacing=12, column_spacing=12)
        for i, step in enumerate(steps):
            grid.attach(_glyph(step.glyph), 0, i, 1, 1)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            head = Gtk.Box(spacing=8)
            head.pack_start(_label(step.title, "glance-what", wrap=False), False, False, 0)
            if step.keys:
                head.pack_start(_keycaps(list(step.keys), plus=True), False, False, 0)
            col.pack_start(head, False, False, 0)
            body = _label(step.body, "glance-meta", chars=70)
            body.set_max_width_chars(70)
            col.pack_start(body, False, False, 0)
            grid.attach(col, 1, i, 1, 1)
        return grid

    def _on_key(self, _w: Gtk.Window, event: Gdk.EventKey) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self.window.hide()
            return True
        return False

    def _on_delete(self, _w: Gtk.Window, _e: Gdk.Event) -> bool:
        self.window.hide()
        return True


def _glyph(name: str, px: int = 18) -> Gtk.Widget:
    area = Gtk.DrawingArea()
    area.set_size_request(px, px)
    area.set_valign(Gtk.Align.START)
    area.set_margin_top(2)

    def draw(_w: Gtk.Widget, cr: object) -> bool:
        import cairo

        glyph_path(cr, name, 0.5, 0.5, px - 1)
        cr.set_source_rgb(*rgb(install().tokens, "accent"))  # type: ignore[attr-defined]
        cr.set_line_width(1.6)  # type: ignore[attr-defined]
        cr.set_line_cap(cairo.LINE_CAP_ROUND)  # type: ignore[attr-defined]
        cr.set_line_join(cairo.LINE_JOIN_ROUND)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        return True

    area.connect("draw", draw)
    return area
