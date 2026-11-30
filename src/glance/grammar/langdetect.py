"""Cheap, local guess at the language a whole field is written in.

The local checker (Harper) knows English only: run on Spanish it underlines nearly every
word. `detect` says when a text is confidently in another language, so those findings can be
dropped and the check left to the AI, told which language it is reading.

Deliberately conservative: None (English, or not sure) unless the evidence is strong.
  - Script: most of the letters are in one non-Latin script (Bangla, Devanagari, Arabic,
    Cyrillic, CJK, ...). That is decided by Unicode ranges alone.
  - Latin script: at least MIN_WORDS words, at least MIN_HITS of them common function words
    of one language (es fr de pt it nl), a quarter of the text, at least twice the English
    ones, and more than any other candidate. Short or mostly-English text stays English.

Nothing here logs or stores the text; callers log only the code and the reason.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

MIN_WORDS = 4  # Latin script: fewer words than this is never called non-English
MIN_HITS = 3  # function words of the language needed
MIN_SHARE = 0.25  # ...as a share of all the words
SCRIPT_SHARE = 0.6  # non-Latin script: the share of the letters it needs
SCRIPT_MIN_LETTERS = 2
MAX_CHARS = 20000  # a very long text is judged by its start

NAMES: dict[str, str] = {
    "es": "Spanish", "fr": "French", "de": "German", "pt": "Portuguese", "it": "Italian",
    "nl": "Dutch", "bn": "Bangla", "hi": "Hindi", "ar": "Arabic", "ur": "Urdu",
    "fa": "Persian", "ru": "Russian", "uk": "Ukrainian", "el": "Greek", "he": "Hebrew",
    "th": "Thai", "ko": "Korean", "ja": "Japanese", "zh": "Chinese", "ta": "Tamil",
    "pa": "Punjabi", "gu": "Gujarati", "te": "Telugu", "kn": "Kannada", "ml": "Malayalam",
    "si": "Sinhala", "ka": "Georgian", "hy": "Armenian", "am": "Amharic",
}


@dataclass(frozen=True)
class Language:
    code: str  # ISO 639-1, a key of NAMES
    reason: str  # "script" or "words": what decided it (safe to log; the text never is)

    @property
    def name(self) -> str:
        return NAMES[self.code]


# (first, last, script) code-point ranges; scripts named by the language they stand for, the
# few shared ones (Arabic, Cyrillic, Han) refined in `_script_language`.
_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0370, 0x03FF, "el"), (0x0400, 0x052F, "cyrl"), (0x0530, 0x058F, "hy"),
    (0x0590, 0x05FF, "he"), (0x0600, 0x06FF, "arab"), (0x0750, 0x077F, "arab"),
    (0x0900, 0x097F, "hi"), (0x0980, 0x09FF, "bn"), (0x0A00, 0x0A7F, "pa"),
    (0x0A80, 0x0AFF, "gu"), (0x0B80, 0x0BFF, "ta"), (0x0C00, 0x0C7F, "te"),
    (0x0C80, 0x0CFF, "kn"), (0x0D00, 0x0D7F, "ml"), (0x0D80, 0x0DFF, "si"),
    (0x0E00, 0x0E7F, "th"), (0x10A0, 0x10FF, "ka"), (0x1100, 0x11FF, "ko"),
    (0x1200, 0x137F, "am"), (0x3040, 0x30FF, "kana"), (0x3130, 0x318F, "ko"),
    (0x3400, 0x4DBF, "han"), (0x4E00, 0x9FFF, "han"), (0xAC00, 0xD7AF, "ko"),
    (0xFB50, 0xFDFF, "arab"), (0xFE70, 0xFEFF, "arab"),
)
_URDU = set("ٹڈڑںے")  # letters Arabic and Persian do not use
_PERSIAN = set("پچژگ")
_UKRAINIAN = set("іїєґІЇЄҐ")

_words = str.split
_STOPWORDS: dict[str, frozenset[str]] = {k: frozenset(_words(v)) for k, v in {
    "en": """the and is are was were to of in it that this you for on with be have has had
        not but at by from they we he she will would can do does did i my your our me so if
        or as what there just all about an been get got please thanks thank know think
        should could out up no yes how when which them their its i'm don't can't it's that's
        i'll you're isn't didn't doesn't won't i've we're let's there's what's here also
        some any one more very""",
    "es": """el la los las de del que y en un una es por con para no se lo le les su sus al
        como más pero muy está están estoy estás esté son soy hay yo tú mi me te nos ya
        también porque cuando donde dónde qué cómo este esta esto eso todo todos bien
        gracias hola sí tiene tengo puedo puedes hacer mañana hoy ahora nada algo usted
        ustedes vamos fue era hemos han hasta sobre entre sin""",
    "fr": """le la les des du de un une et est que qui pas ne je tu il elle nous vous ils
        ce cette ces mais pour avec dans sur au aux en sont suis très bien merci bonjour
        oui faire peux être avoir ai avez était aussi tout tous rien ça mon ma mes ton
        votre notre leur où quand comment pourquoi demain aujourd'hui j'ai c'est n'est
        qu'il qu'on peut fait sans chez donc""",
    "de": """der die das und ist nicht ich du er sie es wir ihr mit von zu den dem des ein
        eine einen einem auf für im in auch aber wie sich sind bist haben habe wird werden
        kann noch nur schon sehr wenn dass oder wo warum heute morgen bitte danke ja nein
        mein dein kein keine mir dich mich uns euch hier jetzt gut mal doch gibt diese
        dieser wurde nach bei""",
    "pt": """o os um uma de do da dos das em no na nos nas que e é não com para por mas se
        eu você ele ela nós eles meu minha seu sua isso isto este esta está estou são sou
        tem tenho muito mais também já quando onde como porque obrigado obrigada olá sim
        hoje amanhã agora pode fazer vai foi ser ter vocês então até sem""",
    "it": """il lo la gli le di del della dei che e è non un una per con ma sono sei siamo
        hai ha abbiamo mi ti ci si io tu lui lei noi voi loro questo questa quello molto
        anche più dove quando perché grazie ciao sì oggi domani adesso ora fare essere nel
        nella alla al dal sul cosa tutto bene in c'è dell'""",
    "nl": """de het een en van dat die niet ik je jij hij zij ze wij met voor op aan om te
        er maar ook als bij nog wel geen zijn heb heeft hebben kan kunnen wordt naar uit
        dit deze hoe wat waar waarom wanneer dank bedankt alsjeblieft ja nee mijn jouw ons
        onze morgen vandaag nu goed dus in""",
}.items()}

# Letters only one candidate uses (one point each, three at most per letter).
_LETTERS: dict[str, str] = {"es": "ñ¿¡", "de": "äöüß", "pt": "ãõ", "fr": "œêâîûë"}
# Elisions ("l'équipe", "j'arrive", "dell'anno"): the part before the apostrophe.
_ELISIONS: dict[str, frozenset[str]] = {
    "fr": frozenset(["l", "j", "c", "d", "n", "qu", "s", "m", "t", "jusqu", "lorsqu"]),
    "it": frozenset(["l", "dell", "nell", "all", "sull", "dall", "un", "c"]),
}

_URL = re.compile(r"\S+://\S+|www\.\S+|\S+@\S+\.\S+")
_LATIN_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*")


def _script_of(ch: str) -> str | None:
    cp = ord(ch)
    for lo, hi, script in _RANGES:
        if lo <= cp <= hi:
            return script
    return None


def _script_language(script: str, text: str, scripts: Counter[str]) -> str:
    if script == "arab":
        chars = set(text)
        return "ur" if chars & _URDU else "fa" if chars & _PERSIAN else "ar"
    if script == "cyrl":
        return "uk" if set(text) & _UKRAINIAN else "ru"
    if script in ("han", "kana"):
        return "ja" if scripts["kana"] else "zh"
    return script


def _by_script(text: str) -> Language | None:
    scripts: Counter[str] = Counter()
    latin = 0
    for ch in text:
        if not ch.isalpha():
            continue
        if ord(ch) < 0x0250:
            latin += 1
            continue
        script = _script_of(ch)
        if script is not None:
            scripts[script] += 1
    if not scripts:
        return None
    merged = Counter(scripts)
    merged["han"] += merged.pop("kana", 0)  # Japanese mixes kana and kanji
    script, count = merged.most_common(1)[0]
    total = latin + sum(merged.values())
    if count < SCRIPT_MIN_LETTERS or count / total < SCRIPT_SHARE:
        return None
    return Language(_script_language(script, text, scripts), "script")


def _by_words(text: str) -> Language | None:
    words = [w.casefold() for w in _LATIN_WORD.findall(_URL.sub(" ", text))]
    if len(words) < MIN_WORDS:
        return None
    hits = {lang: sum(1 for w in words if w in stop) for lang, stop in _STOPWORDS.items()}
    hits["en"] += sum(1 for w in words if w.endswith("n't"))
    for lang, prefixes in _ELISIONS.items():
        hits[lang] += sum(1 for w in words
                          if "'" in w and w.split("'", 1)[0] in prefixes and w not in
                          _STOPWORDS[lang])
    lowered = text.casefold()
    score = {lang: n + sum(min(lowered.count(ch), 3) for ch in _LETTERS.get(lang, ""))
             for lang, n in hits.items()}
    english = hits.pop("en")
    score.pop("en")
    ranked = sorted(score, key=lambda lang: score[lang], reverse=True)
    best, second = ranked[0], ranked[1]
    if (hits[best] < MIN_HITS or hits[best] / len(words) < MIN_SHARE
            or score[best] < 2 * english or score[best] <= score[second]):
        return None
    return Language(best, "words")


def detect(text: str) -> Language | None:
    """The language of `text` when it is confidently not English; None otherwise."""
    text = text[:MAX_CHARS].replace("’", "'")
    return _by_script(text) or _by_words(text)
