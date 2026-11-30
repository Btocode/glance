"""The local backend (Ollama / LM Studio) and the api backend's keyless localhost mode.

Every request goes to an httpx.MockTransport: no test ever reaches a real server."""
import base64
import json

import httpx
import pytest

from glance.backends import local
from glance.backends.api import ApiBackend, is_loopback_url
from glance.backends.base import NO_VISION, BackendError, Ctx
from glance.backends.keystore import MemoryKeyStore
from glance.backends.local import (
    LMSTUDIO_ROOT,
    LOAD_TIMEOUT_S,
    MIN_TIMEOUT_S,
    OLLAMA_ROOT,
    LocalBackend,
    candidates,
    match_model,
    pick_model,
    probe,
)
from glance.backends.prompts import TEST_SENTENCE

CTX = Ctx(profile="friend", target_tone="casual", strictness="normal", app_label="Chat")
ANALYSIS = {"tone": "casual", "mismatch": False, "reason": None, "flags": [],
            "issues": [{"quote": "Teh", "occurrence": 1, "message": "typo",
                        "replacement": "The", "kind": "grammar"}]}


def sse(*events: dict) -> bytes:
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) \
        + b"data: [DONE]\n\n"


class FakeOllama:
    """Ollama's HTTP API as far as Glance uses it; records every request."""

    def __init__(self, models=("llama3.2:latest",), vision=(), capabilities=True,
                 running=True):
        self.models, self.vision, self.capabilities = list(models), set(vision), capabilities
        self.running = running
        self.requests: list[httpx.Request] = []
        self.chat_bodies: list[dict] = []
        self.timeouts: list[dict] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        self.timeouts.append(req.extensions.get("timeout", {}))
        if not self.running or req.url.port != 11434:
            raise httpx.ConnectError("refused", request=req)
        path = req.url.path
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": m, "model": m, "details": {"family": "llama"}} for m in self.models]})
        if path == "/api/show":
            name = json.loads(req.content)["model"]
            if self.capabilities:
                caps = ["completion"] + (["vision"] if name in self.vision else [])
                return httpx.Response(200, json={"capabilities": caps})
            fams = ["mllama"] if name in self.vision else ["llama"]
            return httpx.Response(200, json={"details": {"families": fams}})
        if path == "/api/generate":
            self.chat_bodies.append(json.loads(req.content))
            return httpx.Response(200, json={"done": True})
        if path == "/v1/chat/completions":
            body = json.loads(req.content)
            self.chat_bodies.append(body)
            if body.get("stream"):
                return httpx.Response(200, content=sse(
                    {"choices": [{"delta": {"content": "Hi"}}]},
                    {"choices": [{"delta": {"content": " there"}}]}))
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(ANALYSIS)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
        return httpx.Response(404)


def make(handler, url="", model="") -> LocalBackend:
    return LocalBackend(url, model, client=httpx.Client(transport=httpx.MockTransport(handler)))


# -- finding the server ---------------------------------------------------------------------


def test_candidates_default_and_configured():
    assert candidates("") == [("ollama", OLLAMA_ROOT), ("openai", LMSTUDIO_ROOT)]
    assert candidates("http://localhost:8080/v1/") == [
        ("ollama", "http://localhost:8080"), ("openai", "http://localhost:8080")]
    assert candidates("http://127.0.0.1:11434") == [
        ("ollama", "http://127.0.0.1:11434"), ("openai", "http://127.0.0.1:11434")]


def test_probe_finds_ollama_and_leaves_out_embedding_models():
    fake = FakeOllama(models=("qwen2.5:7b", "nomic-embed-text:latest", "llama3.2:latest"))
    server = probe(httpx.Client(transport=httpx.MockTransport(fake)))
    assert server.kind == "ollama" and server.root == OLLAMA_ROOT
    assert server.base == "http://localhost:11434/v1"
    assert server.models == ("qwen2.5:7b", "llama3.2:latest")
    assert server.label == "Ollama at localhost:11434"


