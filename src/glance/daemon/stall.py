"""A main-loop stall watchdog: why did Glance react late?

Everything glanced draws and every click it reacts to goes through the GLib main loop, so
anything that blocks it (a slow call that should have been on a worker thread) delays the
whole UI. A heartbeat on the main loop marks it alive every `BEAT_MS`; a daemon thread
checks the heartbeat, and when the loop has not beaten for `STALL_S` it logs
`main_loop_stall` with where the main thread is (file:line of Glance's own frames, code
locations only: never any text), once per stall, and `main_loop_stall_over ms=...` with
how long it lasted.
"""
from __future__ import annotations

import re
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from glance.log import log_event

BEAT_MS = 500   # few wake-ups: a laptop's battery pays for each one
STALL_S = 1.2   # no beat for this long: blocked (for over ~0.7 s past a missed beat)
CHECK_S = 0.5
MAX_FRAMES = 6
_UNSAFE = re.compile(r"[^A-Za-z0-9_.:/+-]")  # what a log token may not hold ("<lambda>")


def where(frame: Any, max_frames: int = MAX_FRAMES) -> list[str]:
    """The innermost Glance frames of a stack, innermost first, each "module:line:fn"
    (a short log token: code locations, no values)."""
    out: list[str] = []
    while frame is not None and len(out) < max_frames:
        name = str(frame.f_globals.get("__name__", ""))
        if name == "glance" or name.startswith("glance."):  # Glance's own code, by module
            at = f"{name.removeprefix('glance.')}:{frame.f_lineno}:{frame.f_code.co_name}"
            out.append(_UNSAFE.sub("_", at)[-64:])
        frame = frame.f_back
    return out or ["outside_glance"]


class StallWatch:
    def __init__(self, add_timeout: Callable[[int, Callable[[], bool]], Any],
                 now: Callable[[], float] = time.monotonic,
                 frames: Callable[[], dict[int, Any]] = sys._current_frames) -> None:
        self._add_timeout, self._now, self._frames = add_timeout, now, frames
        self._beat = now()
        self._main = threading.get_ident()
        self._stalled_at: float | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        self._add_timeout(BEAT_MS, self._heartbeat)
        threading.Thread(target=self._run, name="glance-stall-watch", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _heartbeat(self) -> bool:
        self._beat = self._now()
        return True

    def _run(self) -> None:
        while not self._stop.wait(CHECK_S):
            try:
                self.check()
            except Exception:  # noqa: BLE001 - a diagnostic must never take anything down
                return

    def check(self) -> None:
        """One look (the thread's loop; tests call it directly)."""
        gap = self._now() - self._beat
        if gap >= STALL_S and self._stalled_at is None:
            self._stalled_at = self._beat
            frame = self._frames().get(self._main)
            log_event("main_loop_stall", **{f"at{i}": at for i, at in enumerate(where(frame))})
        elif gap < STALL_S and self._stalled_at is not None:
            ms = round((self._beat - self._stalled_at) * 1000)
            self._stalled_at = None
            log_event("main_loop_stall_over", ms=ms)
