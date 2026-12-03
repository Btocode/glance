"""XlibScreen: the active window and its neighbours on X11, from the window manager's own
properties (EWMH), for glance-capture.

AtspiPort was written against Wnck, which keeps a model of every window on the screen and
loads GDK to do it (~20 MB in glance-capture). Capture needs much less, so this module
offers the small part of Wnck's Screen/Window API that AtspiPort uses, over python-xlib
(already loaded for write-back):

- `get_active_window()` (`_NET_ACTIVE_WINDOW`), `get_windows_stacked()`
  (`_NET_CLIENT_LIST_STACKING`, bottom to top) and the `active-window-changed` signal;
- per window `get_pid()` (`_NET_WM_PID`), `get_class_group_name()` /
  `get_class_instance_name()` (`WM_CLASS`), `get_name()`, `get_geometry()` (the frame the
  window manager put around it, as Wnck reports it) and `geometry-changed`.

Window titles are read when asked for, never kept or logged. Events come in on a connection
of this module's own, watched from the GLib main loop.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from Xlib import X, Xatom, display, error

from glance.log import log_event


class XWindow:
    """One client window (`xid`: the window the client created, not the WM's frame)."""

    def __init__(self, screen: XlibScreen, xid: int) -> None:
        self._screen = screen
        self.xid = xid
        self._pid: int | None = None
        self._class: tuple[str, str] | None = None
        self._frame: Any = None  # the root's child that holds this window
        self._handlers: dict[int, tuple[str, Callable[..., Any]]] = {}
        self._next = 1

    def _win(self) -> Any:
        return self._screen._d.create_resource_object("window", self.xid)

    # the Wnck.Window surface AtspiPort uses

    def get_pid(self) -> int:
        if self._pid is None:
            v = self._screen._prop(self._win(), self._screen._a_pid, Xatom.CARDINAL)
            self._pid = int(v[0]) if v else 0
        return self._pid

    def _wm_class(self) -> tuple[str, str]:
        if self._class is None:
            try:
                cls = self._win().get_wm_class()
            except (error.XError, error.BadWindow):
                cls = None
            finally:
                self._screen._drain_soon()
            self._class = (cls[0] or "", cls[1] or "") if cls else ("", "")
        return self._class

    def get_class_group_name(self) -> str:
        return self._wm_class()[1]

    def get_class_instance_name(self) -> str:
        return self._wm_class()[0]

    def get_name(self) -> str:
        s = self._screen
        v = s._prop(self._win(), s._a_name, s._a_utf8)
        if v:
            return bytes(v).decode("utf-8", "replace")
        try:
            name = self._win().get_wm_name()
        except (error.XError, error.BadWindow):
            return ""
        finally:
            s._drain_soon()
        return name.decode("latin-1", "replace") if isinstance(name, bytes) else (name or "")

    def frame(self) -> Any:
        """The top-level ancestor (the WM's frame, or the window itself if not reparented)."""
        if self._frame is None:
            s = self._screen
            node = self._win()
            try:
                while True:
                    tree = node.query_tree()
                    if tree.parent.id in (0, s._root.id):
                        break
                    node = tree.parent
            except (error.XError, error.BadWindow):
                return None
            finally:
                s._drain_soon()
            self._frame = node
        return self._frame

    def get_geometry(self) -> tuple[int, int, int, int]:
        """The window's frame on the screen (x, y, width, height), as Wnck gives it."""
        f = self.frame()
        if f is None:
            return (0, 0, 0, 0)
        try:
            g = f.get_geometry()
            at = f.translate_coords(self._screen._root, 0, 0)
        except (error.XError, error.BadWindow):
            return (0, 0, 0, 0)
        finally:
            self._screen._drain_soon()
        # translate_coords gives the root's origin in the frame: the frame's is its negative
        return (-int(at.x), -int(at.y), int(g.width), int(g.height))

    def connect(self, signal: str, cb: Callable[..., Any]) -> int:
        hid = self._next
        self._next += 1
        self._handlers[hid] = (signal, cb)
        if signal == "geometry-changed":
            self._screen._watch_geometry(self)
        return hid

    def disconnect(self, hid: int) -> None:
        self._handlers.pop(hid, None)
        if not any(sig == "geometry-changed" for sig, _cb in self._handlers.values()):
            self._screen._unwatch_geometry(self)

    def emit(self, signal: str) -> None:
        for sig, cb in list(self._handlers.values()):
            if sig == signal:
                cb(self)


class XlibScreen:
    """Wnck.Screen's surface for AtspiPort, over EWMH properties on an X connection."""

    def __init__(self, dpy: Any = None,
                 watch_fd: Callable[[int, Callable[[], bool]], Any] | None = None,
                 idle: Callable[[Callable[[], bool]], Any] | None = None) -> None:
        self._d = dpy if dpy is not None else display.Display()
        self._root = self._d.screen().root
        atom = self._d.intern_atom
        self._a_active = atom("_NET_ACTIVE_WINDOW")
        self._a_stacking = atom("_NET_CLIENT_LIST_STACKING")
        self._a_pid = atom("_NET_WM_PID")
        self._a_name = atom("_NET_WM_NAME")
        self._a_utf8 = atom("UTF8_STRING")
        self._windows: dict[int, XWindow] = {}
        self._active: XWindow | None = None
        self._stacked: list[XWindow] = []
        self._handlers: list[Callable[..., Any]] = []
        self._geometry: dict[int, XWindow] = {}  # frame id -> window whose frame is watched
        self._drain_queued = False
        self._root.change_attributes(event_mask=X.PropertyChangeMask)
        self._d.flush()
        if watch_fd is None or idle is None:
            from gi.repository import GLib

            def watch_fd(fd: int, fn: Callable[[], bool]) -> Any:
                return GLib.io_add_watch(fd, GLib.PRIORITY_DEFAULT, GLib.IO_IN,
                                         lambda *_a: fn())

            def idle(fn: Callable[[], bool]) -> Any:
                return GLib.idle_add(fn)

        self._idle = idle
        watch_fd(self._d.fileno(), self._pump)
        self.force_update()

    # ------------------------------------------------------------------ Wnck.Screen surface

    def force_update(self) -> None:
        self._read_active()
        self._read_stacking()

    def get_active_window(self) -> XWindow | None:
        return self._active

    def get_windows_stacked(self) -> list[XWindow]:
        return list(self._stacked)

    def get_windows(self) -> list[XWindow]:
        return self.get_windows_stacked()

    def connect(self, signal: str, cb: Callable[..., Any]) -> int:
        if signal == "active-window-changed":
            self._handlers.append(cb)
        return len(self._handlers)

    # ------------------------------------------------------------------ X

    def _prop(self, win: Any, atom: int, kind: int) -> Any:
        try:
            p = win.get_full_property(atom, kind)
        except (error.XError, error.BadWindow):
            return None
        finally:
            self._drain_soon()
        return p.value if p is not None else None

    def _window(self, xid: int) -> XWindow:
        win = self._windows.get(xid)
        if win is None:
            win = self._windows[xid] = XWindow(self, xid)
        return win

    def _read_active(self) -> None:
        v = self._prop(self._root, self._a_active, X.AnyPropertyType)
        xid = int(v[0]) if v is not None and len(v) else 0
        new = self._window(xid) if xid else None
        if new is not self._active:
            previous, self._active = self._active, new
            for cb in list(self._handlers):
                try:
                    cb(self, previous)
                except Exception as e:  # noqa: BLE001 - one handler must not stop the rest
                    log_event("xscreen_handler_error", kind=type(e).__name__)

    def _read_stacking(self) -> None:
        v = self._prop(self._root, self._a_stacking, X.AnyPropertyType)
        ids = [int(x) for x in v] if v is not None else []
        self._stacked = [self._window(xid) for xid in ids]
        alive = set(ids) | ({self._active.xid} if self._active is not None else set())
        for xid in list(self._windows):  # forget closed windows (and what was cached of them)
            if xid not in alive:
                del self._windows[xid]

    def _watch_geometry(self, win: XWindow) -> None:
        f = win.frame()
        if f is None:
            return
        try:
            f.change_attributes(event_mask=X.StructureNotifyMask)
            self._d.flush()
        except (error.XError, error.BadWindow):
            return
        self._geometry[f.id] = win

    def _unwatch_geometry(self, win: XWindow) -> None:
        f = win._frame
        if f is not None and self._geometry.pop(f.id, None) is not None:
            try:
                f.change_attributes(event_mask=X.NoEventMask)
                self._d.flush()
            except (error.XError, error.BadWindow):
                pass

    def _drain_soon(self) -> None:
        """A request that waited for its reply may have read events into python-xlib's
        queue: the socket then stays quiet and the io watch would not see them. Look at the
        queue once the current callback is done."""
        if not self._drain_queued:
            self._drain_queued = True
            self._idle(self._drain_idle)

    def _drain_idle(self) -> bool:
        self._drain_queued = False
        self._pump()
        return False

    def _pump(self) -> bool:
        try:
            while self._d.pending_events():
                self._event(self._d.next_event())
        except (error.ConnectionClosedError, OSError):
            log_event("xscreen_lost")
            return False
        return True

    def _event(self, ev: Any) -> None:
        if ev.type == X.PropertyNotify and ev.window.id == self._root.id:
            if ev.atom == self._a_active:
                self._read_active()
            elif ev.atom == self._a_stacking:
                self._read_stacking()
        elif ev.type == X.ConfigureNotify:
            win = self._geometry.get(ev.window.id)
            if win is not None:
                win.emit("geometry-changed")
        elif ev.type == X.DestroyNotify:
            self._geometry.pop(ev.window.id, None)

    def close(self) -> None:
        try:
            self._d.close()
        except Exception as e:  # noqa: BLE001 - the server may be gone already
            log_event("xscreen_close_failed", kind=type(e).__name__)
