"""AI coordinator: tone analysis and tone rewrites, plugged into the Controller through its
hooks. No GTK.

Everything here runs on the main loop except the jobs handed to `run_bg`, which are the only
place the supervisor's blocking calls (`auto_allowed`, `status`, `analyze`, `rewrite`) are
made. The user's text is shielded before it reaches the supervisor; results live in memory
only: analyses in the LRU cache keyed by a hash, rewrites for as long as the exact text they
were made for stays in the focused field.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import Any, TypeVar

from glance.audience.resolver import AudienceResolver, Resolved
from glance.backends.anchor import analysis_to_issues
from glance.backends.base import Analysis, BackendError
from glance.backends.corrected import corrected_issues
from glance.backends.prompts import TONES
from glance.backends.supervisor import AiUnavailable, BackendSupervisor
from glance.clock import Clock, Handle
from glance.daemon.cache import LruCache, cache_key
from glance.daemon.controller import Controller
from glance.daemon.rewrite import RewriteOutcome, partial_text, rewrite_text
from glance.diffing import DiffOp, word_diff
from glance.features import my_tones
from glance.features.sharpener import blanks
from glance.grammar.corrections import CORRECTION_KINDS, ai_kind
from glance.grammar.issues import Issue
from glance.grammar.langdetect import Language
from glance.log import log_event
from glance.privacy.redact import Shielded, shield
from glance.protocol import ApplyResult, FieldSnapshot, text_sha256
from glance.ui.panel_model import PanelView, ToneChip
from glance.ui.ports import OverlayPort
from glance.ui.strip_model import Segment, StripView
from glance.wordlimit import DEFAULT_MAX_WORDS, count_words, limit_notice, word_window

T = TypeVar("T")

_PLACEHOLDER = re.compile(r"\[\[GLANCE_([SE])\d+\]\]")
HIDDEN = "[hidden]"  # shown where the model's prose mentions a secret's placeholder

CUSTOM = "custom"
ASK_PROMPT = TONES[CUSTOM].label  # "Rewrite as…"
HOTKEY_CHIPS = 4  # Super+Alt+1..4
SPECULATE_IDLE_MS = 3000  # idle time before the first chips are pre-generated
SPECULATE_CHIPS = 2
RENDER_MS = 100  # a streaming preview is redrawn at most this often
# How long a field may be out of sight and still get the rewrite that was asked for it: the
# "Rewrite as…" entry takes the focus, and so, for a moment, does every global hotkey (the
# key grab makes the app report a blur). It must come back as the same field, same text.
AWAIT_FIELD_MS = 2000
AWAIT_COPY_MS = 60_000  # the same, when the rewrite will only be offered as a copy
NO_CHANGE = "No change suggested"
_COPY = "Copy the rewrite instead."
BANNERS = {
    "no_change": NO_CHANGE,
    "limit": "AI paused (limit)",
    "none": "Connect an AI: run `glance backend list` to see how",
    "battery": "AI is on demand only while on battery",
    "failed": "The rewrite did not work. Try again.",
    "placeholders": "The rewrite lost a mention, link or other protected part. " + _COPY,
    "objects": "This field holds embedded content a rewrite cannot keep. " + _COPY,
    "rich": "Typing this back would flatten mentions, links or emoji here. " + _COPY,
}
BACKEND_TITLES = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini",
                  "opencode": "OpenCode", "api": "the API",
                  "local": "the local model"}
QUICK = " — showing quick fixes"
# The strip's muted line when the AI part of a requested check did not come back.
FAILED_NOTES = {
    "timeout": "AI check timed out" + QUICK,
    "limit": "AI paused (limit)" + QUICK,
    "battery": "AI is off on battery" + QUICK,
    "unavailable": "AI not available" + QUICK,
    "auth": "AI signed out" + QUICK,
    "rate_limit": "AI rate limited" + QUICK,
    "failed": "AI check failed" + QUICK,
}


# A text in another language (`grammar.langdetect`): the local checker knows English only,
# so without an AI's answer there is nothing to show but this line.
LANGUAGE_NO_AI = "{name}: connect an AI to check this language"
LANGUAGE_LIMIT = "{name}: AI paused (limit)"


def checking_line(backend: str) -> str:
    return f"Checking with {backend}…"


COPY_ONLY = "Glance could not get back to your window. " + _COPY
# Outcomes worth remembering for the text they were made for; the rest may work next time.
_KEEP = (None, "no_change", "placeholders", "objects", "rich")


@dataclass(frozen=True)
class _Entry:
    """What the cache holds for one analysed text: offsets index the original text."""

    analysis: Analysis
    issues: tuple[Issue, ...]
    words: tuple[int, int] | None = None  # (checked, total) when only a window was sent

    @property
    def corrects(self) -> bool:
        """The AI gave its corrected text: its corrections replace the local checker's."""
        return self.analysis.corrected is not None


class _Job:
    """One analyze call in flight. `cancelled` is set on the main loop, read by the job."""

    def __init__(self, gen: int, key: str, explicit: bool = False) -> None:
        self.gen = gen
        self.key = key
        self.explicit = explicit  # the user asked for this check: the loader shows
        self.backend = "AI"  # the loader's "Checking with <backend>…"
        self.spinning = False
        self.cancelled = False
        # The AI's corrections as far as its corrected text has streamed in (main loop).
        self.partial: tuple[Issue, ...] = ()
        self.partial_at = 0.0  # when the job's thread last sent one (its own clock)


@dataclass(frozen=True)
class _Target:
    """The exact text a rewrite is for. A result for any other target is dropped."""

    field_id: str
    gen: int
    sha: str


class _Rewrite:
    """One rewrite of the focused field's text: in flight, or done and on show.

    `partial` is written by the job's thread and read on the main loop; everything else
    belongs to the main loop.
    """

    def __init__(self, target: _Target, tone: str, custom: str | None, original: str) -> None:
        self.target = target
        self.tone = tone
        self.custom = custom
        self.original = original
        self.state = "loading"  # loading | ready | failed
        self.partial = ""
        self.last_render: float | None = None
        self.shown: tuple[DiffOp, ...] | None = None
        self.outcome: RewriteOutcome | None = None
        self.apply_when_done = False
        self.copy_only = False  # show and offer as a copy, never type it
        self.cancelled = False
        self.finished: tuple[RewriteOutcome, str] | None = None  # done while out of sight

    @property
    def key(self) -> str:
        return _tone_key(self.tone, self.custom)


class _Speculation:
    def __init__(self, target: _Target) -> None:
        self.target = target
        self.cancelled = False


@dataclass(frozen=True)
class _Awaited:
    """A "Rewrite as…" answer waiting for its field to be the focused one again."""

    field_id: str
    sha: str
    custom: str
    apply: bool  # the focus came back by itself: the rewrite may be applied
    until: float
    tone: str = CUSTOM  # Tell Glance asks for any tone this way


def _tone_key(tone: str, custom: str | None) -> str:
    return f"{CUSTOM}:{custom}" if tone == CUSTOM else tone


