"""`glance doctor --last`: why Glance did (or did not) show up in the app just used.

glanced keeps a ring of recent decisions (`glance.decisions`): the app's window class, the
feature (typing icon, selection mark, Glance Shot), shown or skipped, and a reason code. This
module turns those into one plain-English line each, with what to do about it. Pure: no
display, no socket (the caller passes `request`), no text from any field.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

NOT_RUNNING = "Glance is not running; run `glance start`"
PAUSED = "Glance is paused; resume from the tray (or run `glance resume`)"
NOTHING_YET = ("Glance has not seen a text field or a selection yet. In Chrome, Slack, Discord "
               "and other Chromium or Electron apps, the text fields can be hidden from "
               "accessibility: run `glance doctor --fix`, then restart the app")
MAX_APPS = 3
EXIT_NOT_RUNNING = 3  # cli.EXIT_NOT_RUNNING (not imported: `glance` starts fast)

FEATURE_LABELS = {"typing": "typing icon", "selection": "selection mark", "shot": "Glance Shot"}

# Window classes (casefolded) -> the name people know the app by.
_APP_NAMES = {
    "google-chrome": "Chrome", "chrome": "Chrome", "chromium": "Chromium",
    "chromium-browser": "Chromium", "brave-browser": "Brave", "brave": "Brave",
    "microsoft-edge": "Edge", "vivaldi-stable": "Vivaldi", "firefox": "Firefox",
    "navigator": "Firefox", "org.mozilla.firefox": "Firefox", "slack": "Slack",
    "discord": "Discord", "code": "VS Code", "signal": "Signal", "element": "Element",
    "obsidian": "Obsidian", "thunderbird": "Thunderbird",
    "gnome-terminal-server": "Terminal", "org.gnome.terminal": "Terminal",
    "org.gnome.ptyxis": "Terminal", "kgx": "Terminal", "org.gnome.console": "Terminal",
    "konsole": "Konsole", "alacritty": "Alacritty", "kitty": "kitty",
    "xterm": "xterm", "wezterm": "WezTerm", "org.wezfurlong.wezterm": "WezTerm",
    "tilix": "Tilix", "terminator": "Terminator", "com.mitchellh.ghostty": "Ghostty",
    "org.gnome.texteditor": "Text Editor", "gedit": "gedit",
    "libreoffice": "LibreOffice", "soffice": "LibreOffice",
}
# Apps whose text fields are hidden from accessibility unless they are asked (or started
# with --force-renderer-accessibility): when only a selection was seen there, say so.
_CHROMIUM = frozenset({"google-chrome", "chrome", "chromium", "chromium-browser", "brave",
                       "brave-browser", "microsoft-edge", "vivaldi-stable", "slack", "discord",
                       "code", "signal", "element", "obsidian"})

_TERMINAL = ("Glance stays out of terminals",
             "to allow a program that runs in one, add it to [privacy] terminal_allowlist")
_PRIVATE_PAGE = (("this page looks private (a bank, sign-in or checkout page), so Glance stays "
                 "out"), "edit the page list in `glance settings privacy`")
_NO_URL = ("the browser did not say which page this is, so Glance played safe",
           "run `glance doctor --fix`, then restart the browser")

# (what happened, what to do about it or None). Reason codes are the same for every feature
# unless a feature has its own line below.
_COMMON: dict[str, tuple[str, str | None]] = {
    "ok": ("shown", None),
    "paused": ("Glance is paused", "resume from the tray (or run `glance resume`)"),
    "password": ("that is a password field; Glance never reads those", None),
    "app_denylist": ("this app is on the privacy deny list",
                     "remove it in `glance settings privacy` to let Glance in"),
    "incognito": ("this is a private (incognito) window; Glance stays out of those", None),
    "url_denylist": _PRIVATE_PAGE,
    "url_unknown": _NO_URL,
    "title_unknown": _NO_URL,
    "terminal": _TERMINAL,
    "app_disabled": ("Glance is switched off for this app",
                     "turn it back on in `glance settings apps`"),
    "too_long": ("the text is longer than Glance reads",
                 "raise [general] max_field_chars to check longer texts"),
    "not_editable": ("that is not an editable text field", None),
    "private": ("Glance treats this as private and stays out", None),
}
_BY_FEATURE: dict[str, dict[str, tuple[str, str | None]]] = {
    "typing": {
        "ok": ("the typing icon was shown", None),
        "no_ai": (("the typing icon was shown, but no AI is connected: only the local "
                  "grammar check runs"), "run `glance backend list` to connect one"),
        "ai_limit": ("the typing icon was shown, but the AI usage limit is reached",
                     "see `glance usage`"),
        "unreadable": (("the app stopped answering accessibility questions, so Glance could "
                       "not read the field"), ("click into the field again; if it keeps "
                       "happening, run `glance doctor`")),
    },
    "selection": {
        "ok": ("the selection mark was shown", None),
        "not_mouse": (("the selection was made with the keyboard; Glance only reacts to mouse "
                      "selections"), ("select with the mouse, or press Super+Alt+A for the "
                      "action bar")),
        "selection_off": ("the selection mark is switched off",
                          "turn it on with `glance features selection on`"),
        "panel_open": ("a Glance panel was already open; Glance shows one thing at a time",
                       "close the panel (Esc) and select again"),
        "typing": ("you were typing just before the selection, so the mark stayed away",
                   "pause for a moment, then select again"),
        "click": ("that was a click, not a selection",
                  "drag over the text, or triple-click a line"),
        "short": ("the selection was too short", ("select a few more words, or lower "
                  "[selection] min_words")),
        "other_window": ("the selection belongs to another window, not the active one",
                         "click into the window that has the selection and select again"),
        "no_owner": ("no app owned the selection when Glance looked", "select again"),
        "moved_on": ("you switched windows before Glance had checked the page",
                     "select again and wait a moment"),
        "terminal": ("Glance stays out of terminals",
                     "to show the mark there too, set [selection] terminals = true"),
    },
    "shot": {
        "ok": ("Glance Shot took a picture", None),
        "shot_off": ("Glance Shot is switched off", "turn it on with `glance features shot on`"),
        "cancelled": ("the Glance Shot was cancelled", None),
    },
}


def app_label(wm_class: str | None) -> str:
    """The app's everyday name from its window class (`google-chrome` -> `Chrome`)."""
    if not wm_class or wm_class == "unknown":
        return "Unknown app"
    name = _APP_NAMES.get(wm_class.casefold())
    if name:
        return name
    last = wm_class.rsplit(".", 1)[-1] if "." in wm_class else wm_class
    return last[:1].upper() + last[1:]