def test_probe_falls_back_to_lm_studio_with_its_model_types():
    def handler(req):
        if req.url.port == 11434:
            raise httpx.ConnectError("refused", request=req)
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [
                {"id": "qwen2-vl-2b"}, {"id": "llama-3.2-3b"}, {"id": "text-embedding-x"}]})
        if req.url.path == "/api/v0/models":
            return httpx.Response(200, json={"data": [
                {"id": "qwen2-vl-2b", "type": "vlm"}, {"id": "llama-3.2-3b", "type": "llm"},
                {"id": "text-embedding-x", "type": "embeddings"}]})
        return httpx.Response(404)

    server = probe(httpx.Client(transport=httpx.MockTransport(handler)))
    assert server.kind == "openai" and server.root == LMSTUDIO_ROOT
    assert server.models == ("qwen2-vl-2b", "llama-3.2-3b")
    assert server.vision_models == frozenset({"qwen2-vl-2b"})
    assert server.label == "LM Studio at localhost:1234"


def test_probe_none_running():
    fake = FakeOllama(running=False)
    assert probe(httpx.Client(transport=httpx.MockTransport(fake))) is None


def test_probe_refuses_a_remote_url_without_asking_it():
    fake = FakeOllama()
    assert probe(httpx.Client(transport=httpx.MockTransport(fake)),
                 "http://192.168.1.20:11434") is None
    assert fake.requests == []


@pytest.mark.parametrize("url,ok", [
    ("http://localhost:11434/v1", True), ("http://127.0.0.1:1234/v1", True),
    ("http://[::1]:8080/v1", True), ("http://127.1.2.3/v1", True),
    ("https://api.openai.com/v1", False), ("http://192.168.1.2:11434", False),
    ("http://localhost.evil.com/v1", False), ("", False)])
def test_is_loopback_url(url, ok):
    assert is_loopback_url(url) is ok


def test_pick_model_prefers_known_families_else_the_first():
    assert pick_model(("deepseek-r1:8b", "qwen2.5:7b", "llama3.2:1b")) == "llama3.2:1b"
    assert pick_model(("deepseek-r1:8b", "hf.co/x/gemma3:Q4")) == "hf.co/x/gemma3:Q4"
    assert pick_model(("deepseek-r1:8b", "codestral")) == "deepseek-r1:8b"
    assert pick_model(()) == ""


def test_match_model_accepts_ollamas_latest_tag():
    models = ("llama3.2:latest", "Qwen2.5:7b")
    assert match_model("llama3.2", models) == "llama3.2:latest"
    assert match_model("llama3.2:latest", models) == "llama3.2:latest"
    assert match_model("qwen2.5:7b", models) == "Qwen2.5:7b"
    assert match_model("mistral", models) is None


# -- health: ready / not running / no models -------------------------------------------------


def test_health_ready_picks_a_default_model():
    fake = FakeOllama(models=("phi3:mini", "llama3.2:latest"))
    b = make(fake)
    h = b.health()
    assert h.installed is True and h.signed_in is True
    assert "Ollama at localhost:11434" in h.detail and "llama3.2:latest" in h.detail
    assert "picked from the installed models" in h.detail and "text only" in h.detail
    assert b.model == "llama3.2:latest" and b.vision is False


def test_health_not_running_is_not_installed():
    h = make(FakeOllama(running=False)).health()
    assert h.installed is False and "not running" in h.detail and "ollama serve" in h.detail


def test_health_no_models_is_signed_out():
    h = make(FakeOllama(models=())).health()
    assert h.installed is True and h.signed_in is False
    assert h.detail == "no models: ollama pull llama3.2"


def test_health_chosen_model_not_installed():
    h = make(FakeOllama(), model="mistral").health()
    assert h.signed_in is False and "ollama pull mistral" in h.detail


def test_health_remote_url_refused():
    fake = FakeOllama()
    h = make(fake, url="http://10.0.0.5:11434").health()
    assert h.installed is False and "this computer" in h.detail and fake.requests == []


def test_set_model_follows_the_config():
    fake = FakeOllama(models=("llama3.2:latest", "qwen2.5:7b"))
    b = make(fake)
    b.set_model("qwen2.5:7b")
    assert b.health().signed_in is True and b.model == "qwen2.5:7b"
    b.set_model("")
    b.health()
    assert b.model == "llama3.2:latest"


# -- calls: keyless, the chosen model, OpenAI-compatible -------------------------------------


def test_analyze_goes_to_ollamas_openai_endpoint_without_a_key():
    fake = FakeOllama()
    b = make(fake)
    a = b.analyze(TEST_SENTENCE, CTX)
    assert a.issues[0].quote == "Teh"
    chat = [r for r in fake.requests if r.url.path == "/v1/chat/completions"]
    assert str(chat[0].url) == "http://localhost:11434/v1/chat/completions"
    assert "authorization" not in chat[0].headers
    assert fake.chat_bodies[0]["model"] == "llama3.2:latest"
    assert b.take_usage().input_tokens == 10


