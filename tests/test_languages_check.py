"""Text in a language other than English: detected locally, kept away from the English-only
local checker, and checked by the AI in its own language (or a clear line without an AI)."""
from __future__ import annotations

from dataclasses import replace

import pytest

from glance.backends.base import Analysis, BackendError, Ctx
from glance.backends.prompts import analyze_system
from glance.config import CHECK_LANGUAGES, GeneralCfg, load_config
from glance.grammar.filters import IssueFilter
from glance.grammar.issues import Issue
from glance.grammar.lang import LanguageDetector
from glance.grammar.langdetect import NAMES, detect
from glance.grammar.store import IgnoredRules, PersonalDictionary
from glance.ui.settings_model import GENERAL
from tests import test_ai_analyze as ai_t

# ---------------------------------------------------------------- detection

FOREIGN = [
    ("es", "Hola, ¿cómo estás? Espero que todo esté bien con el proyecto."),
    ("es", "Necesito que me envíes el informe antes de la reunión de mañana."),
    ("es", "no se si puedo ir mañana pero te aviso en la tarde"),  # no accents, no capitals
    ("fr", "Bonjour, je voulais savoir si vous avez reçu mon message hier."),
    ("fr", "Je ne sais pas si c'est possible pour demain, mais je vais essayer."),
    ("de", "Ich habe die Datei gestern geschickt, aber sie ist nicht angekommen."),
    ("de", "Kannst du mir bitte sagen, wann das Meeting morgen anfängt?"),
    ("pt", "Olá, você pode me enviar o relatório até amanhã? Obrigado."),
    ("pt", "Eu não sei se isso vai funcionar, mas vamos tentar."),
    ("it", "Ciao, non so se domani posso venire alla riunione."),
    ("it", "Grazie mille per il tuo aiuto, è stato molto utile."),
    ("nl", "Ik heb het bestand gisteren gestuurd, maar het is niet aangekomen."),
    ("nl", "Kun je me vertellen hoe laat de vergadering morgen begint?"),
    ("bn", "আমি কাল অফিসে যাব না, শরীর ভালো নেই।"),
    ("hi", "मैं कल ऑफिस नहीं आऊँगा, मेरी तबीयत ठीक नहीं है।"),
    ("ar", "مرحبا، هل يمكنك إرسال التقرير غدا؟"),
    ("ur", "میں کل دفتر نہیں آؤں گا، میری طبیعت ٹھیک نہیں ہے۔"),
    ("fa", "سلام، می‌توانی گزارش را فردا بفرستی؟ ممنون که کمک کردی"),
    ("ru", "Привет, ты можешь отправить мне отчёт завтра?"),
    ("uk", "Привіт, ти можеш надіслати мені звіт завтра? Дякую, це її файл."),
    ("el", "Γεια σου, μπορείς να μου στείλεις την αναφορά αύριο;"),
    ("he", "שלום, אתה יכול לשלוח לי את הדוח מחר?"),
    ("zh", "你好，请明天把报告发给我。"),
    ("ja", "こんにちは、明日レポートを送ってください。"),
    ("ko", "안녕하세요, 내일 보고서를 보내주세요."),
    ("th", "สวัสดีครับ ช่วยส่งรายงานให้ผมพรุ่งนี้ได้ไหม"),
    ("ta", "வணக்கம், நாளை அறிக்கையை அனுப்ப முடியுமா?"),
]

ENGLISH_OR_UNSURE = [
    "I will send the report tomorrow, please check it before the meeting.",
    "pls chk teh reprot asap thx",
    "kubectl rollout restart the nginx ingress",
    "ami kal office e jabo na bhai",  # Banglish: lang.py's own sentence check, not this one
    # short: never enough to tell
    "Gracias", "Hola amigo", "No es nada", "Danke schön", "Merci beaucoup", "ok", "",
    "Ciao!", "Oui oui",
    # mixed, mostly English
    "Thanks for the update, gracias amigo, see you mañana!",
    "Maria de la Cruz is coming to the café on Monday.",
    "Let's meet at the Café de Flore in Paris for a déjà vu moment.",
    "El Niño and La Niña are climate patterns in the Pacific.",
    "The word 你好 means hello in Chinese, and привет is Russian for hi.",
    "Our team in São Paulo said obrigado for the quick fix to the build.",
    "Please review the PR. The function returns la valeur by default.",
    # URLs and code are not words
    "see https://example.com/de/la/que/el/los/es/para",
    "git commit -m 'fix' && git push origin main",
    "🙂🙂🙂 123 456 !!!",
]


