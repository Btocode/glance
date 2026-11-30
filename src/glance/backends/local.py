"""Local AI: a model running on this computer, through Ollama or any OpenAI-compatible local
server (LM Studio, llama.cpp's server, ...). No key, no account; the text never leaves the
machine, so the server's URL must be a loopback one (`localhost`, 127.0.0.1, ::1).

The server is found by asking Ollama (`GET /api/tags`, its installed models) at
http://localhost:11434, then LM Studio (`GET /v1/models`) at http://localhost:1234, or the
one `[backend] local_url` names. Requests go to the server's OpenAI-compatible
`/v1/chat/completions` (the api backend's plumbing, keyless). The model is
`[backend.models] local`, else one picked from the installed ones (PREFERRED first).

Images (Glance Shot's Explain / Ask) go only to a model the server says takes them: Ollama's
`/api/show` capabilities, LM Studio's `type: vlm`. Anything else reports no vision.

Local models are slow to load: the first call after a while gets LOAD_TIMEOUT_S, later ones
at least MIN_TIMEOUT_S; a field getting the focus asks Ollama to load the model (a request
with the model's name and no prompt: nothing of the text). Text is never logged.
"""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from glance.backends.api import KEEPALIVE_S, ApiBackend, is_loopback_url
from glance.backends.base import NO_VISION, BackendError, Health
from glance.backends.keystore import NoKeyStore
from glance.log import log_event

OLLAMA_ROOT = "http://localhost:11434"
LMSTUDIO_ROOT = "http://localhost:1234"
SUGGESTED_MODEL = "llama3.2"
PULL_HINT = f"ollama pull {SUGGESTED_MODEL}"
# The default among the installed models, by family, first match wins (else the first
# installed). Small instruct models that answer JSON well; reasoning models (their thinking
# can crowd out the JSON) are left to an explicit `glance backend model local ...`.
PREFERRED = ("llama3.2", "llama3.1", "gemma3", "qwen2.5", "mistral", "phi4", "phi3", "llama3")
PROBE_TIMEOUT_S = 2.0  # a server on this computer answers at once, or is not running
PROBE_TTL_S = 60.0  # how long a found server (and its model list) is trusted
LOAD_TIMEOUT_S = 120.0  # the first call loads the model into memory: tens of seconds
MIN_TIMEOUT_S = 30.0  # a loaded model on a CPU still writes a whole analysis slowly
WARM_FOR_S = 240.0  # Ollama unloads an idle model after 5 minutes (its default keep_alive)
KEEP_ALIVE = "10m"  # asked for by the focus-time load
PREPARE_EVERY_S = 30.0
NOT_RUNNING = "not running: start Ollama (`ollama serve`) or LM Studio's local server"
REMOTE_URL = "backend.local_url must point at this computer (localhost)"


NO_LOCAL_ENV = "GLANCE_NO_LOCAL_AI"  # "1": never ask a local server (tests, sandboxes)


def _refuse(req: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"{NO_LOCAL_ENV}=1", request=req)


def default_client() -> httpx.Client:
    """The connection pool a LocalBackend gets when none is given. With GLANCE_NO_LOCAL_AI=1
    nothing is ever sent: every server looks not running."""
    if os.environ.get(NO_LOCAL_ENV) == "1":
        return httpx.Client(transport=httpx.MockTransport(_refuse))
    return httpx.Client(limits=httpx.Limits(keepalive_expiry=KEEPALIVE_S))


@dataclass(frozen=True)
class LocalServer:
    kind: str  # "ollama" | "openai" (LM Studio, llama.cpp server, ...)
    root: str  # e.g. http://localhost:11434
    models: tuple[str, ...]  # chat models, embedding models left out
    vision_models: frozenset[str] = field(default_factory=frozenset)  # known to take images

    @property
    def base(self) -> str:
        """The OpenAI-compatible base URL."""
        return self.root + "/v1"

    @property
    def label(self) -> str:
        where = urlsplit(self.root).netloc
        if self.kind == "ollama":
            return f"Ollama at {where}"
        return ("LM Studio" if self.root == LMSTUDIO_ROOT else "local server") + f" at {where}"


def candidates(url: str) -> list[tuple[str, str]]:
    """(kind, root) pairs to try, in order: the configured URL (as Ollama, then as an
    OpenAI-compatible server), else Ollama's and LM Studio's default addresses."""
    if not url.strip():
        return [("ollama", OLLAMA_ROOT), ("openai", LMSTUDIO_ROOT)]
    u = url.strip().rstrip("/")
    root = u.removesuffix("/v1")
    return [("ollama", root), ("openai", root)]


def _chat(name: str) -> bool:
    return "embed" not in name.casefold()


