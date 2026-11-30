"""Tell Glance: the typed request's routing (pure), and the flow from the shortcut to a
rewrite or an answer, wired as glanced wires it, with fakes."""
import pytest

from glance.backends.prompts import TONES
from glance.config import GeneralCfg
from glance.features.tell import NOTHING
from glance.features.tell_route import SUGGESTIONS, Route, route
from glance.protocol import Edit, text_sha256
from glance.ui.shortcut_table import GLANCE_ACTIONS, LINUX_RESERVED, MAC_RESERVED
from tests.fakes import win
from tests.test_daemon_wiring import TEXT, Rig, snap

# ------------------------------------------------------------------ routing


@pytest.mark.parametrize("typed, tone", [
    ("formal", "formal"), ("Formal", "formal"), ("more formal", "formal"),
    ("make it more formal please", "formal"), ("Formal.", "formal"),
    ("diplomatic", "diplomatic"), ("be more tactful", "diplomatic"), ("polite", "diplomatic"),
    ("shorter", "shorter"), ("concise", "shorter"), ("shorten it", "shorter"),
    ("friendlier", "friendlier"), ("friendly", "friendlier"), ("a friendlier tone", "friendlier"),
    ("warmer", "friendlier"), ("more direct", "more_direct"), ("direct", "more_direct"),
    ("be more direct", "more_direct"), ("professional", "professional"),
    ("more professional", "professional"), ("sharpen prompt", "sharpen_prompt"),
    ("sharpen the prompt", "sharpen_prompt"), ("add structure", "add_structure"),
    ("structure it", "add_structure"),
])
def test_tone_names_and_synonyms(typed, tone):
    assert route(typed) == Route("tone", tone=tone)


def test_every_tone_is_reachable_by_its_key_and_its_label():
    for key, spec in TONES.items():
        if key == "custom":
            continue
        assert route(spec.label) == Route("tone", tone=key)
        assert route(key.replace("_", " ")) == Route("tone", tone=key)


@pytest.mark.parametrize("typed, language", [
    ("translate to Spanish", "Spanish"), ("translate to spanish", "Spanish"),
    ("Translate this into French please", "French"), ("translate it to German", "German"),
    ("translate into Brazilian Portuguese", "Brazilian Portuguese"),
    ("in German", "German"), ("to japanese", "Japanese"), ("translate", None),
    ("translate to ", None),
])
def test_translate(typed, language):
    assert route(typed) == Route("translate", language=language)


@pytest.mark.parametrize("typed, action", [
    ("explain", "explain"), ("Explain this", "explain"), ("what does this mean?", "explain"),
    ("summarize", "summarize"), ("summarise", "summarize"), ("tl;dr", "summarize"),
    ("sum it up", "summarize"), ("fix grammar", "fix"), ("Fix grammar", "fix"),
    ("fix spelling", "fix"), ("proofread", "fix"), ("fix typos", "fix"),
])
def test_actions(typed, action):
    assert route(typed) == Route(action)


@pytest.mark.parametrize("typed, what", [
    ("reply politely declining", "politely declining"),
    ("Reply: Thanks, but not this week", "Thanks, but not this week"),
    ("reply to it saying yes", "saying yes"), ("respond kindly", "kindly"), ("reply", None),
])
def test_reply_keeps_what_it_should_say_as_typed(typed, what):
    assert route(typed) == Route("reply", instruction=what)


@pytest.mark.parametrize("typed", [
    "make it a bullet list", "as a pirate", "replying is hard", "in the voice of a lawyer",
    "explain the second sentence", "more formal but keep the joke",
])
def test_anything_else_is_the_custom_rewrite_as_typed(typed):
    assert route(typed) == Route("custom", tone="custom", instruction=typed)


def test_custom_instruction_is_one_line_and_bounded():
    assert route("  as   a\npirate ") == Route("custom", tone="custom", instruction="as a pirate")
    assert len(route("x" * 1000).instruction) == 300


@pytest.mark.parametrize("typed", ["", "   ", "\n", "...", "?"])
def test_an_empty_request_is_nothing(typed):
    assert route(typed) is None


