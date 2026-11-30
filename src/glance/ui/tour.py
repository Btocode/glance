"""The welcome tour: what Glance does, in five steps, with this user's own shortcuts.

X11 shows it once, in the "How to use Glance" window (the tray's item, the shortcuts below
it); GNOME on Wayland, where glanced draws no windows of its own, sends one notification.
Pure: the steps and the once-only stamp.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from glance.ui.look import chord_keys

WELCOME_TITLE = "Welcome to Glance"
TITLE = "How to use Glance"


@dataclass(frozen=True)
class Step:
    glyph: str  # a `look.GLYPHS` name
    title: str
    body: str
    keys: tuple[str, ...] = ()  # keycaps of the step's shortcut, if it has one


def _keys(hotkeys: dict[str, str], name: str, mac: bool) -> tuple[str, ...]:
    chord = hotkeys.get(name, "")
    return tuple(chord_keys(chord, mac)) if chord else ()


def steps(hotkeys: dict[str, str], mac: bool = False) -> tuple[Step, ...]:
    return (
        Step("pen", "While you type",
             "A small Glance icon sits beside the text field. It checks as you write; "
             "right-click it for tones: Formal, Diplomatic, Shorter, Friendlier…"),
        Step("spark", "Select any text",
             "Let go of the mouse and the Glance mark appears: Explain, Summarize, Translate, "
             "Copy. ⋯ has Reply and the tones.", _keys(hotkeys, "selection", mac)),
        Step("ask", "Tell Glance",
             "Type what you want: “formal”, “translate to Spanish”, “reply politely "
             "declining”. It works on the selection, or on the field you are in.",
             _keys(hotkeys, "tell", mac)),
        Step("box", "Glance Shot",
             "Pick part of the screen: copy its text, explain it, translate it or ask "
             "about it.", _keys(hotkeys, "shot", mac)),
        Step("heart", "Make it yours",
             "Settings ▸ Your voice tells Glance how you write; “Save as a tone” keeps a "
             "Rewrite… you like; “glance backend use local” keeps everything on this computer."),
    )


def notification(hotkeys: dict[str, str]) -> tuple[str, str]:
    """The one Wayland notification: (title, body)."""
    tell = "+".join(_keys(hotkeys, "tell", False))
    body = ("Select text to see the Glance mark, right-click the icon beside a text field for "
            "tones")
    body += f", or press {tell} and type what you want." if tell else "."
    return WELCOME_TITLE, body


class TourStamp:
    """Whether the tour was shown: a file in the state directory (it holds nothing typed)."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def seen(self) -> bool:
        return self._path.exists()

    def mark(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text("1\n")
        except OSError:
            pass  # at worst the tour shows once more