def _get_json(client: httpx.Client, url: str) -> object:
    resp = client.get(url, timeout=httpx.Timeout(PROBE_TIMEOUT_S))
    if resp.status_code != 200:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def probe_ollama(client: httpx.Client, root: str) -> LocalServer | None:
    try:
        data = _get_json(client, root + "/api/tags")
    except httpx.HTTPError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return None
    names = [m.get("name") or m.get("model") for m in data["models"] if isinstance(m, dict)]
    return LocalServer("ollama", root, tuple(n for n in names if isinstance(n, str) and _chat(n)))


def probe_openai(client: httpx.Client, root: str) -> LocalServer | None:
    try:
        data = _get_json(client, root + "/v1/models")
    except httpx.HTTPError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return None
    ids = [m.get("id") for m in data["data"] if isinstance(m, dict)]
    types: dict[str, str] = {}
    try:  # LM Studio's own REST API says which models read images (type "vlm")
        rich = _get_json(client, root + "/api/v0/models")
    except httpx.HTTPError:
        rich = None
    if isinstance(rich, dict) and isinstance(rich.get("data"), list):
        types = {m["id"]: str(m.get("type", "")) for m in rich["data"]
                 if isinstance(m, dict) and isinstance(m.get("id"), str)}
    models = tuple(i for i in ids if isinstance(i, str) and _chat(i)
                   and types.get(i) != "embeddings")
    return LocalServer("openai", root, models,
                       frozenset(i for i in models if types.get(i) == "vlm"))


def probe(client: httpx.Client, url: str = "") -> LocalServer | None:
    """The first local server that answers, or None (none running, or `url` is remote)."""
    if url.strip() and not is_loopback_url(url.strip()):
        return None
    for kind, root in candidates(url):
        found = (probe_ollama if kind == "ollama" else probe_openai)(client, root)
        if found is not None:
            return found
    return None


def _family(name: str) -> str:
    return name.rsplit("/", 1)[-1].split(":", 1)[0].casefold()


def pick_model(models: tuple[str, ...]) -> str:
    """The default among the installed models: the first PREFERRED family installed, else
    the first one listed (Ollama lists the most recently pulled first)."""
    for fam in PREFERRED:
        for m in models:
            if _family(m) == fam:
                return m
    return models[0] if models else ""


def match_model(asked: str, models: tuple[str, ...]) -> str | None:
    """The installed name `asked` means (Ollama's `llama3.2` is `llama3.2:latest`)."""
    if asked in models:
        return asked
    if ":" not in asked and f"{asked}:latest" in models:
        return f"{asked}:latest"
    folded = {m.casefold(): m for m in models}
    return folded.get(asked.casefold())


def ollama_vision(client: httpx.Client, root: str, model: str) -> bool:
    """Does Ollama say `model` takes images? Its `capabilities` (Ollama 0.6+), else the
    signs older versions give (a vision projector, a clip/mllama family)."""
    try:
        resp = client.post(root + "/api/show", json={"model": model, "name": model},
                           timeout=httpx.Timeout(PROBE_TIMEOUT_S))
        data = resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    caps = data.get("capabilities")
    if isinstance(caps, list):
        return "vision" in caps
    details = data.get("details")
    families = details.get("families") if isinstance(details, dict) else None
    fams = {str(f).casefold() for f in families} if isinstance(families, list) else set()
    return bool(data.get("projector_info")) or bool(fams & {"clip", "mllama"})