@pytest.mark.parametrize("code, text", FOREIGN)
def test_detects_the_language(code, text):
    found = detect(text)
    assert found is not None and found.code == code, found
    assert found.name == NAMES[code] and found.reason in ("script", "words")


@pytest.mark.parametrize("text", ENGLISH_OR_UNSURE)
def test_english_short_and_mixed_text_stay_english(text):
    assert detect(text) is None


def test_reason_says_how_it_was_decided():
    assert detect("আমি কাল অফিসে যাব না").reason == "script"
    assert detect("Ich habe die Datei gestern geschickt.").reason == "words"


def test_mostly_english_with_one_foreign_sentence_stays_english():
    text = ("Hi team, the release is ready and the notes are in the doc. "
            "Please check the numbers before Friday and tell me if anything is off. "
            "Mi jefe dice que está bien.")
    assert detect(text) is None


def test_mostly_foreign_with_english_words_is_still_foreign():
    text = "Hola equipo, el deploy de hoy está listo y el PR ya tiene review. Gracias por todo."
    assert detect(text).code == "es"


def test_a_very_long_text_is_judged_quickly_by_its_start():
    text = "Ich habe die Datei gestern geschickt, aber sie ist nicht angekommen. " * 5000
    assert detect(text).code == "de"


# ---------------------------------------------------------------- the setting

def test_config_default_auto_and_opt_out(tmp_path):
    assert GeneralCfg().check_languages == "auto" and CHECK_LANGUAGES == ("auto", "english")
    p = tmp_path / "config.toml"
    p.write_text('[general]\ncheck_languages = "english"\n')
    assert load_config(p).general.check_languages == "english"
    p.write_text('[general]\ncheck_languages = "klingon"\n')
    assert load_config(p).general.check_languages == "auto"


def test_settings_offer_the_toggle():
    (field,) = [f for f in GENERAL if f.key == ("general", "check_languages")]
    assert [v for v, _ in field.choices] == list(CHECK_LANGUAGES)


SPANISH = "Hola, necesito que me envies el informe antes de la reunion de mañana."
# What the English checker says about it: nearly every word is "misspelled".
SPANISH_HARPER = {w: ("SpellCheck", ("x",)) for w in
                  ("Hola", "necesito", "envies", "informe", "antes", "reunion", "mañana")}


def _spell(text, words):
    out = []
    for w in words:
        s = text.index(w)
        out.append(Issue(f"harper:SpellCheck:{s}:{s + len(w)}", "harper", "SpellCheck", "m",
                         s, s + len(w), ("x",), False))
    return out


def _filter(tmp_path, setting="auto"):
    dic = PersonalDictionary(tmp_path / "dictionary.txt")
    det = LanguageDetector(dic, lambda: setting)
    return IssueFilter(dic, IgnoredRules(tmp_path / "ignored.json"), [],
                       issue_span_filters=[det.spans]), det


def test_detector_follows_the_setting(tmp_path):
    _, det = _filter(tmp_path)
    assert det.language(SPANISH).code == "es"
    (span,) = det.spans(SPANISH, [])
    assert (span.start, span.end, span.kind) == (0, len(SPANISH), "foreign")
    det.languages = lambda: "english"
    assert det.language(SPANISH) is None and det.spans(SPANISH, []) == []


def test_filter_drops_english_findings_on_foreign_text_only(tmp_path):
    flt, _ = _filter(tmp_path)
    issues = _spell(SPANISH, list(SPANISH_HARPER))
    assert flt.apply(SPANISH, issues, "Slack") == []
    english = "I will sned the file tomorrow before the meeting starts."
    kept = flt.apply(english, _spell(english, ["sned"]), "Slack")
    assert [english[i.start:i.end] for i in kept] == ["sned"]


def test_filter_keeps_the_ais_capital_letters_in_foreign_text(tmp_path):
    flt, _ = _filter(tmp_path)
    text = "hola, necesito que me envíes el informe antes de la reunión."
    cap = Issue("llm:llm:capitalization:0:4", "llm", "llm:capitalization", "m", 0, 4,
                ("Hola",), False)
    assert flt.apply(text, [cap], "Slack") == [cap]


def test_english_only_setting_keeps_the_old_behaviour(tmp_path):
    flt, _ = _filter(tmp_path, "english")
    issues = _spell(SPANISH, list(SPANISH_HARPER))
    assert len(flt.apply(SPANISH, issues, "Slack")) == len(issues)


# ---------------------------------------------------------------- the prompt