def test_every_suggestion_chip_routes_to_what_it_says():
    got = {label: route(text) for label, text, _submit in SUGGESTIONS}
    assert got["Formal"] == Route("tone", tone="formal")
    assert got["Diplomatic"] == Route("tone", tone="diplomatic")
    assert got["Shorter"] == Route("tone", tone="shorter")
    assert got["Fix grammar"] == Route("fix") and got["Explain"] == Route("explain")
    assert got["Translate…"] == Route("translate")  # it waits for the language
    assert [s for _l, _t, s in SUGGESTIONS if not s] == [False]


# ------------------------------------------------------------------ the shortcut


def test_the_shortcut_is_free_and_listed():
    chord = GeneralCfg().hotkeys["tell"]
    assert chord == "Super+Alt+t"
    assert chord not in {c for c, _ in LINUX_RESERVED}
    from glance.platform.macos.hotkeys_mac import mac_hotkeys

    assert mac_hotkeys({"tell": chord}) == {"tell": "Ctrl+Alt+t"}
    assert "Ctrl+Alt+t" not in {c for c, _ in MAC_RESERVED}
    assert "tell" in dict(GLANCE_ACTIONS)


# ------------------------------------------------------------------ the flow


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.f.tell._run_read = lambda work, done: done(work())  # no thread here
    return r


def _tell(rig, typed, back=True):
    rig.f.actions["tell"]()
    prompt, answer = rig.screen.asked[-1]
    assert prompt == "Tell Glance what to do"
    answer(typed, back)


def rewrites(rig):
    return [c for c in rig.backend.calls if c.kind == "rewrite"]


def test_the_entry_opens_under_the_caret_with_the_chips_and_reads_nothing(rig):
    rig.focus()
    rig.f.actions["tell"]()
    assert len(rig.screen.asked) == 1
    assert rig.screen.ask_chips == SUGGESTIONS
    assert rig.screen.ask_at == (100, 200 + 18 + 8)  # under the caret line
    assert rig.sel.reads == [] and rewrites(rig) == []


def test_a_tone_rewrites_the_field_in_the_panel_and_apply_types_it(rig):
    rig.focus()
    rig.f.actions["tell"]()
    rig.c.handle_focus_lost("window")  # the entry took the focus
    rig.screen.asked[-1][1]("more formal please", True)
    assert rewrites(rig) == []  # the field is not back yet
    rig.c.handle_snapshot(snap())
    rig.clock.advance(0)
    (call,) = rewrites(rig)
    assert (call.tone, call.custom) == ("formal", None)
    panel = rig.screen.panel
    assert panel is not None and [c.key for c in panel.tone_chips if c.selected] == ["formal"]
    assert rig.capture.applies == []  # shown first; Apply types it
    rig.c.use_strip()
    (req,) = rig.capture.applies
    assert req.edit == Edit(0, len(TEXT), "Thanks so much, will do!")
    assert req.expected_sha256 == text_sha256(TEXT)


def test_anything_else_is_rewrite_as_with_the_instruction_off_argv(rig):
    rig.focus()
    _tell(rig, "as a pirate")
    rig.c.handle_snapshot(snap())
    rig.clock.advance(0)
    (call,) = rewrites(rig)
    assert (call.tone, call.custom) == ("custom", "as a pirate")  # the instruction argument


def test_a_rewrite_where_the_focus_did_not_come_back_is_a_copy(rig):
    rig.focus()
    _tell(rig, "shorter", back=False)
    rig.clock.advance(0)
    assert rig.screen.panel.can_apply is False
    rig.c.use_strip()
    assert rig.capture.applies == []


def test_the_field_is_left_alone_when_its_text_changed_meanwhile(rig):
    rig.focus()
    rig.f.actions["tell"]()
    rig.c.handle_focus_lost("window")
    rig.screen.asked[-1][1]("formal", True)
    rig.c.handle_snapshot(snap(TEXT + " more"))
    rig.clock.advance(0)
    assert rewrites(rig) == [] and rig.capture.applies == []


