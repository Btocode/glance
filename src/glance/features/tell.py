"""Tell Glance: one shortcut, then type what you want ("formal", "translate to Spanish",
"explain", "reply politely declining", anything else).

The shortcut opens the one-line entry every "Rewrite as…" uses (`OverlayPort.ask_text`),
near the caret (or the pointer, for a selection), with a few suggestion chips under it. What
was typed is routed by `tell_route.route`; then:

  * text selected in the active window (it owns the selection: nothing is read to know
    that) is read only now, after the request, through select-anything's gate, and the
    answer opens in the selection actions' result panel (Copy, Replace selection where the
    verified write-back can do it);
  * otherwise the focused field's text is the target: a tone or a custom instruction is the
    AI coordinator's rewrite (in the panel, selected, Alt+Enter applies it), as "Rewrite
    as…"; explain, summarize, translate, fix grammar and reply open the result panel on the
    field's text.

What was typed and what was selected live only in memory, for as long as their panel is
open; nothing is logged but the kind of action. No GTK here.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from glance.features import tell_route as tr
from glance.features.select_anything import NO_SELECTION, TOO_LONG
from glance.log import log_event
from glance.protocol import FieldSnapshot, text_sha256
from glance.ui.placement import clamp_to_monitor
from glance.ui.ports import WindowInfo

NOTHING = "Click in a text field or select some text, then ask Glance"
ENTRY_SIZE = (440, 120)  # about the entry's size, to keep it on the monitor
_GAP = 8


class TellGlance:
    """See the module docstring. Every method runs on the main loop."""

    def __init__(self, *, controller: Any, ai: Any, actions_bar: Any, select_anything: Any,
                 selection: Any, overlay: Any, notifier: Any, cfg: Callable[[], Any],
                 run_read: Callable[[Callable[[], Any], Callable[[Any], None]], None]) -> None:
        self._c = controller
        self._ai = ai
        self._bar = actions_bar
        self._sa = select_anything
        self._selection = selection
        self._overlay = overlay
        self._notifier = notifier
        self._cfg = cfg
        self._run_read = run_read
        self._ticket = 0  # bumped by every trigger: a late answer or read is dropped

    def trigger(self) -> None:
        """The shortcut: the entry, near the caret or the selection."""
        if self._c.status()["paused"]:
            return
        self._ticket += 1
        ticket = self._ticket
        cur = self._c.current
        field = None if cur is None or cur.gated else cur
        owner, active = self._selection.owner(), self._selection.active()
        selected = owner is not None and active is not None and owner.xid == active.xid
        if field is None and not selected:
            self._notifier.notify(NOTHING, "")
            return
        self._bar.hide()
        self._bar.close()
        self._sa.close()
        self._c.close_panel()
        at = self._place(field, selected)
        log_event("tell_open", target="selection" if selected else "field")
        self._overlay.ask_text(
            tr.PROMPT, lambda text, back: self._answered(ticket, field, selected, text, back),
            at=at, placeholder=tr.PLACEHOLDER, chips=tr.SUGGESTIONS)

    def _place(self, field: FieldSnapshot | None, selected: bool) -> tuple[int, int]:
        """Under the caret line; for a selection (or a field without a caret), at the
        pointer, which made the selection."""
        rect = None
        if field is not None and not selected:
            rect = field.caret_rect or field.field_rect
        if rect is not None:
            x, y = rect.x, rect.y + rect.h + _GAP
        else:
            px, py = self._selection.pointer()
            x, y = px, py + 2 * _GAP
        return clamp_to_monitor(x, y, ENTRY_SIZE, self._overlay.monitors())

    # ------------------------------------------------------------------ the request

    def _answered(self, ticket: int, field: FieldSnapshot | None, selected: bool, text: str,
                  back: bool) -> None:
        if ticket != self._ticket:
            return
        r = tr.route(text)
        if r is None:
            return
        log_event("tell_request", action=r.action)
        if not selected:
            self._on_field(r, field, back)
            return

        def refused() -> None:  # not this selection: the field, when there is one
            if ticket == self._ticket and field is not None:
                self._on_field(r, field, back)

        self._sa.gated(lambda active: self._read(ticket, r, field, back, active),
                       quiet=field is not None, current=lambda: ticket == self._ticket,
                       on_refused=refused)

    def _read(self, ticket: int, r: tr.Route, field: FieldSnapshot | None, back: bool,
              active: WindowInfo) -> None:
        if ticket != self._ticket:
            return
        limit = self._cfg().general.max_field_chars
        point = self._selection.pointer()
        self._run_read(lambda: self._selection.primary_text(limit * 4),
                       lambda text: self._got(ticket, r, field, back, active, point, text))

    def _got(self, ticket: int, r: tr.Route, field: FieldSnapshot | None, back: bool,
             active: WindowInfo, point: tuple[int, int], text: str | None) -> None:
        if ticket != self._ticket:
            return
        if text is None or not text.strip():
            if field is not None:
                self._on_field(r, field, back)  # nothing selected after all: the field
            else:
                self._notifier.notify(NO_SELECTION, "")
            return
        if len(text) > self._cfg().general.max_field_chars:
            self._notifier.notify(TOO_LONG, "")
            return
        self._bar.perform(active, text, point, r.action, tone=r.tone,
                          instruction=r.instruction, language=r.language)

    def _on_field(self, r: tr.Route, field: FieldSnapshot | None, back: bool) -> None:
        if field is None:
            self._notifier.notify(NOTHING, "")
            return
        if r.action in ("tone", "custom"):
            tone = r.tone or "custom"
            self._ai.rewrite_when_back(field.field_id, text_sha256(field.text), tone,
                                       r.instruction, back)
            return
        if not field.text.strip():
            self._notifier.notify(NOTHING, "")
            return
        window = WindowInfo(field.wm_class, field.title, field.pid, 0, field.window_rect)
        rect = field.caret_rect or field.field_rect
        point = (rect.x, rect.y + rect.h + _GAP) if rect is not None else \
            self._selection.pointer()
        self._bar.perform(window, field.text, point, r.action, tone=r.tone,
                          instruction=r.instruction, language=r.language)
