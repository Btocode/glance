"""Draws the Glance Assistant's tone cards (`GtkOverlay._cards`) on whatever $DISPLAY is (a
private Xvfb, see tests/test_personalisation_xvfb.py): six built-in tones, two saved ones
and "Save as a tone". Prints one JSON line: the cards per row and their widths."""
import json
import time

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from glance.ui.overlay_gtk import GtkOverlay
from glance.ui.panel_model import ToneChip


def pump(seconds):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


def main():
    chips = tuple(ToneChip(k, k.title(), n) for n, k in enumerate(
        ("friendlier", "more_direct", "shorter", "professional", "formal", "diplomatic"), 1))
    chips += (ToneChip("my:Pirate", "Pirate", None), ToneChip("my:Poet", "Poet", None),
              ToneChip("save_tone", "Save as a tone", None, "As “Rhyme it”", "ready"))
    overlay = GtkOverlay(lambda: None, lambda action, a: None)
    win = Gtk.Window()
    win.set_default_size(640, 200)
    column = overlay._cards(chips)
    win.add(column)
    win.show_all()
    pump(0.4)
    rows = []
    for row in column.get_children():
        rows.append([[c.get_name(), c.get_allocated_width()] for c in row.get_children()])
    print(json.dumps({"rows": rows}))


if __name__ == "__main__":
    main()