def _label(rw: _Rewrite, saved: tuple[Any, ...] = ()) -> str:
    """The name of a rewrite's tone, as "Suggested" shows it beside itself: a saved tone's
    own name for its instruction."""
    if rw.tone == CUSTOM:
        mine = my_tones.with_instruction(saved, rw.custom)
        return mine.name if mine is not None else "Your rewrite"
    spec = TONES.get(rw.tone)
    return spec.label if spec is not None else rw.tone


def _display(text: str, shielded: Shielded) -> str:
    """Model prose for the user's own screen: entities restored, secrets stay hidden."""
    originals = dict(shielded.mapping)

    def sub(m: re.Match[str]) -> str:
        return originals.get(m.group(), HIDDEN) if m.group(1) == "E" else HIDDEN

    return _PLACEHOLDER.sub(sub, text)


def _entry(shielded: Shielded, analysis: Analysis, offset: int = 0,
           correction: str = "minimal") -> _Entry:
    """Anchor the issues on the shielded text the model saw, then map them back (`offset`:
    where that text starts in the field, when only a window of it was sent)."""
    issues: dict[str, Issue] = {}
    found = analysis_to_issues(shielded.text, analysis)
    fixed = None if analysis.corrected is None else \
        corrected_issues(shielded.text, analysis.corrected, correction)
    if fixed is None:
        analysis = replace(analysis, corrected=None)  # a rewrite: it corrects nothing
    else:
        # Corrections come from the corrected text only; the list holds suggestions.
        found = fixed + [i for i in found if ai_kind(i) not in CORRECTION_KINDS]
    for i in found:
        span = shielded.map_span(i.start, i.end)
        if span is None or any(_PLACEHOLDER.search(r) for r in i.replacements):
            continue  # touches or invents a placeholder: it could not be applied exactly
        start, end = span[0] + offset, span[1] + offset
        issue = replace(i, id=f"llm:{i.rule}:{start}:{end}", start=start, end=end,
                        message=_display(i.message, shielded))
        issues.setdefault(issue.id, issue)
    reason = None if analysis.reason is None else _display(analysis.reason, shielded)
    return _Entry(replace(analysis, reason=reason), tuple(issues.values()))


PARTIAL_ANCHOR = 3  # characters the streamed text must share with the draft to be placed


def _provisional(shielded: Shielded, partial: str, offset: int = 0) -> tuple[Issue, ...]:
    """The corrections in the part of the AI's corrected text received so far.

    The received part is lined up with the draft at its last stretch of PARTIAL_ANCHOR or
    more characters in common; the draft from there on stands in for what is still to come,
    so nothing past the received text counts as changed (and a half-written word waits for
    the next piece)."""
    text = shielded.text
    if not partial.strip():
        return ()
    blocks = [b for b in SequenceMatcher(None, text, partial, autojunk=False)
              .get_matching_blocks() if b.size >= PARTIAL_ANCHOR]
    if not blocks:
        return ()
    last = blocks[-1]
    candidate = partial[:last.b + last.size] + text[last.a + last.size:]
    entry = _entry(shielded, Analysis("", False, None, (), corrected=candidate), offset)
    return entry.issues if entry.corrects else ()


