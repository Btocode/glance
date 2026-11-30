"""Tell Glance: what a typed request asks for. Pure: no I/O, no logging, nothing kept.

`route("formal")` is the Formal tone, `route("translate to Spanish")` a translation into
Spanish, `route("reply politely declining")` a reply that says that. Anything not recognised
is the custom "Rewrite as…" instruction, as typed (it reaches the AI inside
<glance_instruction>, on stdin, like every custom rewrite).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from glance.backends.prompts import TONES

# What Tell Glance can do: a tone (`tone` set), a custom rewrite (`instruction` is the
# user's words), or one of the selection actions (translate's `language`, reply's
# `instruction`, either may be None).
ACTIONS = ("tone", "custom", "translate", "explain", "summarize", "fix", "reply")
MAX_INSTRUCTION = 300  # as many characters as the entry takes
MAX_LANGUAGE = 40


@dataclass(frozen=True)
class Route:
    action: str
    tone: str | None = None
    instruction: str | None = None
    language: str | None = None


# Words for each tone beyond its own key and label; "more X" works for each of them too.
_TONE_WORDS: dict[str, tuple[str, ...]] = {
    "friendlier": ("friendly", "warm", "warmer", "nice", "nicer", "kind", "kinder", "casual",
                   "relaxed", "less formal", "less stiff", "cheerful"),
    "more_direct": ("direct", "blunt", "assertive", "straightforward", "to the point",
                    "confident", "less hedging", "clearer"),
    "shorter": ("short", "concise", "brief", "briefer", "shorten", "shorten it", "trim",
                "trim it", "tighten", "tighten it", "tighter", "condense", "condense it",
                "less wordy", "cut it down", "succinct", "crisp", "crisper"),
    "professional": ("pro", "polished", "businesslike", "business", "work appropriate",
                     "workplace"),
    "formal": ("formally", "official", "very formal", "less casual", "stiff"),
    "diplomatic": ("tactful", "polite", "politer", "gentle", "gentler", "soft", "softer",
                   "soften", "soften it", "considerate", "less harsh", "less rude", "nicer tone"),
    "sharpen_prompt": ("sharpen", "sharpen it", "sharpen the prompt", "sharpen this prompt",
                       "better prompt", "improve prompt", "improve the prompt", "prompt"),
    "add_structure": ("structure", "structured", "structure it", "organize", "organise",
                      "organize it", "organise it", "add headings", "paragraphs"),
}

_FILLERS = ("please ", "pls ", "can you ", "could you ", "would you ", "make it ",
            "make this ", "make that ", "make ", "rewrite it ", "rewrite this ",
            "rewrite as ", "rewrite in ", "rewrite to be ", "rewrite ", "change it to ",
            "turn it ", "sound ", "be ", "a bit ", "a little ", "slightly ", "much ")
_TRAILERS = (" please", " pls", " tone", " sounding", " version", " style", " instead")

_EXPLAIN = frozenset({"explain", "explain it", "explain this", "explain that", "eli5",
                      "what does this mean", "what does it mean", "what does that mean",
                      "what is this", "meaning", "what's this", "whats this", "define",
                      "define this", "explain like im 5", "explain like i'm 5"})
_SUMMARIZE = frozenset({"summarize", "summarise", "summary", "summarize it", "summarise it",
                        "summarize this", "summarise this", "sum up", "sum it up", "tldr",
                        "tl;dr", "tl dr", "gist", "the gist", "give me the gist",
                        "key points", "main points", "recap"})
_FIX = frozenset({"fix", "fix it", "fix this", "fix grammar", "fix the grammar",
                  "fix my grammar", "grammar", "fix spelling", "fix the spelling", "spelling",
                  "spellcheck", "spell check", "fix typos", "fix the typos", "typos",
                  "correct", "correct it", "correct this", "proofread", "proofread it",
                  "proofread this", "check grammar", "check spelling", "grammar check",
                  "fix grammar and spelling", "fix spelling and grammar", "fix mistakes",
                  "fix the mistakes"})
_TRANSLATE = re.compile(
    r"^(?:translate|translation)\b(?:\s+(?:it|this|that|the text))?"
    r"(?:\s+(?:to|into|in))?(?:\s+(?P<lang>.+))?$")
_IN_LANGUAGE = re.compile(r"^(?:in|into|to)\s+(?P<lang>[a-z][a-z \-]{1,30})$")
_REPLY = re.compile(
    r"^(?:reply|respond|answer|write a reply|draft a reply|write a response|draft a response)\b"
    r"(?:\s+(?:to\s+)?(?:it|this|that|them|him|her))?(?:\s*[:,\-]\s*|\s+)?(?P<what>.*)$")


def _norm(text: str) -> str:
    t = " ".join(text.split()).casefold()
    return t.strip(" .!?…\"'")


def _tone_table() -> dict[str, str]:
    table: dict[str, str] = {}
    for key, spec in TONES.items():
        if key == "custom":
            continue
        for word in (key.replace("_", " "), spec.label.casefold(), *_TONE_WORDS.get(key, ())):
            table.setdefault(word, key)
            if not word.startswith(("more ", "less ")):
                table.setdefault(f"more {word}", key)
    return table


_TONE_TABLE = _tone_table()


def _tone(t: str) -> str | None:
    """The tone `t` names, with "please", "make it", "… tone" and the like around it."""
    seen: set[str] = set()
    todo = [t]
    while todo:
        cur = todo.pop()
        if cur in seen or not cur:
            continue
        seen.add(cur)
        if cur in _TONE_TABLE:
            return _TONE_TABLE[cur]
        for f in _FILLERS:
            if cur.startswith(f):
                todo.append(cur[len(f):].strip())
        for f in _TRAILERS:
            if cur.endswith(f):
                todo.append(cur[: -len(f)].strip())
        if cur.startswith(("a ", "an ")):  # "a friendlier tone", "an official version"
            todo.append(cur.split(" ", 1)[1])
    return None


def _language(raw: str) -> str | None:
    lang = " ".join(raw.split()).strip(" .!?:,")
    if lang.casefold().endswith(" please"):
        lang = lang[:-len(" please")]
    lang = lang[:MAX_LANGUAGE].strip()
    if not lang:
        return None
    return lang.title() if lang == lang.casefold() else lang


def _original_tail(text: str, t: str, tail: str) -> str:
    """`tail` (the end of the normalised `t`) as the user typed it, in their letter case."""
    flat = " ".join(text.split()).strip(" .!?…\"'")
    if not tail:
        return ""
    return flat[len(flat) - len(tail):] if len(flat) == len(t) else tail


def route(text: str) -> Route | None:
    """What `text` asks for; None for an empty request."""
    t = _norm(text)
    if not t:
        return None
    if t in _EXPLAIN:
        return Route("explain")
    if t in _SUMMARIZE:
        return Route("summarize")
    if t in _FIX:
        return Route("fix")
    m = _TRANSLATE.match(t)
    if m:
        lang = m.group("lang")
        return Route("translate", language=_language(_original_tail(text, t, lang)) if lang
                     else None)
    m = _IN_LANGUAGE.match(t)
    if m and m.group("lang").strip().title() in _KNOWN_LANGUAGES:
        return Route("translate", language=m.group("lang").strip().title())
    m = _REPLY.match(t)
    if m:
        what = m.group("what").strip()
        return Route("reply", instruction=_original_tail(text, t, what)[:MAX_INSTRUCTION] or None)
    tone = _tone(t)
    if tone is not None:
        return Route("tone", tone=tone)
    return Route("custom", tone="custom",
                 instruction=" ".join(text.split())[:MAX_INSTRUCTION])


def _known_languages() -> frozenset[str]:
    from glance.languages import POPULAR

    return frozenset((*POPULAR, "Italian", "Dutch", "Korean", "Turkish", "Polish", "Swedish",
                      "Greek", "Hebrew", "Indonesian", "Vietnamese", "Thai", "Bengali",
                      "Persian", "Ukrainian", "Malay", "Tamil", "Czech", "Romanian"))


_KNOWN_LANGUAGES = _known_languages()

# The chips under the entry, for discovery: (label, what it puts in the entry, whether that
# is the whole request). "Translate…" fills "translate to " and waits for the language.
SUGGESTIONS: tuple[tuple[str, str, bool], ...] = (
    ("Formal", "formal", True),
    ("Diplomatic", "diplomatic", True),
    ("Shorter", "shorter", True),
    ("Fix grammar", "fix grammar", True),
    ("Explain", "explain", True),
    ("Translate…", "translate to ", False),
)
PROMPT = "Tell Glance what to do"
PLACEHOLDER = "e.g. formal, shorter, translate to Spanish, reply politely declining"