def test_rewrite_streams():
    b = make(FakeOllama(), model="llama3.2")
    assert list(b.rewrite("hello", "shorter", CTX)) == ["Hi", " there"]


def test_not_running_call_is_unavailable():
    with pytest.raises(BackendError) as e:
        make(FakeOllama(running=False)).analyze("hi", CTX)
    assert e.value.kind == "unavailable"


def test_server_that_stopped_is_looked_for_again():
    fake = FakeOllama()
    b = make(fake)
    b.analyze("hi", CTX)
    fake.running = False
    with pytest.raises(BackendError):
        b.analyze("hi", CTX)
    fake.running = True
    tags_before = sum(r.url.path == "/api/tags" for r in fake.requests)
    b.analyze("hi", CTX)
    assert sum(r.url.path == "/api/tags" for r in fake.requests) == tags_before + 1


def test_text_is_never_logged(monkeypatch, capsys):
    logged = []
    monkeypatch.setattr(local, "log_event", lambda ev, **f: logged.append((ev, f)))
    monkeypatch.setattr("glance.backends.api.log_event", lambda ev, **f: logged.append((ev, f)))

    def handler(req):
        if req.url.path == "/v1/chat/completions":
            return httpx.Response(500, json={"error": "secret draft text"})
        return FakeOllama()(req)

    with pytest.raises(BackendError):
        make(handler).analyze("secret draft text", CTX)
    assert "secret draft text" not in repr(logged) + capsys.readouterr().out


# -- timeouts ----------------------------------------------------------------------------


def test_first_call_gets_the_load_timeout_then_the_minimum():
    fake = FakeOllama()
    b = make(fake)
    b.analyze("hi", CTX)
    b.analyze("hi again", CTX)
    chats = [t for r, t in zip(fake.requests, fake.timeouts)
             if r.url.path == "/v1/chat/completions"]
    assert chats[0]["read"] == LOAD_TIMEOUT_S  # the model was not loaded yet
    assert chats[1]["read"] == MIN_TIMEOUT_S  # 8 s analyze budget raised for a local model
    probes = [t for r, t in zip(fake.requests, fake.timeouts) if r.url.path == "/api/tags"]
    assert probes[0]["connect"] <= 2.0


def test_call_timeout_never_shortens_a_longer_one():
    b = make(FakeOllama())
    b._warm_at = __import__("time").monotonic()
    assert b.call_timeout(60.0) == 60.0
    assert b.call_timeout(8.0) == MIN_TIMEOUT_S


def test_warm_up_loads_the_model_without_any_text():
    fake = FakeOllama()
    b = make(fake)
    assert b.warm_up() is True
    gen = [r for r in fake.requests if r.url.path == "/api/generate"]
    assert len(gen) == 1 and set(json.loads(gen[0].content)) == {"model", "keep_alive"}
    assert b.warm_up() is False  # already loaded: nothing sent
    assert b.call_timeout(8.0) == MIN_TIMEOUT_S


def test_prepare_runs_in_the_background_and_at_most_every_30_s():
    fake = FakeOllama()
    b = make(fake)
    b.prepare(None)
    b._warming.join(5)
    b.prepare(None)
    assert sum(r.url.path == "/api/generate" for r in fake.requests) == 1


# -- vision -------------------------------------------------------------------------------


def test_vision_only_for_a_model_ollama_says_reads_images():
    fake = FakeOllama(models=("llama3.2-vision:latest",), vision={"llama3.2-vision:latest"})
    b = make(fake)
    assert "reads images" in b.health().detail and b.vision is True
    out = list(b.see(b"\x89PNG", "system", "what is this?"))
    assert out == ["Hi", " there"]
    content = fake.chat_bodies[-1]["messages"][1]["content"]
    assert content[1]["image_url"]["url"] == \
        "data:image/png;base64," + base64.b64encode(b"\x89PNG").decode()
    assert b.vision_key() == "local:llama3.2-vision:latest"
    assert "on this computer" in b.vision_label()


def test_vision_from_an_older_ollamas_families():
    fake = FakeOllama(models=("llava:latest",), vision={"llava:latest"}, capabilities=False)
    b = make(fake)
    b.health()
    assert b.vision is True