class AiCoordinator:
    """Runs `analyze` when the Controller says one is due and shows the result.

    A result belongs to the exact text and audience it was made for: it is shown whenever
    that text is in the focused field again (cache), and never for any other text.

    `on_ai_status` is where the supervisor's `on_status` callback must land, posted to the
    main loop. The chip and `glance status` show the last status seen, never a fresh
    (blocking) one.

    Rewrites follow the same rule, more strictly: a rewrite belongs to one field, one
    scheduler generation and one text hash. A result that arrives for anything else is
    dropped; nothing is ever typed that the focused field's current text was not the source
    of. Rewrites start only on `select` / `preview` / `apply` (a click on a tone chip, its
    number key, the icon's toolbar), never on hover, except the speculative ones, which need
    `supervisor.speculate()` and run in the supervisor's second lane.

    `overlay` is needed for "Rewrite as…" and for copying; `rich(snapshot)` says whether
    the field is a rich editor, where protected entities cannot be typed back.
    """

    def __init__(
        self,
        controller: Controller,
        supervisor: BackendSupervisor,
        resolver: AudienceResolver,
        cache: LruCache,
        clock: Clock,
        run_bg: Callable[[Callable[[], T], Callable[[T], None]], None],
        language: Callable[[str], bool] = lambda t: False,
        overlay: OverlayPort | None = None,
        rich: Callable[[FieldSnapshot], bool] = lambda s: False,
        writeback: Callable[[FieldSnapshot], str] = lambda s: "auto",
        max_words: Callable[[], int] = lambda: DEFAULT_MAX_WORDS,
        correction: Callable[[], str] = lambda: "minimal",
        checker: Callable[[], str] = lambda: "local",
        language_of: Callable[[str], Language | None] = lambda t: None,
        voice: Callable[[], str] = lambda: "",
        saved_tones: Callable[[], tuple[Any, ...]] = lambda: (),
        save_tone: Callable[[str, str], Any] | None = None,
    ) -> None:
        self._c = controller
        self._supervisor = supervisor
        self._resolver = resolver
        self._cache = cache
        self._clock = clock
        self._run_bg = run_bg
        self._language = language
        self._overlay = overlay
        self._rich = rich
        self._writeback = writeback  # the field's app `writeback` setting
        self._max_words = max_words  # `[ai] max_words`: the most words one call is sent
        self._correction = correction  # `[general] correction`: "minimal" or "fluent"
        self._checker = checker  # `[general] checker`: "ai" or "local"
        self._no_answer: tuple[str, str] | None = None  # (field, text) the AI did not answer
        # The language of a text confidently not English (None: English or unsure)
        self._language_of = language_of
        self._voice = voice  # `[style] voice`: the user's note on how they write
        self._saved = saved_tones  # `[[my_tone]]`: (config.MyTone, ...)
        self._save_tone = save_tone  # (name, instruction): writes a `[[my_tone]]`
        self._ai = "off"  # off (not known yet) | ok | none | limit
        self._probing = False
        self._overrides: dict[str, str] = {}  # context key -> profile name, this session
        self._resolved: Resolved | None = None
        self._shown: tuple[FieldSnapshot, _Entry] | None = None  # for the current text
        # (field id, text, kind): the AI part of the check asked for this text did not work
        self._failed: tuple[str, str, str] | None = None
        self._job: _Job | None = None
        self._rw: _Rewrite | None = None  # the preview
        self._made_for: _Target | None = None
        self._made: dict[str, RewriteOutcome] = {}  # tone key -> outcome, for `_made_for`
        self._offer: tuple[str, str] | None = None  # (field id, rewrite) to copy instead
        self._applied: tuple[str, str, str] | None = None  # (apply id, field id, rewrite)
        self._awaited: _Awaited | None = None
        self._away: _Rewrite | None = None  # in flight; its field went out of sight
        self._away_timer: Handle | None = None
        self._seen: tuple[str, str] | None = None  # (field id, text) of the last snapshot
        self._changed_at = 0.0
        self._spec: _Speculation | None = None
        self._spec_timer: Handle | None = None
        # (target, made) of the text the focus just left: kept for its return
        self._kept_made: tuple[_Target, dict[str, RewriteOutcome]] | None = None
        self._prepared: tuple[str, Any] | None = None  # (field id, ctx) last prepared for

    # ------------------------------------------------------------------ wiring

    def attach(self) -> None:
        """Install the hooks (appending: other extensions keep theirs) and learn the status."""
        c = self._c
        earlier = c.on_analyze_due

        def due(s: FieldSnapshot, gen: int) -> None:
            if earlier is not None:
                earlier(s, gen)
            self._on_analyze_due(s, gen)

        c.on_analyze_due = due
        c.extra_chip_inputs.append(self._chip_inputs)
        c.extra_panel.append(self._panel)
        c.extra_strip.append(self._strip)
        c.extra_issues.append(self._issues)
        c.extra_ignored.append(self._ignored)
        c.extra_corrects.append(self._corrects)
        c.extra_local_hidden.append(self._local_hidden)
        c.extra_local_skip.append(self._local_skipped)
        c.extra_status.append(self._status)
        c.extra_use.append(self._use_selected)
        c.extra_preview.append(self._preview_strip)
        c.icon_tones = self.icon_tones
        c.add_listener(self)
        self.refresh_status()

    # ------------------------------------------------------------------ public

    @property
    def resolver(self) -> AudienceResolver:
        """The audience resolver, shared with the features that rewrite outside a field."""
        return self._resolver

    def resolved(self) -> Resolved | None:
        """The audience of the focused field; None without one (or a private one)."""
        return self._resolved

    def analysis(self) -> Analysis | None:
        """The analysis of exactly the text now in the focused field, if there is one."""
        entry = self._entry_for(self._c.current)
        return None if entry is None else entry.analysis

    def set_profile_override(self, name: str | None) -> None:
        """Use profile `name` for the focused field's context until told otherwise (None).

        Lasts for this session; remembering it is the caller's business.
        """
        if name is not None and self._resolver.profile(name) is None:
            raise ValueError(f"unknown profile: {name}")
        s = self._c.current
        if s is None or s.gated or self._resolved is None:
            return
        if name is None:
            self._overrides.pop(self._resolved.key, None)
        else:
            self._overrides[self._resolved.key] = name
        self._cancel()
        self._made_for = None  # the audience is part of what a rewrite was made for
        self.on_snapshot(s)
        if self._shown is None:
            self._on_analyze_due(s, self._c.generation)
        self._c.refresh()

    def on_ai_status(self, status: str) -> None:
        """The supervisor's status changed. Main loop only."""
        if status != self._ai:
            self._ai = status
            self._c.refresh()

    def refresh_status(self) -> None:
        """Ask the supervisor for its status in the background (it may run health checks)."""
        if self._probing:
            return
        self._probing = True

        def done(status: str) -> None:
            self._probing = False
            self.on_ai_status(status)

        self._run_bg(self._probe, done)

    # ------------------------------------------------------------------ controller listener

    def on_snapshot(self, s: FieldSnapshot) -> None:
        self._resolved = r = self._resolve(s)
        if r.profile.check:
            self._prepare(s, r)
        entry = self._cache.get(self._key(s, r)) if r.profile.check else None
        self._shown = None if entry is None else (s, entry)
        if self._seen != (s.field_id, s.text):
            self._seen = (s.field_id, s.text)
            self._changed_at = self._clock.now()
        if self._offer is not None and self._offer[0] != s.field_id:
            self._offer = None
        if self._awaited is not None or self._away is not None or self._kept_made is not None:
            # The scheduler has not seen this snapshot yet: let it count the change first.
            self._clock.call_later(0, self._field_is_back)

    def on_typing(self) -> None:
        self._cancel()

    def on_focus_lost(self, _reason: str) -> None:
        self._prepared = None  # a spare may have been stopped meanwhile: ask again on return
        self._leave(keep_rewrite=True)

    def on_capture_lost(self) -> None:
        self._awaited = None
        self._leave()

    def on_reset(self) -> None:
        self._awaited = None
        self._leave()

    def on_pause_changed(self, paused: bool) -> None:
        if paused:
            self._awaited = None
            self._leave()

    def on_apply_result(self, r: ApplyResult) -> None:
        applied = self._applied
        if applied is None or r.apply_id != applied[0]:
            return
        self._applied = None
        if r.status == "reverted":
            # The app changed what was typed and it was undone: the rewrite is still wanted.
            # (Shown for this field only; forgotten as soon as another one is focused.)
            self._offer = (applied[1], applied[2])
            s = self._c.current
            if s is not None and s.field_id == applied[1]:
                self._c.open_panel()
                self._c.refresh()

    # ------------------------------------------------------------------ controller providers

    def _chip_inputs(self, s: FieldSnapshot) -> dict[str, Any]:
        out: dict[str, Any] = {"ai": self._ai}
        job = self._job
        if job is not None and job.gen == self._c.generation:
            out["ai_pending"] = True
            if job.spinning:
                out["analyzing"] = True
            if job.explicit:
                out["ai_checking"] = True
        rw = self._current_rewrite()
        if rw is not None and rw.state == "loading":
            out["analyzing"] = True  # a hotkey rewrite has no panel to show it is working
        entry = self._entry_for(s)
        if entry is not None:
            out["tone_label"] = entry.analysis.tone.capitalize()
            out["mismatch"] = entry.analysis.mismatch
        return out

    def _panel(self, s: FieldSnapshot, panel: PanelView) -> PanelView:
        if self._pending_check() is not None:
            panel = replace(panel, loading=True)
        entry = self._entry_for(s)
        if entry is not None:
            panel = replace(panel, tone=entry.analysis.tone.capitalize(),
                            tone_reason=entry.analysis.reason)
        r = self._resolved
        if r is not None:
            panel = replace(
                panel, tone_chips=self._with_previews(self.tone_chips()),
                profile_label=r.profile.label,
                profiles=tuple((p.name, p.label) for p in self._resolver.profiles()))
        rw = self._current_rewrite()
        if rw is not None:
            panel = replace(panel, preview=rw.shown, preview_state=rw.state,
                            can_apply=self._can_apply(rw),
                            preview_label=_label(rw, self._saved_tones()))
            banner = self._banner(rw)
            if banner is not None:
                panel = replace(panel, banner=banner)
        offer = self._copy_text(s)
        if offer is not None:
            panel = replace(panel, copy_offer=offer)
        return panel

    def _strip(self, s: FieldSnapshot, view: StripView) -> StripView:
        """Nothing to fix but the tone is off for the audience: one line says so. A text
        longer than `[ai] max_words` says the AI only read part of it."""
        entry, r = self._entry_for(s), self._resolved
        if view.segments and view.label is None and self._mode() == "fluent":
            view = replace(view, label="Fluent")  # the corrected text may reword a little
        if entry is not None and entry.words is not None and not view.empty:
            view = replace(view, meta=limit_notice(*entry.words))
        job = self._pending_check()
        if job is not None:  # the quick fixes now, the AI's corrected text when it is back
            return replace(view, loading=checking_line(job.backend))
        failed = self._failure(s)
        foreign = self._foreign(s)
        if foreign is not None and not view.segments and entry is None:
            return self._language_line(view, foreign)
        if failed is not None:
            view = replace(view, meta=failed if view.meta is None else f"{failed} · {view.meta}")
        if view.segments or entry is None or r is None or not entry.analysis.mismatch:
            return view
        tone = entry.analysis.tone.lower()
        return replace(view, note=f"Reads {tone} for {r.profile.label.lower()} — "
                                  "⋯ for tone options")

    def _language_line(self, view: StripView, lang: Language) -> StripView:
        """A text in another language with no AI answer: the local checker's English
        findings were dropped, so the strip says why it has nothing (once it is open)."""
        f, s = self._failed, self._c.current
        if f is not None and s is not None and (f[0], f[1]) == (s.field_id, s.text):
            why = FAILED_NOTES.get(f[2], FAILED_NOTES["failed"]).removesuffix(QUICK)
            return replace(view, note=f"{lang.name}: {why}")
        if self._ai == "ok" or not self._c.strip_open:
            return view  # the AI checks it (as you type, or on the shortcut)
        line = LANGUAGE_LIMIT if self._ai == "limit" else LANGUAGE_NO_AI
        return replace(view, note=line.format(name=lang.name))

    def _with_previews(self, chips: tuple[ToneChip, ...]) -> tuple[ToneChip, ...]:
        """Each chip with the rewrite in its tone as far as it is known: the one streaming or
        on show, or one made earlier for this exact text. Nothing is asked for here."""
        rw = self._current_rewrite()
        made = self._made if self._made_for is not None and self._made_for == self._target() \
            else {}
        out = []
        saved = self._saved_tones()
        mine = None if rw is None or rw.tone != CUSTOM else \
            my_tones.with_instruction(saved, rw.custom)
        for chip in chips:
            tone = my_tones.find(saved, chip.key)
            if tone is not None:  # a saved tone: the custom rewrite of its instruction
                key = _tone_key(CUSTOM, tone.instruction)
                if rw is not None and rw.key == key:
                    text = None if rw.shown is None else \
                        "".join(op.text for op in rw.shown if op.kind != "del")
                    chip = replace(chip, preview=text, state=rw.state, selected=True)
                elif key in made and made[key].text is not None:
                    chip = replace(chip, preview=made[key].text, state="ready")
            elif rw is not None and rw.key == chip.key:
                text = None if rw.shown is None else \
                    "".join(op.text for op in rw.shown if op.kind != "del")
                chip = replace(chip, preview=text, state=rw.state, selected=True)
            elif rw is not None and chip.key == CUSTOM and rw.tone == CUSTOM and mine is None:
                chip = replace(chip, selected=True)
            elif chip.key in made and made[chip.key].text is not None:
                chip = replace(chip, preview=made[chip.key].text, state="ready")
            out.append(chip)
        return tuple(out)

    def _issues(self, s: FieldSnapshot) -> list[Issue]:
        entry = self._entry_for(s)
        if entry is None:
            job = self._pending_check()
            return [] if job is None else list(job.partial)  # streaming in
        return list(entry.issues)

    def _corrects(self, s: FieldSnapshot) -> bool:
        entry = self._entry_for(s)
        return entry is not None and entry.corrects and entry.words is None

    def _local_skipped(self, s: FieldSnapshot) -> bool:
        """`[general] checker = "ai"` with an AI that answers: the local checker is not run
        for `s` at all (its findings would only be hidden), so it is never even started.
        It runs once the AI gave no answer for this text (`_no_answer`), or with no AI."""
        if self._checker() != "ai" or self._ai != "ok" or self._failure(s) is not None:
            return False
        return self._no_answer != (s.field_id, s.text)

    def _local_hidden(self, s: FieldSnapshot) -> bool:
        """`[general] checker = "ai"`: while the AI's check of this text is on its way (or
        it answered), the local checker's findings stay out of the strip: the AI's are the
        check. Back as soon as there is no AI answer for it (none connected, it failed)."""
        if self._checker() != "ai" or self._failure(s) is not None:
            return False
        job = self._job
        if job is not None and job.gen == self._c.generation and not job.cancelled:
            return True
        entry = self._entry_for(s)
        return entry is not None and entry.corrects

    def _ignored(self, _s: FieldSnapshot) -> frozenset[str]:
        r = self._resolved
        return frozenset() if r is None else frozenset(r.profile.ignore_rules)

    def _status(self) -> dict[str, Any]:
        r = self._resolved
        out = {"ai": self._ai, "backend": self._supervisor.active() or "",
               "profile": "" if r is None else r.profile.name}
        today = getattr(self._supervisor, "usage_today", None)
        if today is not None:
            out["usage_today"] = today()
        return out

    # ------------------------------------------------------------------ analyze

    def _prepare(self, s: FieldSnapshot, r: Resolved) -> None:
        """A field got the focus (or its audience changed): let the backend get ready for the
        check (a process started, a connection opened, health known). Only the context goes
        (profile, tone, strictness, app): the text is read here only to know whether it
        mixes languages, and is sent nowhere."""
        prepare = getattr(self._supervisor, "prepare", None)
        if prepare is None:
            return
        w0, w1 = self._window(s)
        ctx = self._resolver.ctx(s, r, mixed_language=bool(self._language(s.text[w0:w1])),
                                 language=self._language_name(s))
        if self._prepared == (s.field_id, ctx):
            return
        self._prepared = (s.field_id, ctx)
        self._run_bg(lambda: prepare(ctx), lambda _r: None)

    def _on_analyze_due(self, s: FieldSnapshot, gen: int) -> None:
        r = self._resolve(s)
        if not r.profile.check:
            return
        key = self._key(s, r)
        entry = self._cache.get(key)
        explicit = self._c.requested_gen == gen  # the check shortcut, a click on the icon
        if entry is not None:
            self._shown = (s, entry)
            self._arm_speculation()
            self._c.refresh()
            return
        self._cancel_analysis()
        self._arm_speculation()
        self._job = job = _Job(gen, key, explicit)
        self._failed = None
        w0, w1 = self._window(s)
        text = s.text[w0:w1]  # the whole text, or the `max_words` around the caret
        words = None if (w0, w1) == (0, len(s.text)) else \
            (count_words(text), count_words(s.text))
        mode = self._mode()
        foreign = self._foreign(s)
        language = "" if foreign is None else foreign.name
        if foreign is not None:  # the code and why, never the text
            log_event("check_language", lang=foreign.code, reason=foreign.reason)
        if explicit:
            job.backend = self._backend_title()
            job.spinning = True  # the loader shows at once, not after the status check

        def allowed() -> bool:
            # The user asked: battery saving does not apply, only a working AI does.
            return (self._supervisor.status() == "ok") if explicit \
                else self._supervisor.auto_allowed()

        def work() -> tuple[_Entry | None, str, str | None]:
            found, failure = None, None
            try:
                if allowed() and not job.cancelled:
                    self._clock.post(lambda: self._spin(job))
                    shielded = shield(text)  # the backend never sees anything else
                    ctx = replace(self._resolver.ctx(
                        s, r, mixed_language=bool(self._language(text)), language=language),
                        correction=mode)
                    progress = (lambda p: self._on_partial(job, shielded, p, w0)) \
                        if explicit else None
                    found = _entry(shielded, self._supervisor.analyze(
                        shielded.text, ctx, explicit=explicit, on_partial=progress), w0, mode)
                    if words is not None:
                        found = replace(found, words=words)
                elif explicit and not job.cancelled:
                    st = self._probe()  # no AI set up at all: nothing to apologise for
                    failure = None if st == "none" else "limit" if st == "limit" \
                        else "unavailable"
            except AiUnavailable as e:
                failure = e.reason if e.reason in ("limit", "battery") else (
                    self._last_error() or "failed")
            except BackendError as e:
                failure = e.kind
            except Exception as e:  # noqa: BLE001 - the spinner must always be cleared
                log_event("analyze_error", kind=type(e).__name__)
                failure = "failed"
            return found, self._probe(), failure

        self._run_bg(work, lambda result: self._done(job, s, *result))

    def _on_partial(self, job: _Job, shielded: Shielded, partial: str, offset: int) -> None:
        """(The job's thread.) The corrected text so far: its corrections go to the strip,
        RENDER_MS apart at most. The keycap stays off until the whole answer is in."""
        now = time.monotonic()
        if job.cancelled or now - job.partial_at < RENDER_MS / 1000:
            return
        job.partial_at = now
        issues = _provisional(shielded, partial, offset)
        if issues:
            self._clock.post(lambda: self._show_partial(job, issues))

    def _show_partial(self, job: _Job, issues: tuple[Issue, ...]) -> None:
        if self._job is job and job.gen == self._c.generation and not job.cancelled:
            job.partial = issues
            self._c.refresh()

    def _backend_title(self) -> str:
        try:
            name = self._supervisor.active() or ""
        except Exception:  # noqa: BLE001 - only a label
            name = ""
        return BACKEND_TITLES.get(name, "AI")

    def _last_error(self) -> str | None:
        last = getattr(self._supervisor, "last_error", None)
        return last() if callable(last) else None

    def _spin(self, job: _Job) -> None:
        if self._job is job:
            job.spinning = True
            self._c.refresh()

    def _done(self, job: _Job, s: FieldSnapshot, entry: _Entry | None, status: str,
              failure: str | None = None) -> None:
        self._ai = status
        if self._job is job:
            self._job = None
            # The generation moves on every text change, focus loss, private field and pause.
            # Same generation: the focused field still holds the text that was analysed.
            if entry is not None and job.gen == self._c.generation:
                self._cache.put(job.key, entry)
                self._shown = (s, entry)
            elif entry is None and job.explicit and job.gen == self._c.generation \
                    and failure is not None and failure != "cancelled":
                # Not silent: the strip says the quick fixes are all there is this time.
                self._failed = (s.field_id, s.text, failure)
                log_event("check_ai_failed", kind=failure)
            if job.gen == self._c.generation and failure != "cancelled" and (
                    entry is None or not entry.corrects):
                # No corrected text from the AI for this text: the local checker's findings
                # count again (alone, or next to the AI's), and it was skipped
                # (`_local_skipped`): run it now.
                self._no_answer = (s.field_id, s.text)
                self._c.recheck()
                return
        self._c.refresh()

    def _pending_check(self) -> _Job | None:
        """The analysis the user asked for, for the text in the field, still running."""
        job = self._job
        if job is not None and job.explicit and job.gen == self._c.generation:
            return job
        return None

    def _failure(self, s: FieldSnapshot) -> str | None:
        f = self._failed
        if f is None or (f[0], f[1]) != (s.field_id, s.text):
            return None
        return FAILED_NOTES.get(f[2], FAILED_NOTES["failed"])

    # ------------------------------------------------------------------ internals

    def _probe(self) -> str:
        try:
            return self._supervisor.status()
        except Exception as e:  # noqa: BLE001 - a broken health check must not stop anything
            log_event("ai_status_error", kind=type(e).__name__)
            return self._ai

    def _resolve(self, s: FieldSnapshot) -> Resolved:
        r = self._resolver.resolve(s)
        profile = self._resolver.profile(self._overrides.get(r.key, ""))
        return r if profile is None else Resolved(profile, r.key, "override")

    def _window(self, s: FieldSnapshot) -> tuple[int, int]:
        """What of the field's text one AI call is sent: all of it, or `[ai] max_words`
        words around the caret, aligned to sentences."""
        return word_window(s.text, s.caret, self._max_words())

    def _key(self, s: FieldSnapshot, r: Resolved) -> str:
        p = r.profile
        w0, w1 = self._window(s)
        text = s.text if (w0, w1) == (0, len(s.text)) else f"{w0}:{w1}\0{s.text}"
        return cache_key(text, p.name, p.target_tone, p.strictness, s.wm_class, self._mode(),
                         self._language_name(s))

    def _foreign(self, s: FieldSnapshot | None) -> Language | None:
        """The language of the field's whole text when it is confidently not English (the
        same judgement that kept the local checker's findings off it)."""
        if s is None:
            return None
        try:
            return self._language_of(s.text)
        except Exception as e:  # noqa: BLE001 - a guess must never stop a check
            log_event("language_detect_error", kind=type(e).__name__)
            return None

    def _language_name(self, s: FieldSnapshot) -> str:
        found = self._foreign(s)
        return "" if found is None else found.name

    def _mode(self) -> str:
        try:
            mode = self._correction()
        except Exception:  # noqa: BLE001 - a config read must not stop a check
            mode = "minimal"
        return mode if mode in ("minimal", "fluent") else "minimal"

    def _entry_for(self, s: FieldSnapshot | None) -> _Entry | None:
        shown = self._shown
        if s is None or shown is None:
            return None
        of, entry = shown
        same = of is s or (of.field_id == s.field_id and of.text == s.text)
        return entry if same else None

    def _cancel_analysis(self) -> None:
        """Stop the analysis in flight: another one for the same text replaces it."""
        job, self._job = self._job, None
        if job is not None:
            job.cancelled = True
            self._supervisor.cancel_all()

    def _cancel(self, spare: _Rewrite | None = None) -> None:
        """Stop what is in flight and drop the preview: the text is no longer what the user
        has. Nothing is stopped while `spare` (a rewrite waiting for its field) is running:
        stopping is all or nothing, and the lanes keep the rest from piling up."""
        busy = False
        job, self._job = self._job, None
        if job is not None:
            job.cancelled = busy = True
        rw, self._rw = self._rw, None
        if rw is not None and rw.state == "loading":
            rw.cancelled = busy = True
        spec, self._spec = self._spec, None
        if spec is not None:
            spec.cancelled = busy = True
        if self._spec_timer is not None:
            self._spec_timer.cancel()
            self._spec_timer = None
        if busy and spare is None:
            self._supervisor.cancel_all()

    def _leave(self, keep_rewrite: bool = False) -> None:
        """No field, a private one, or paused: forget everything derived from the text.

        `keep_rewrite`: the focus only left the field (a hotkey's key grab blurs it). The
        selected rewrite, in flight or made, waits AWAIT_FIELD_MS for the same field with the
        same text to come right back, and so do the rewrites made for that text.
        """
        rw = self._rw
        if keep_rewrite and rw is not None and rw.state != "failed" and not rw.cancelled:
            self._rw = None
            self._drop_away()
            self._away = rw
            self._away_timer = self._clock.call_later(AWAIT_FIELD_MS, self._drop_away)
        elif not keep_rewrite:
            self._drop_away()
        self._cancel(spare=self._away)
        made = (self._made_for, self._made) if keep_rewrite and self._made_for else None
        self._resolved = None
        self._shown = None
        self._seen = None
        self._made_for = None
        self._made = {}
        self._kept_made = made
        if not keep_rewrite:
            # After a mere blur the result of an apply just sent is still to come, and a
            # rewrite offered as a copy is still wanted when the same field is back.
            self._offer = None
            self._applied = None

    # ------------------------------------------------------------------ tone chips

    def tone_chips(self) -> tuple[ToneChip, ...]:
        """The chips of the focused field's profile (hotkeys 1-4), the user's saved tones,
        "Save as a tone" while a "Rewrite as…" rewrite not saved yet is on show, then
        "Rewrite as…"."""
        r = self._resolved
        if r is None:
            return ()
        chips = [ToneChip(key, TONES[key].label, n if n <= HOTKEY_CHIPS else None)
                 for n, key in enumerate(r.profile.chips, start=1) if key in TONES]
        saved = self._saved_tones()
        chips += [ToneChip(my_tones.key(t), t.name, None) for t in saved]
        offer = self._save_offer()
        if offer is not None:
            chips.append(ToneChip(my_tones.SAVE_KEY, my_tones.SAVE_LABEL, None,
                                  preview=f"As “{my_tones.default_name(offer)}”",
                                  state="ready"))
        return (*chips, ToneChip(CUSTOM, TONES[CUSTOM].label, None))

    def _saved_tones(self) -> tuple[Any, ...]:
        try:
            return tuple(self._saved() or ())
        except Exception:  # noqa: BLE001 - saved tones are a nicety
            return ()

    def _voiced(self, ctx: Any) -> Any:
        """`ctx` with the user's voice note (`[style] voice`), for a rewrite."""
        try:
            voice = (self._voice() or "").strip()
        except Exception:  # noqa: BLE001 - no note then
            voice = ""
        return replace(ctx, voice=voice) if voice else ctx

    def _save_offer(self) -> str | None:
        """The instruction "Save as a tone" would save: that of the "Rewrite as…" rewrite on
        show, once it is made, when it is not a saved tone already."""
        rw = self._current_rewrite()
        if (self._save_tone is None or rw is None or rw.tone != CUSTOM or not rw.custom
                or rw.state != "ready"
                or my_tones.with_instruction(self._saved_tones(), rw.custom) is not None):
            return None
        return rw.custom

    def save_custom(self) -> None:
        """"Save as a tone": ask for a short name (Enter alone keeps the default, the
        instruction's first words), then keep the instruction as a `[[my_tone]]`."""
        instruction = self._save_offer()
        if instruction is None or self._overlay is None or self._save_tone is None:
            return
        default = my_tones.default_name(instruction)
        save = self._save_tone

        def answered(text: str, _focus_returned: bool) -> None:
            try:
                save(my_tones.clean_name(text) or default, instruction)
            except Exception as e:  # noqa: BLE001 - the panel stays as it is
                log_event("tone_save_failed", kind=type(e).__name__)
            self._c.refresh()

        self._overlay.ask_text(f"Name this tone (Enter: “{default}”)", answered)

    def preview(self, tone: str, custom: str | None = None) -> None:
        """Show the rewrite of the focused field's text in `tone` (selected: a click).

        A rewrite already made for this exact text is shown at once; otherwise one is
        started and streams into the panel. Only one rewrite is ever in flight: asking for
        another cancels the one before. `custom` is the instruction of the "custom" tone.
        """
        s = self._c.current
        target = self._target()
        if s is None or target is None or self._resolved is None:
            return
        if tone == CUSTOM:
            custom = (custom or "").strip()
            if not custom:
                return
        elif tone not in TONES:
            return
        else:
            custom = None
        key = _tone_key(tone, custom)
        rw = self._current_rewrite()
        if rw is not None and rw.key == key and rw.state != "failed":
            return  # already on show or on its way
        self._drop_rewrite()
        self._offer = None
        self._rw = rw = _Rewrite(target, tone, custom, s.text)
        made = self._made.get(key) if self._made_for == target else None
        if made is not None:
            self._show(rw, made)
        else:
            self._start(rw, s)
        self._c.refresh()

    def apply(self, tone: str | None = None, custom: str | None = None) -> None:
        """Type the rewrite over the whole field, through the verified write-back path.

        Without `tone`: the selected rewrite (Apply). With one: the rewrite
        in that tone, made first when there is none yet and applied once complete. A rewrite
        that cannot be restored exactly is never typed: the panel offers it as a copy.
        """
        if tone is not None:
            self.preview(tone, custom)
        rw = self._current_rewrite()
        if rw is None:
            return
        if rw.state == "loading":
            rw.apply_when_done = True
        else:
            self._apply(rw)

    def select(self, tone: str) -> None:
        """A click on a tone chip: select it and show its rewrite in "Suggested" (made now
        if it was not made for this text before); Apply then types it. A click on the chip
        already selected goes back to the corrected text. "Rewrite as…" asks how first."""
        if tone == CUSTOM:
            self.ask_custom()
            return
        if tone == my_tones.SAVE_KEY:
            self.save_custom()
            return
        rw = self._current_rewrite()
        mine = my_tones.find(self._saved_tones(), tone)
        if mine is not None:  # a saved tone: "Rewrite as…" with its instruction
            if rw is not None and rw.key == _tone_key(CUSTOM, mine.instruction):
                self.deselect()
            else:
                self.preview(CUSTOM, mine.instruction)
            return
        if rw is not None and rw.key == tone:
            self.deselect()
        else:
            self.preview(tone)

    def icon_tones(self) -> tuple[str, ...]:
        """The tones the status icon's toolbar offers: the focused field's profile's, then
        the saved ones (`my:<name>`; the toolbar shows the first, ⋯ has them all)."""
        r = self._resolved
        if r is None:
            return ()
        return (*(k for k in r.profile.chips if k in TONES),
                *(my_tones.key(t) for t in self._saved_tones()))

    def strip_tone(self, tone: str) -> None:
        """A tone on the status icon's toolbar: its rewrite (one call, or the one made
        earlier for this exact text) in the strip, the changes highlighted. Use (Alt+Enter)
        applies it, Esc closes it; nothing is applied before that."""
        s = self._c.current
        mine = my_tones.find(self._saved_tones(), tone)
        if s is None or s.gated or (mine is None and (tone not in TONES or tone == CUSTOM)):
            return
        if mine is not None:
            self.preview(CUSTOM, mine.instruction)
        else:
            self.preview(tone)
        if self._current_rewrite() is not None:
            self._c.open_preview()

    def _preview_strip(self, s: FieldSnapshot) -> StripView | None:
        """The strip of an open preview: the rewrite as far as it is known, its changes in
        the accent ink, its tone as the label; None once there is no rewrite for this text."""
        rw = self._current_rewrite()
        if rw is None or s.gated:
            return None
        label = _label(rw, self._saved_tones())
        shown = rw.shown or ()
        segments = tuple(Segment(op.text, op.kind == "ins") for op in shown if op.kind != "del")
        changes = sum(1 for n, op in enumerate(shown) if op.kind != "eq" and (
            n == 0 or shown[n - 1].kind == "eq"))
        loading = "Rewriting…" if rw.state == "loading" else None
        note = None
        if rw.state != "loading":
            note = self._banner(rw)
            if not self._can_apply(rw):
                changes = 0  # nothing to use: the line says why (⋯ has the copy)
        if not segments and note is None and loading is None:
            note = NO_CHANGE
        return StripView(segments=segments, n_fixes=changes, note=note, loading=loading,
                         label=label, menu=True)

    def deselect(self) -> None:
        """No tone selected: "Suggested" shows the corrected text again."""
        if self._rw is None:
            return
        self._drop_rewrite()
        self._c.refresh()

    def select_chip(self, n: int) -> None:
        """Super+Alt+N: what a click on the profile's Nth tone chip does, with the panel
        opened first to show it. Nothing is applied until Apply (Alt+Enter)."""
        chip = next((c for c in self.tone_chips() if c.hotkey == n), None)
        if chip is None:
            return
        if not getattr(self._c, "panel_open", True):
            self._c.open_panel()
            self.preview(chip.key)  # opening the panel never takes a selection away
        else:
            self.select(chip.key)

    def selected(self) -> str | None:
        """The tone whose rewrite is selected for the focused field's text, if any."""
        rw = self._current_rewrite()
        return None if rw is None else rw.tone

    def _use_selected(self) -> bool:
        """Apply (Alt+Enter) in the open panel types the selected tone's rewrite, not the
        corrected text; False when there is none, so the corrected text is used."""
        if not (getattr(self._c, "panel_open", False) or getattr(self._c, "preview_open", False)) \
                or self._current_rewrite() is None:
            return False
        self.apply()
        return True

    def ask_custom(self) -> None:
        """Ask how to rewrite. The entry takes the keyboard focus away from the field, so the
        answer waits until that exact text is the focused field again."""
        s = self._c.current
        if s is None or s.gated or self._overlay is None or self._resolved is None:
            return
        field_id, sha = s.field_id, text_sha256(s.text)

        def answered(text: str, focus_returned: bool) -> None:
            text = text.strip()
            if not text:
                return
            wait = AWAIT_FIELD_MS if focus_returned else AWAIT_COPY_MS
            self._awaited = _Awaited(field_id, sha, text, focus_returned,
                                     self._clock.now() + wait / 1000)
            self._resume_custom()

        self._overlay.ask_text(ASK_PROMPT, answered)

    def rewrite_when_back(self, field_id: str, sha: str, tone: str, custom: str | None,
                          focus_returned: bool) -> bool:
        """Tell Glance: the rewrite of that field's text (`sha`) in `tone` ("custom" with
        `custom`, the typed instruction), in the panel and selected, as "Rewrite as…" does,
        once that field with that very text is the focused one again. False for a tone that
        does not exist or an empty instruction."""
        if tone == CUSTOM:
            custom = (custom or "").strip()
            if not custom:
                return False
        elif tone not in TONES:
            return False
        wait = AWAIT_FIELD_MS if focus_returned else AWAIT_COPY_MS
        self._awaited = _Awaited(field_id, sha, custom or "", focus_returned,
                                 self._clock.now() + wait / 1000, tone)
        self._resume_custom()
        return True

    def copy_rewrite(self) -> bool:
        """Put the rewrite that is offered as a copy on the clipboard; False without one."""
        s = self._c.current
        text = None if s is None else self._copy_text(s)
        if text is None or self._overlay is None:
            return False
        self._overlay.copy_to_clipboard(text)
        self._offer = None
        self._c.refresh()
        return True

    # ------------------------------------------------------------------ rewrite internals

    def _target(self) -> _Target | None:
        s = self._c.current
        if s is None or s.gated:
            return None
        return _Target(s.field_id, self._c.generation, text_sha256(s.text))

    def _current_rewrite(self) -> _Rewrite | None:
        """The preview, if it is for the text now in the focused field."""
        rw = self._rw
        if rw is None:
            return None
        s = self._c.current
        # Cheap checks first: this runs on every redraw.
        if (s is None or s.gated or rw.target.field_id != s.field_id
                or rw.target.gen != self._c.generation or rw.original != s.text):
            return None
        return rw

    def _can_apply(self, rw: _Rewrite) -> bool:
        o = rw.outcome
        return (rw.state == "ready" and o is not None and o.applicable
                and o.text is not None and not rw.copy_only)

    def _banner(self, rw: _Rewrite) -> str | None:
        o = rw.outcome
        if o is None:
            return None
        if o.reason is not None:
            return BANNERS.get(o.reason, BANNERS["failed"])
        if rw.copy_only:
            return COPY_ONLY
        if rw.tone == "sharpen_prompt" and o.text is not None:
            n = len(blanks(o.text))
            if n:
                return f"{n} blank(s) to fill in after applying"
        return o.notice()

    def _copy_text(self, s: FieldSnapshot) -> str | None:
        rw = self._current_rewrite()
        if (rw is not None and rw.state == "ready" and rw.outcome is not None
                and rw.outcome.text is not None and not self._can_apply(rw)):
            return rw.outcome.text
        if self._offer is not None and self._offer[0] == s.field_id:
            return self._offer[1]
        return None

    def _drop_rewrite(self) -> None:
        rw, self._rw = self._rw, None
        if rw is not None and rw.state == "loading":
            rw.cancelled = True
            self._supervisor.cancel_all()

    def _show(self, rw: _Rewrite, outcome: RewriteOutcome) -> None:
        rw.outcome = outcome
        rw.state = "ready" if outcome.reason in _KEEP else "failed"
        rw.shown = None if outcome.text is None else word_diff(rw.original, outcome.text)

    def _start(self, rw: _Rewrite, s: FieldSnapshot) -> None:
        r = self._resolved
        assert r is not None
        text, rich = s.text, bool(self._rich(s))
        w0, w1 = self._window(s)  # a text over `[ai] max_words`: the part around the caret

        def work() -> tuple[RewriteOutcome, str]:
            try:
                # Only to show the stream: the path shields itself.
                shielded = shield(text[w0:w1])

                def on_delta(delta: str) -> None:
                    rw.partial += delta
                    now = self._clock.now()
                    if rw.last_render is None or (now - rw.last_render) * 1000 >= RENDER_MS:
                        rw.last_render = now
                        self._clock.post(lambda: self._render_partial(rw, shielded, w0, w1))

                ctx = self._voiced(self._resolver.ctx(
                    s, r, mixed_language=bool(self._language(text))))
                outcome = rewrite_text(self._supervisor, text, rw.tone, ctx, rw.custom,
                                       on_delta, rich=rich, window=(w0, w1))
            except Exception as e:  # noqa: BLE001 - the preview must always leave "loading"
                log_event("rewrite_error", kind=type(e).__name__)
                outcome = RewriteOutcome(None, False, "failed")
            return outcome, self._probe()

        self._run_bg(work, lambda result: self._rewrite_done(rw, *result))

    def _render_partial(self, rw: _Rewrite, shielded: Shielded, w0: int, w1: int) -> None:
        if self._current_rewrite() is rw and rw.state == "loading":
            o = rw.original
            rw.shown = word_diff(o, o[:w0] + partial_text(shielded, rw.partial) + o[w1:])
            self._c.refresh()

    def _rewrite_done(self, rw: _Rewrite, outcome: RewriteOutcome, status: str) -> None:
        if self._away is rw and not rw.cancelled:
            rw.finished = (outcome, status)  # shown, or dropped, when a field is back
            self._ai = status
            self._c.refresh()
            return
        self._ai = status
        if rw.cancelled or self._rw is not rw:
            self._c.refresh()
            return
        if self._current_rewrite() is not rw or outcome.reason == "cancelled":
            # The text changed, the focus moved, or the call was stopped under us: a result
            # for a text the field no longer holds is never shown, kept or applied.
            self._rw = None
            self._c.refresh()
            return
        self._remember(rw.target, rw.key, outcome)
        self._show(rw, outcome)
        if rw.apply_when_done:
            self._apply(rw)
        self._c.refresh()

    def _remember(self, target: _Target, key: str, outcome: RewriteOutcome) -> None:
        if outcome.reason not in _KEEP:
            return
        if self._made_for != target:
            self._made_for, self._made = target, {}
        self._made[key] = outcome

    def _apply(self, rw: _Rewrite) -> None:
        o = rw.outcome
        if self._current_rewrite() is not rw or o is None:
            return
        if not self._can_apply(rw) or o.text is None:
            self._c.open_panel()  # where the reason and the copy are
            return
        # Pasted, not typed: a whole text typed in is many undo steps in some editors (one
        # per word in a GtkSourceView); pasted, one Ctrl+Z gives the user their text back.
        # Only where the app leaves the choice to Glance: a per-app `type`/`paste` wins.
        s = self._c.current
        method = "paste" if s is None or self._writeback(s) == "auto" else "auto"
        edit = o.edit(rw.original)  # the whole field, or the window that was rewritten
        assert edit is not None
        apply_id = self._c.request_apply(edit, method, expected_sha256=rw.target.sha)
        if apply_id:
            self._applied = (apply_id, rw.target.field_id, o.text)

    def _drop_away(self) -> None:
        """Give up on the rewrite whose field went out of sight."""
        rw, self._away = self._away, None
        if self._away_timer is not None:
            self._away_timer.cancel()
            self._away_timer = None
        if rw is not None:
            rw.cancelled = True
            newer = self._rw is not None and self._rw.state == "loading"
            if rw.state == "loading" and rw.finished is None and not newer:  # all or nothing
                self._supervisor.cancel_all()

    def _field_is_back(self) -> None:
        """A field is focused again (and the scheduler has counted it)."""
        rw, target = self._away, self._target()
        s = self._c.current
        kept, self._kept_made = self._kept_made, None
        if kept is not None and target is not None and self._made_for is None \
                and (kept[0].field_id, kept[0].sha) == (target.field_id, target.sha):
            self._made_for, self._made = target, kept[1]  # same text: made for it still
        if rw is not None and s is not None and target is not None:
            if (target.field_id, target.sha) != (rw.target.field_id, rw.target.sha) \
                    or s.text != rw.original or self._rw is not None:
                self._drop_away()  # another field, or other words: not what was asked about
            else:
                self._away = None
                if self._away_timer is not None:
                    self._away_timer.cancel()
                    self._away_timer = None
                rw.target = target  # the same text under the scheduler's new generation
                self._rw = rw
                if rw.finished is not None:
                    self._rewrite_done(rw, *rw.finished)
                else:
                    self._c.refresh()
        self._resume_custom()

    def _resume_custom(self) -> None:
        a = self._awaited
        s = self._c.current
        if a is None or s is None or s.gated:
            return  # the field is not back yet
        self._awaited = None
        if (s.field_id != a.field_id or text_sha256(s.text) != a.sha
                or self._clock.now() > a.until or self._resolved is None):
            return  # not the text that was asked about any more
        self._c.open_panel()
        # Into "Suggested", selected, like a tone chip's: Apply (Alt+Enter) types it. Where
        # the focus did not come back by itself, it can only be copied.
        self.preview(a.tone, a.custom if a.tone == CUSTOM else None)
        rw = self._current_rewrite()
        if rw is not None and not a.apply:
            rw.copy_only = True
            self._c.refresh()

    # ------------------------------------------------------------------ speculation

    def _arm_speculation(self) -> None:
        if self._spec_timer is not None:
            self._spec_timer.cancel()
            self._spec_timer = None
        target = self._target()
        if (target is None or getattr(self._c, "checks_on_request", False)
                or not self._supervisor.speculate()):
            return  # ("shortcut" mode: no AI call the user did not ask for)
        idle_ms = (self._clock.now() - self._changed_at) * 1000
        self._spec_timer = self._clock.call_later(
            max(0, round(SPECULATE_IDLE_MS - idle_ms)), lambda: self._speculate(target))

    def _speculate(self, target: _Target) -> None:
        """Pre-generate the first chips, one after the other, in the speculative lane."""
        self._spec_timer = None
        s, r = self._c.current, self._resolved
        if s is None or r is None or self._target() != target or self._spec is not None:
            return
        made = self._made if self._made_for == target else {}
        tones = [t for t in r.profile.chips[:SPECULATE_CHIPS] if t in TONES and t not in made]
        if not tones:
            return
        self._spec = job = _Speculation(target)
        text, rich = s.text, bool(self._rich(s))
        window = self._window(s)

        def work() -> list[tuple[str, RewriteOutcome]]:
            out: list[tuple[str, RewriteOutcome]] = []
            try:
                if not (self._supervisor.speculate() and self._supervisor.auto_allowed()):
                    return out
                ctx = self._voiced(self._resolver.ctx(
                    s, r, mixed_language=bool(self._language(text))))
                for tone in tones:
                    if job.cancelled:
                        break
                    outcome = rewrite_text(self._supervisor, text, tone, ctx, rich=rich,
                                           speculative=True, window=window)
                    if outcome.reason not in _KEEP:
                        break  # stopped, out of budget or failing: not worth the next one
                    out.append((tone, outcome))
            except Exception as e:  # noqa: BLE001
                log_event("speculate_error", kind=type(e).__name__)
            return out

        self._run_bg(work, lambda results: self._speculated(job, results))

    def _speculated(self, job: _Speculation, results: list[tuple[str, RewriteOutcome]]) -> None:
        if self._spec is job:
            self._spec = None
        if job.cancelled or self._target() != job.target:
            return
        for tone, outcome in results:
            self._remember(job.target, tone, outcome)