def test_explain_on_the_field_opens_the_result_panel(rig):
    rig.focus()
    _tell(rig, "explain")
    v = rig.screen.panel
    assert v.mode == "result" and v.result.title == "Explain"
    assert v.result.text == "Thanks so much, will do!"
    (call,) = rewrites(rig)
    assert call.tone == "explain" and call.text == TEXT


def test_fix_grammar_on_the_field_replaces_through_the_verified_write_back(rig):
    rig.focus()
    _tell(rig, "fix grammar")
    v = rig.screen.panel
    assert v.mode == "result" and v.result.can_replace
    rig.f.actions_bar.replace()
    (req,) = rig.capture.applies
    assert req.edit == Edit(0, len(TEXT), "Thanks so much, will do!")


def test_a_selection_is_read_only_after_the_request_and_answered_in_the_result_panel(rig):
    rig.focus()
    rig.sel.set("the deploy failed with exit code 137", win("gedit", xid=7))
    rig.f.actions["tell"]()
    assert rig.sel.reads == []  # opening the entry reads nothing
    assert rig.screen.ask_at == (300, 216)  # at the pointer, which made the selection
    rig.screen.asked[-1][1]("translate to Spanish", True)
    assert len(rig.sel.reads) == 1
    v = rig.screen.panel
    assert v.mode == "result" and v.result.title == "Translate to Spanish"
    (call,) = rewrites(rig)
    assert call.tone == "translate" and call.custom == "Target language: Spanish"
    assert call.text == "the deploy failed with exit code 137"
    assert rig.cfg.selection.translate_to != "Spanish"  # not remembered as the default


def test_a_tone_on_a_selection(rig):
    rig.sel.set("we cant do friday", win("Mousepad", xid=7))
    _tell(rig, "diplomatic")
    v = rig.screen.panel
    assert v.mode == "result" and v.result.title == "Rewrite: Diplomatic"
    (call,) = rewrites(rig)
    assert (call.tone, call.custom) == ("diplomatic", None)


def test_a_custom_request_on_a_selection_carries_the_instruction(rig):
    rig.sel.set("we cant do friday", win("Mousepad", xid=7))
    _tell(rig, "as a haiku")
    v = rig.screen.panel
    assert v.mode == "result" and v.result.title == "Rewrite: as a haiku"
    (call,) = rewrites(rig)
    assert (call.tone, call.custom) == ("custom", "as a haiku")


def test_reply_on_a_selection_says_what_was_asked(rig):
    rig.sel.set("Can you join the call on Friday?", win("Mousepad", xid=7))
    _tell(rig, "reply politely declining")
    (call,) = rewrites(rig)
    assert (call.tone, call.custom) == ("reply", "politely declining")


def test_an_empty_selection_falls_back_to_the_field(rig):
    rig.focus()
    rig.sel.set("", win("gedit", xid=7))
    _tell(rig, "summarize")
    (call,) = rewrites(rig)
    assert call.tone == "summarize" and call.text == TEXT


def test_a_selection_the_gate_refuses_is_never_read(rig):
    rig.sel.set("hunter2 is my password", win("keepassxc", xid=7))
    _tell(rig, "explain")
    assert rig.sel.reads == [] and rewrites(rig) == []


def test_nothing_to_act_on_says_so_and_opens_no_entry(rig):
    rig.f.actions["tell"]()
    assert rig.screen.asked == []
    assert any(summary == NOTHING for summary, _b in rig.notifier.calls)


def test_paused_does_nothing(rig):
    rig.focus()
    rig.c.toggle_pause()
    rig.f.actions["tell"]()
    assert rig.screen.asked == []


def test_cancel_or_an_empty_request_does_nothing(rig):
    rig.focus()
    _tell(rig, "   ")
    rig.clock.advance(0)
    assert rewrites(rig) == [] and rig.sel.reads == []


def test_a_late_answer_from_an_older_entry_is_dropped(rig):
    rig.focus()
    rig.f.actions["tell"]()
    old = rig.screen.asked[-1][1]
    rig.f.actions["tell"]()
    old("explain", True)
    assert rewrites(rig) == []