def test_text_only_model_reports_no_vision_cleanly():
    fake = FakeOllama()
    b = make(fake)
    b.health()
    assert b.vision is False
    with pytest.raises(BackendError) as e:
        list(b.see(b"png", "s", "u"))
    assert e.value.kind == "unavailable" and e.value.detail == NO_VISION
    assert not any(r.url.path == "/v1/chat/completions" for r in fake.requests)


def test_supervisor_offers_images_only_to_a_vision_model(tmp_path):
    from glance.backends.budget import Budget
    from glance.backends.supervisor import BackendSupervisor
    from glance.config import BackendCfg
    from tests.fakes import FakeClock

    cfg = BackendCfg(choice="local")
    budget = Budget(FakeClock(), lambda: cfg, tmp_path / "usage.json")
    for vision, expect in ((set(), None), ({"llama3.2:latest"}, "local")):
        b = make(FakeOllama(vision=vision))
        sup = BackendSupervisor({"local": b}, lambda: cfg, budget, FakeClock(),
                                lambda: False, lambda s: None)
        sup.healths(True)
        found = sup.vision_backend()
        assert (found[0] if found else None) == expect


# -- the api backend's keyless mode ----------------------------------------------------------


def _api(handler, base_url, key=None):
    keys = MemoryKeyStore()
    if key:
        keys.set("openai", key)
    return ApiBackend(keys, "openai", "llama3.2", base_url,
                      client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_api_backend_needs_no_key_for_a_localhost_server():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(ANALYSIS)}}]})

    be = _api(handler, "http://localhost:11434/v1")
    assert be.health().signed_in is True
    assert be.analyze(TEST_SENTENCE, CTX).tone == "casual"
    assert "authorization" not in seen[0].headers


def test_api_backend_still_needs_a_key_for_a_remote_server():
    seen = []
    be = _api(lambda r: seen.append(r) or httpx.Response(200), "https://llm.example/v1")
    assert be.health().signed_in is False
    with pytest.raises(BackendError) as e:
        be.analyze("hi", CTX)
    assert e.value.kind == "auth" and seen == []


def test_api_backend_anthropic_is_never_keyless():
    be = ApiBackend(MemoryKeyStore(), "anthropic", "", "http://localhost:9999")
    assert be.keyless() is False and be.health().signed_in is False


def test_api_backend_sends_a_stored_key_to_localhost_too():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(ANALYSIS)}}]})

    _api(handler, "http://127.0.0.1:1234/v1", key="lm-key").analyze("hi", CTX)
    assert seen[0].headers["authorization"] == "Bearer lm-key"


# -- the rows, the CLI and the doctor ------------------------------------------------------


def test_local_row_states_and_note():
    from glance.backends.base import Health
    from glance.ui.onboarding_model import STORAGE_NOTES, build_rows, model_text

    def row(h):
        return next(r for r in build_rows({"local": h}, "local") if r.name == "local")

    assert row(Health(True, True, "ready")).state_text == "Ready"
    assert row(Health(False, None, "not running")).state_text == "Not running"
    assert row(Health(True, False, "no models")).state_text == "No models"
    assert row(Health(True, True, "")).title == "Local (Ollama)"
    assert STORAGE_NOTES["local"] == "Runs on this computer; your text never leaves it."
    assert model_text("", "local").startswith("auto")


def test_settings_status_words_for_local():
    from glance.ui.settings_model import MODEL_BACKENDS, backend_status

    assert backend_status({"installed": False}, "local") == "Not running"
    assert backend_status({"installed": True, "signed_in": False}, "local") == "No models"
    assert backend_status({"installed": True, "signed_in": True}, "local") == "Ready"
    assert backend_status({"installed": False}) == "Not installed"
    assert "local" in MODEL_BACKENDS


def test_cli_ollama_is_an_alias_for_local(monkeypatch, capsys):
    from glance import cli

    sent = []

    def ask(msg_type, payload, timeout_s=3.0):
        sent.append((msg_type, payload))
        return {"ok": True, "name": payload["name"],
                "detail": "ready: Ollama at localhost:11434, model llama3.2:latest"}, 0

    monkeypatch.setattr(cli, "_ask", ask)
    assert cli.main(["backend", "use", "ollama"]) == 0
    assert sent == [("backend_use", {"name": "local"})]
    out = capsys.readouterr().out
    assert "using local" in out and "llama3.2:latest" in out