class LocalBackend(ApiBackend):
    name = "local"

    def __init__(self, url: str = "", model: str = "",
                 client: httpx.Client | None = None) -> None:
        super().__init__(NoKeyStore(), "openai", "", OLLAMA_ROOT + "/v1",
                         client or default_client())
        self._url = url or ""
        self._asked = model or ""
        self.model = ""
        self._server: LocalServer | None = None
        self._probed_at: float | None = None
        self._vision: dict[str, bool] = {}  # model -> takes images
        self._warm_at: float | None = None
        self._warming: threading.Thread | None = None
        self._state = threading.Lock()

    # -- settings ----------------------------------------------------------------------

    def set_model(self, model: str) -> None:
        """`[backend.models] local`; "" picks one of the installed models."""
        if model != self._asked:
            self._asked = model
            self._warm_at = None

    def set_url(self, url: str | None) -> bool:
        """`[backend] local_url` ("" finds Ollama or LM Studio). True when it changed."""
        url = url or ""
        if url == self._url:
            return False
        with self._state:
            self._url, self._server, self._probed_at, self._warm_at = url, None, None, None
        return True

    def keyless(self) -> bool:
        return is_loopback_url(self._base)

    # -- the server and its model --------------------------------------------------------

    def server(self, refresh: bool = False) -> LocalServer | None:
        """The local server, found again when older than PROBE_TTL_S (or `refresh`). None
        is never kept: a server not running is refused at once, so it is asked each time."""
        now = time.monotonic()
        with self._state:
            fresh = (self._server is not None and self._probed_at is not None
                     and now - self._probed_at < PROBE_TTL_S)
            if fresh and not refresh:
                return self._server
        found = probe(self._client, self._url)
        with self._state:
            if found is None or self._server is None or found.root != self._server.root:
                self._warm_at = None
            self._server, self._probed_at = found, time.monotonic()
        return found

    def _chosen(self, server: LocalServer) -> str | None:
        if self._asked:
            return match_model(self._asked, server.models)
        return pick_model(server.models) or None

    def _ensure(self) -> None:
        """Point the request plumbing at the server and model, or say why not."""
        if self._url.strip() and not is_loopback_url(self._url.strip()):
            raise BackendError("unavailable", "local_url is not on this computer")
        server = self.server()
        if server is None:
            raise BackendError("unavailable", "local server not running")
        model = self._chosen(server)
        if model is None:
            raise BackendError("unavailable", "local model not installed")
        self.configure("openai", model, server.base)
        self.model = model

    @property
    def vision(self) -> bool:  # type: ignore[override]
        """The chosen model takes images (as last checked by `health`)."""
        return bool(self.model) and self._vision.get(self.model, False)

    def _check_vision(self, server: LocalServer, model: str) -> bool:
        if model not in self._vision:
            if server.kind == "ollama":
                self._vision[model] = ollama_vision(self._client, server.root, model)
            else:
                self._vision[model] = model in server.vision_models
        return self._vision[model]

    def health(self) -> Health:
        if self._url.strip() and not is_loopback_url(self._url.strip()):
            return Health(False, None, REMOTE_URL)
        server = self.server(refresh=True)
        if server is None:
            self.model = ""
            return Health(False, None, NOT_RUNNING)
        if not server.models:
            hint = PULL_HINT if server.kind == "ollama" else "load a model in the server"
            return Health(True, False, f"no models: {hint}")
        model = self._chosen(server)
        if model is None:
            pull = f"ollama pull {self._asked}" if server.kind == "ollama" else "load it"
            return Health(True, False, f"model {self._asked} is not installed: {pull}")
        self.configure("openai", model, server.base)
        self.model = model
        sees = self._check_vision(server, model)
        auto = "" if self._asked else " (picked from the installed models)"
        return Health(True, True, f"ready: {server.label}, model {model}{auto}; "
                      + ("reads images" if sees else "text only"))

    # -- timeouts and the model load -------------------------------------------------------

    def _cold(self) -> bool:
        warm = self._warm_at
        return warm is None or time.monotonic() - warm > WARM_FOR_S

    def call_timeout(self, timeout_s: float) -> float:
        """A local model may first have to load (LOAD_TIMEOUT_S), and then writes at the
        speed of this computer (at least MIN_TIMEOUT_S)."""
        return max(timeout_s, LOAD_TIMEOUT_S if self._cold() else MIN_TIMEOUT_S)

    def _open(self, body: dict, timeout_s: float) -> httpx.Response:
        try:
            resp = super()._open(body, self.call_timeout(timeout_s))
        except BackendError as e:
            if e.kind == "unavailable":
                with self._state:  # stopped, or switched servers: look again next call
                    self._probed_at = None
            raise
        self._warm_at = time.monotonic()
        return resp

    def _run_json(self, system: str, user: str, schema: dict, timeout_s: float) -> dict:
        self._ensure()
        return super()._run_json(system, user, schema, timeout_s)

    def _stream_content(self, system: str, content: str | list[dict],
                        timeout_s: float) -> Iterator[str]:
        self._ensure()
        yield from super()._stream_content(system, content, timeout_s)

    def see(self, png: bytes, system: str, user: str) -> Iterator[str]:
        if not self.vision:
            raise BackendError("unavailable", NO_VISION)
        yield from super().see(png, system, user)

    def vision_key(self) -> str:
        return f"local:{self.model}"

    def vision_label(self) -> str:
        return f"the local model {self.model} (on this computer)"

    def prepare(self, _ctx: object = None) -> None:
        """A field got the focus: have Ollama load the model now, in the background, so the
        first check does not wait for it. The request names the model only (no prompt)."""
        now = time.monotonic()
        with self._state:
            if self._prepared_at is not None and now - self._prepared_at < PREPARE_EVERY_S:
                return
            if self._warming is not None and self._warming.is_alive():
                return
            self._prepared_at = now
            self._warming = threading.Thread(target=self.warm_up, name="local-warm",
                                             daemon=True)
            self._warming.start()

    def warm_up(self) -> bool:
        """Load the chosen model into memory (Ollama only). True when it is loaded."""
        try:
            self._ensure()
        except BackendError:
            return False
        server = self._server
        if server is None or server.kind != "ollama" or not self._cold():
            return False
        try:
            resp = self._client.post(server.root + "/api/generate",
                                     json={"model": self.model, "keep_alive": KEEP_ALIVE},
                                     timeout=httpx.Timeout(LOAD_TIMEOUT_S))
        except httpx.HTTPError as e:
            log_event("local_warm_failed", kind=type(e).__name__)
            return False
        if resp.status_code != 200:
            log_event("local_warm_failed", status=resp.status_code)
            return False
        self._warm_at = time.monotonic()
        return True
