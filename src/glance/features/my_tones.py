"""Saved tones: a "Rewrite as…" instruction the user chose to keep under a short name.

They live in config.toml as `[[my_tone]]` tables (`name`, `instruction`), the user's own
words: only what they asked to save, never anything they typed in a field. A saved tone is
offered after the built-in ones (the Glance Assistant's chips, the status icon's toolbar, the
selection bar's ⋯ row) under the key `my:<name>`, and it rewrites exactly as "Rewrite as…"
does: the instruction goes in <glance_instruction>, on stdin, never in a system prompt.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from pathlib import Path

from glance.config import (
    MY_TONE_INSTRUCTION_CHARS,
    MY_TONE_NAME_CHARS,
    MY_TONES_MAX,
    ConfigError,
    MyTone,
    load_config,
    update_config,
    validate_text,
)

PREFIX = "my:"
SAVE_KEY = "save_tone"  # the "Save as a tone" chip, offered beside a custom rewrite
SAVE_LABEL = "Save as a tone"
NAME_WORDS = 3  # the default name: the instruction's first few words
_EDGE = re.compile(r"^[\W_]+|[\W_]+$")


def key(tone: MyTone) -> str:
    return PREFIX + tone.name


def is_key(k: str) -> bool:
    return k.startswith(PREFIX) and len(k) > len(PREFIX)


def find(tones: Iterable[MyTone], k: str) -> MyTone | None:
    """The saved tone of chip key `my:<name>`, or None."""
    if not is_key(k):
        return None
    name = k[len(PREFIX):].casefold()
    return next((t for t in tones if t.name.casefold() == name), None)


def with_instruction(tones: Iterable[MyTone], instruction: str | None) -> MyTone | None:
    """The saved tone whose instruction this is (as "Rewrite as…" would send it)."""
    if not instruction:
        return None
    want = " ".join(instruction.split()).casefold()
    return next((t for t in tones if " ".join(t.instruction.split()).casefold() == want), None)


def clean_name(name: str) -> str:
    return " ".join(name.split())[:MY_TONE_NAME_CHARS].strip()


def default_name(instruction: str) -> str:
    """"make it sound like a pirate" -> "Make it sound"."""
    words = [w for w in (_EDGE.sub("", w) for w in instruction.split()) if w]
    name = clean_name(" ".join(words[:NAME_WORDS])) or "My tone"
    return name[0].upper() + name[1:]


def safe_instruction(instruction: str) -> str:
    """What is stored: the instruction without anything secret in it, at most the length a
    custom instruction may have."""
    from glance.privacy.redact import find_secrets

    out, pos = [], 0
    for span in find_secrets(instruction):
        out += [instruction[pos:span.start], "[secret]"]
        pos = span.end
    out.append(instruction[pos:])
    return "".join(out).strip()[:MY_TONE_INSTRUCTION_CHARS].strip()


def _write(path: Path, tones: list[MyTone]) -> None:
    rows = [{"name": t.name, "instruction": t.instruction} for t in tones]
    update_config(path, "my_tone", rows or None, check=validate_text)


def add_tone(path: Path, name: str, instruction: str) -> MyTone:
    """Save `instruction` as a tone named `name` (its default name when blank) and return it.
    An instruction saved before keeps its tone; a name in use gets " 2", " 3"…. Raises
    ConfigError (nothing written) when the file cannot be read or the list is full."""
    instruction = safe_instruction(instruction)
    if not instruction:
        raise ConfigError("my_tone", "the instruction is empty")
    tones = list(load_config(path).my_tones)
    same = with_instruction(tones, instruction)
    if same is not None:
        return same
    if len(tones) >= MY_TONES_MAX:
        raise ConfigError("my_tone", f"at most {MY_TONES_MAX} saved tones")
    base = clean_name(name) or default_name(instruction)
    taken = {t.name.casefold() for t in tones}
    picked, n = base, 2
    while picked.casefold() in taken:
        suffix = f" {n}"
        picked = base[:MY_TONE_NAME_CHARS - len(suffix)].rstrip() + suffix
        n += 1
    tone = MyTone(picked, instruction)
    _write(path, [*tones, tone])
    return tone


def delete_tone(path: Path, name: str) -> bool:
    """Remove the saved tone `name`; False when there is none by that name."""
    tones = list(load_config(path).my_tones)
    keep = [t for t in tones if t.name.casefold() != name.casefold()]
    if len(keep) == len(tones):
        return False
    _write(path, keep)
    return True


def saver(path: Callable[[], Path], on_written: Callable[[], None]
          ) -> Callable[[str, str], MyTone | None]:
    """glanced's "Save as a tone": `add_tone` on the config file, then `on_written()` (the
    watcher's reload) so the new chip shows at once; None when nothing could be written
    (a line names the reason's kind, never the instruction)."""
    from glance.log import log_event

    def save(name: str, instruction: str) -> MyTone | None:
        try:
            tone = add_tone(path(), name, instruction)
        except (ConfigError, OSError) as e:
            log_event("config_write_failed", kind=type(e).__name__)
            return None
        log_event("tone_saved")
        on_written()
        return tone

    return save
