"""Glance's recent decisions, for `glance doctor --last`: why the typing icon, the selection
mark or Glance Shot did (or did not) show up, and in which app.

A small in-memory ring in glanced, never written anywhere. Each entry is a timestamp, the
app's window class, the feature, the outcome and a reason code: never any text the user typed
or selected, and never a window title (a title can name a document or a person). Anything
that does not look like a short token is stored as `unknown`.

Call `record(...)` from the main loop or a worker thread; `snapshot()` is what the ctl
request `decisions` answers.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

CAPACITY = 20
FEATURES = ("typing", "selection", "shot")
OUTCOMES = ("shown", "skipped")
_TOKEN = re.compile(r"^[A-Za-z0-9_.:+-]{1,64}$")


def _token(value: object, default: str = "unknown") -> str:
    return value if isinstance(value, str) and _TOKEN.match(value) else default


class DecisionRing:
    """The last `capacity` decisions. The same decision repeated in a row (a field's every
    snapshot, a burst of keyboard selections) is one entry: its time and count move on."""

    def __init__(self, capacity: int = CAPACITY,
                 clock: Callable[[], float] = time.time) -> None:
        self._ring: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._clock = clock
        self._lock = threading.Lock()
        self._app: Callable[[], str | None] = lambda: None

    def set_app_resolver(self, resolve: Callable[[], str | None]) -> None:
        """Where an app comes from when the caller does not know it (the active window's
        class). It must be quick and never raise much: errors are taken for `unknown`."""
        self._app = resolve

    def record(self, feature: str, outcome: str, reason: str,
               app: str | None = None) -> None:
        if app is None:
            try:
                app = self._app()
            except Exception:  # noqa: BLE001 - a diagnostic must never break a feature
                app = None
        entry = {
            "app": _token(app),
            "feature": feature if feature in FEATURES else "unknown",
            "outcome": outcome if outcome in OUTCOMES else "unknown",
            "reason": _token(reason),
        }
        now = self._clock()
        with self._lock:
            last = self._ring[-1] if self._ring else None
            if last is not None and all(last[k] == entry[k] for k in entry):
                last["ts"] = now
                last["count"] += 1
                return
            self._ring.append({"ts": now, **entry, "count": 1})

    def now(self) -> float:
        return self._clock()

    def snapshot(self) -> list[dict[str, Any]]:
        """Oldest first, as plain dicts (copies)."""
        with self._lock:
            return [dict(e) for e in self._ring]

    def clear(self) -> None:
        with self._lock:
            self._ring.clear()


DECISIONS = DecisionRing()


def record(feature: str, outcome: str, reason: str, app: str | None = None) -> None:
    """Add one decision to glanced's ring (see `DecisionRing.record`)."""
    DECISIONS.record(feature, outcome, reason, app)


def request(paused: Callable[[], bool]) -> dict[str, Any]:
    """The ctl reply to `decisions`."""
    return {"ok": True, "now": DECISIONS.now(), "paused": bool(paused()),
            "decisions": DECISIONS.snapshot()}