def explain(feature: str, reason: str) -> tuple[str, str | None]:
    """(what happened, what to do or None) for one decision. Never raises: an unknown code
    gets a line that names it."""
    own = _BY_FEATURE.get(feature, {})
    if reason in own:
        return own[reason]
    if reason in _COMMON:
        what, todo = _COMMON[reason]
        if reason == "ok":
            what = f"the {FEATURE_LABELS.get(feature, feature)} was shown"
        return what, todo
    label = FEATURE_LABELS.get(feature, feature)
    return f"the {label} was skipped (reason: {reason})", "run `glance doctor` to check the setup"


def line(entry: dict[str, Any]) -> str:
    """`App: what happened; what to do.` for one ring entry."""
    what, todo = explain(str(entry.get("feature", "")), str(entry.get("reason", "")))
    out = f"{app_label(entry.get('app'))}: {what}"
    return f"{out}; {todo}" if todo else out


def recent(decisions: list[dict[str, Any]], max_apps: int = MAX_APPS) -> list[dict[str, Any]]:
    """The latest decision per (app, feature) for the `max_apps` most recent apps, newest
    first. `decisions` is the ring, oldest first."""
    apps: list[str] = []
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for e in sorted(decisions, key=lambda d: float(d.get("ts", 0)), reverse=True):
        app, feature = str(e.get("app", "unknown")), str(e.get("feature", ""))
        if app not in apps:
            if len(apps) >= max_apps:
                continue
            apps.append(app)
        if (app, feature) in seen:
            continue
        seen.add((app, feature))
        out.append(e)
    return out


def _ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    return f"{s // 3600} h ago"


def _hints(picked: list[dict[str, Any]]) -> list[str]:
    """A Chromium or Electron app where only a selection was seen: its text fields may be
    hidden from accessibility (so the typing icon never had a field)."""
    typed = {e.get("app") for e in picked if e.get("feature") == "typing"}
    out: list[str] = []
    for e in picked:
        app = str(e.get("app", ""))
        if app.casefold() in _CHROMIUM and app not in typed:
            hint = (f"{app_label(app)}: if the typing icon never shows up here, its text fields "
                    "are hidden from accessibility; run `glance doctor --fix`, then restart it")
            if hint not in out:
                out.append(hint)
    return out


SELF_S = 10.0  # a terminal skip this recent is the terminal `glance doctor --last` runs in


def _just_this_terminal(e: dict[str, Any], now: float) -> bool:
    return e.get("reason") == "terminal" and now - float(e.get("ts", 0)) < SELF_S


def report(reply: dict[str, Any] | None, max_apps: int = MAX_APPS) -> dict[str, Any]:
    """The `--json` shape (and what `render` prints) from glanced's `decisions` reply."""
    if reply is None:
        return {"running": False, "message": NOT_RUNNING, "decisions": []}
    now = float(reply.get("now", 0))
    picked = recent([d for d in reply.get("decisions") or [] if not _just_this_terminal(d, now)],
                    max_apps)
    rows = []
    for e in picked:
        what, todo = explain(str(e.get("feature", "")), str(e.get("reason", "")))
        rows.append({
            "app": e.get("app"), "app_label": app_label(e.get("app")),
            "feature": e.get("feature"), "outcome": e.get("outcome"),
            "reason": e.get("reason"), "count": e.get("count", 1),
            "age_s": max(0, round(now - float(e.get("ts", now)))),
            "message": line(e), "what": what, "todo": todo,
        })
    return {"running": True, "paused": bool(reply.get("paused")), "decisions": rows,
            "hints": _hints(picked)}


def render(rep: dict[str, Any]) -> list[str]:
    if not rep.get("running"):
        return [NOT_RUNNING]
    out: list[str] = []
    if rep.get("paused"):
        out.append(PAUSED)
    if not rep["decisions"]:
        out.append(NOTHING_YET)
        return out
    for r in rep["decisions"]:
        times = f", {r['count']} times" if r.get("count", 1) > 1 else ""
        out.append(f"{r['message']} ({_ago(r['age_s'])}{times})")
    out += rep.get("hints", [])
    return out


def main(request: Callable[[str, dict[str, Any]], dict[str, Any] | None],
         as_json: bool, emit: Callable[[str], None] = print) -> int:
    """`glance doctor --last [--json]`; `request(type, payload)` is the CLI's ctl call."""
    import json

    reply = request("decisions", {})
    if reply is not None and not reply.get("ok"):  # an older glanced: an unknown request
        emit("The running Glance is older than this command; restart it: `glance start`")
        return 1
    rep = report(reply)
    if as_json:
        emit(json.dumps(rep))
    else:
        for text in render(rep):
            emit(text)
    return 0 if rep["running"] else EXIT_NOT_RUNNING