def test_cli_local_not_ready_says_how(monkeypatch, capsys):
    from glance import cli

    monkeypatch.setattr(cli, "_ask", lambda t, p, timeout_s=3.0: (
        {"ok": False, "error": "not_ready", "name": "local", "detail": "no models: x"}, 1))
    assert cli.main(["backend", "use", "local"]) == 2
    err = capsys.readouterr().err
    assert "no models" in err and "ollama pull llama3.2" in err


def test_cli_model_local(monkeypatch, capsys):
    from glance import cli

    sent = []
    monkeypatch.setattr(cli, "_ask", lambda t, p, timeout_s=3.0: (
        sent.append((t, p)) or {"ok": True, "model": p["model"] or "", "default": False}, 0))
    assert cli.main(["backend", "model", "ollama", "qwen2.5:7b"]) == 0
    assert sent == [("backend_model", {"name": "local", "model": "qwen2.5:7b"})]
    assert "local model: qwen2.5:7b" in capsys.readouterr().out


def test_backend_model_writes_the_local_model(tmp_path):
    from glance.config import load_config
    from glance.daemon.backend_ctl import BackendControl

    path = tmp_path / "config.toml"
    ctl = BackendControl(None, None, MemoryKeyStore(), lambda: None, None,
                         lambda work, done: done(work()), config_path=path)
    got = []
    ctl.handle("backend_model", {"name": "local", "model": "llama3.2"}, got.append)
    assert got == [{"ok": True, "name": "local", "model": "llama3.2", "default": False}]
    assert load_config(path).backend.models["local"] == "llama3.2"


def test_config_local_url(tmp_path):
    from glance.config import load_config

    p = tmp_path / "c.toml"
    p.write_text('[backend]\nchoice = "local"\nlocal_url = "http://localhost:8080/v1"\n')
    cfg = load_config(p).backend
    assert cfg.choice == "local" and cfg.local_url == "http://localhost:8080/v1"


def test_configure_api_hands_local_url_to_local_instances():
    from glance.config import BackendCfg
    from glance.daemon.wiring import configure_api

    main, spec = make(FakeOllama()), make(FakeOllama())
    cfg = BackendCfg(local_url="http://localhost:8080/v1")
    assert configure_api(({"local": main}, {"local": spec}), cfg) is True
    assert main._url == spec._url == "http://localhost:8080/v1"
    assert configure_api(({"local": main}, {"local": spec}), cfg) is False


def test_real_backends_include_local_and_never_reach_a_real_server():
    from glance.config import BackendCfg
    from glance.daemon.main import real_backends

    out = real_backends(BackendCfg(), MemoryKeyStore())
    assert isinstance(out["local"], LocalBackend)
    assert out["local"].health().installed is False  # conftest: no real server is asked


def _doctor_env(home, choice, health):
    from glance.doctor.checks import DoctorEnv

    cfg = home / ".config/glance/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f'[backend]\nchoice = "{choice}"\n')
    return DoctorEnv(home=home, environ={}, run=lambda a, timeout=None: (0, ""),
                     procs=list, ctl=lambda t, p: None, which=lambda n: None,
                     healths=dict, local_health=lambda path: health)


def test_doctor_local_check(tmp_path):
    from glance.backends.base import Health
    from glance.doctor.checks import LocalAi

    asked = []

    def never(path):
        asked.append(path)
        raise AssertionError("not asked when local is not in use")

    env = _doctor_env(tmp_path, "claude", None)
    env.local_health = never
    r = LocalAi().run(env)
    assert r.status == "ok" and "not in use" in r.detail and asked == []
    r = LocalAi().run(_doctor_env(tmp_path, "local", Health(True, True, "ready: Ollama")))
    assert r.status == "ok" and r.detail == "ready: Ollama"
    r = LocalAi().run(_doctor_env(tmp_path, "local", Health(False, None, "not running")))
    assert r.status == "warn" and "ollama" in r.hint.casefold()
    r = LocalAi().run(_doctor_env(tmp_path, "local", Health(True, False, "no models")))
    assert r.status == "warn" and "ollama pull llama3.2" in r.hint


def test_a_server_started_later_is_found_on_the_next_call():
    fake = FakeOllama(running=False)
    b = make(fake)
    with pytest.raises(BackendError):
        b.analyze("hi", CTX)
    fake.running = True
    assert b.analyze("hi", CTX).tone == "casual"