def test_prompt_names_the_language_and_forbids_translation():
    ctx = Ctx("default", "neutral", "normal", "Slack", language="Spanish")
    system = analyze_system(ctx)
    assert "written in Spanish" in system and "rules of Spanish" in system
    assert "Never translate" in system
    fluent = analyze_system(replace(ctx, correction="fluent"))
    assert "grammatical Spanish" in fluent and "grammatical English" not in fluent


def test_english_prompt_is_unchanged():
    ctx = Ctx("default", "neutral", "normal", "Slack")
    assert "written in" not in analyze_system(ctx)
    assert "grammatical English" in analyze_system(replace(ctx, correction="fluent"))


# ---------------------------------------------------------------- routing (fake backend)

SPANISH_AI = Analysis("neutral", False, None, (), corrected=(
    "Hola, necesito que me envíes el informe antes de la reunión de mañana."))


class LangRig(ai_t.Rig):
    """The AI rig in the default `[general] check = "shortcut"` mode, with the daemon's
    language detector in both the filter and the coordinator."""

    def __init__(self, tmp_path, setting="auto", **kw):
        self.setting = setting
        det = LanguageDetector(PersonalDictionary(tmp_path / "dictionary.txt"),
                               lambda: self.setting)
        super().__init__(tmp_path, patterns=SPANISH_HARPER, language_of=det.language, **kw)
        self.c._filter = IssueFilter(PersonalDictionary(tmp_path / "dictionary.txt"),
                                     IgnoredRules(tmp_path / "ignored.json"), [],
                                     issue_span_filters=[det.spans])
        self.cfg = replace(self.cfg, general=GeneralCfg())
        self.c.refresh()

    def check(self, text):
        self.c.handle_snapshot(ai_t.snap(text))
        self.c.check_now()
        self.clock.advance(50)
        return self.overlay.strip


def _texts(rig):
    t = rig.c.current.text
    return [(i.source, t[i.start:i.end]) for i in rig.c.issues]


def test_spanish_goes_to_the_ai_told_its_language(tmp_path):
    rig = LangRig(tmp_path, analysis=SPANISH_AI)
    strip = rig.check(SPANISH)
    (call,) = [c for c in rig.backend.calls if c.kind == "analyze"]
    assert call.ctx.language == "Spanish"
    assert all(src == "llm" for src, _ in _texts(rig))  # no English spell-check marks
    assert ("llm", "envies") in _texts(rig) and ("llm", "reunion") in _texts(rig)
    assert strip is not None and strip.can_use


def test_spanish_without_an_ai_shows_one_clear_line(tmp_path):
    rig = LangRig(tmp_path, choice=None)
    strip = rig.check(SPANISH)
    assert rig.backend.calls == [] and rig.c.issues == ()
    assert strip is not None and strip.note == "Spanish: connect an AI to check this language"
    assert not strip.segments


def test_bangla_without_an_ai_names_bangla(tmp_path):
    rig = LangRig(tmp_path, choice=None)
    strip = rig.check("আমি কাল অফিসে যাব না, শরীর ভালো নেই।")
    assert strip is not None and strip.note == "Bangla: connect an AI to check this language"


def test_spanish_when_the_ai_fails_says_so_without_quick_fixes(tmp_path):
    rig = LangRig(tmp_path, analysis=SPANISH_AI)
    rig.backend.script(BackendError("timeout"))
    strip = rig.check(SPANISH)
    assert rig.c.issues == ()
    assert strip is not None and strip.note == "Spanish: AI check timed out"


def test_english_is_unchanged(tmp_path):
    rig = LangRig(tmp_path, analysis=ai_t.CALM)
    text = "Hola team, necesito the informe before the meeting, thanks so much."
    rig.check(text)
    (call,) = [c for c in rig.backend.calls if c.kind == "analyze"]
    assert call.ctx.language == ""
    assert ("harper", "necesito") in _texts(rig) or ("harper", "Hola") in _texts(rig)


def test_english_only_setting_routes_nothing(tmp_path):
    rig = LangRig(tmp_path, setting="english", choice=None)
    strip = rig.check(SPANISH)
    assert ("harper", "necesito") in _texts(rig)  # the old behaviour: English findings
    assert strip is None or strip.note is None or "connect an AI" not in strip.note


def test_only_the_code_and_reason_are_logged(tmp_path, capsys):
    rig = LangRig(tmp_path, analysis=SPANISH_AI)
    rig.check(SPANISH)
    err = capsys.readouterr().err
    assert "check_language lang=es reason=words" in err
    assert "necesito" not in err and "informe" not in err
