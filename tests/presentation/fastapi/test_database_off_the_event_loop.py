"""The key check and each /v1 route use the database only in threads, never on the event loop (ADR 0127).

The routers, the key middleware and the SQLite database are real. Only the upstreams are fakes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import httpx
import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute

import app as router_app
from fakes import FakeLLMGateway, FakeRequestLogger, FakeWebFetch, FakeWebSearch
from live_fakes import AUDIO_OFFER, LIVE_KEY_ENV, FakeOpenAILive
from src.application.database_threads import DATABASE_THREADS, in_database_thread, wait_for_stores
from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.key_check_use_case import KeyCheckUseCase
from src.application.use_cases.live_use_case import LiveUseCase
from src.infrastructure.config import LiveSettings, ProviderSettings
from src.infrastructure.gateways.openai_live import OpenAILiveGateway
from src.presentation.fastapi.routers.key_check_router import create_key_check_router
from src.presentation.fastapi.routers.live_router import create_live_router
from voice_conversation_fakes import VoiceWorld, wait_for

CREDENTIAL = "partner-credential-0123456789abcdef"
VCR_AUTO = "vcr-auto"
NOT_ON_A_SHELF = "openai@not-on-a-shelf"
# The Model ID of each shelf.
TEXT = "openrouter@vendor/text"
DECISION = "openrouter@vendor/decision"
IMAGE = "openrouter@vendor/image"
EMBEDDINGS = "openrouter@vendor/embeddings"
SPEECH = "openrouter@vendor/speech"
RECORDINGS = "openai@gpt-transcribe"
LIVE = "openai@gpt-live-1.2"
CONVERSATION = "openai@gpt-realtime-2.1"
CAPTIONS = "openai@gpt-live-transcribe"
TRANSLATION = "openai@gpt-realtime-translate"
SHELVES = {
    DECISION: "decisionShelf",
    IMAGE: "imageShelf",
    EMBEDDINGS: "embeddingsShelf",
    SPEECH: "speechShelf",
    RECORDINGS: "speechTranscriptionShelf",
    LIVE: "liveShelf",
    CONVERSATION: "realtimeShelf",
    CAPTIONS: "realtimeTranscriptionShelf",
    TRANSLATION: "realtimeTranslationShelf",
}
MESSAGES = [{"role": "user", "content": "hello"}]


def _document() -> list[dict]:
    """One model on each shelf, and Auto Tiers, so that `vcr-auto` asks the selector too."""
    return [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [
                {"id": TEXT, "name": "Text", "autoTier": "t-one"},
                *({"id": model_id, "name": model_id, flag: True} for model_id, flag in SHELVES.items()),
            ],
            "autoTiers": [
                {"id": "t-one", "name": "輕量", "description": "小問題"},
                {"id": "t-two", "name": "困難", "description": "大問題"},
            ],
            "selectorShelf": [DECISION],
        }
    ]


class World(VoiceWorld):
    """One sitting with every shelf, and all the routers of these paths."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.fake = FakeLLMGateway()
        for name in ("resolve_realtime", "lease_realtime", "realtime_target_with_key_of"):
            setattr(self.fake, name, getattr(self.gateway, name))
        self.api = ApiUseCase(
            gateway=self.fake,
            api_key_repo=self.repo,
            logger=FakeRequestLogger(),
            web_search_backend=FakeWebSearch(),
            web_fetch_backend=FakeWebFetch(),
        )
        self.client = self.client_for(self.api)
        self.app = self.program.app
        openai = FakeOpenAILive()
        provider = ProviderSettings(
            name="openai",
            type="openai_compatible",
            base_url="https://api.openai.com/v1",
            live_api_key_env=LIVE_KEY_ENV,
        )
        live = LiveUseCase(
            self.api,
            self.repo,
            LiveSettings(monthly_minutes_per_user=60, monthly_minutes_site=600),
            OpenAILiveGateway(
                provider, identifier_secret="s", transport=openai.transport(), connect=openai.connect
            ),
        )
        self.app.include_router(create_live_router(live, self.api))
        tokens = {hashlib.sha256(CREDENTIAL.encode()).hexdigest(): "partner"}
        self.app.include_router(
            create_key_check_router(KeyCheckUseCase(self.repo), tokens, PerMinuteRateLimiter(1000))
        )
        self.teacher_sid = self.repo.create_router_sign_in(self.teacher["id"], "Chrome")[1].sign_in_id
        self.student_sid = self.repo.create_router_sign_in(self.student["id"], "Chrome")[1].sign_in_id
        self.set_choice("picked")
        self.repo.save_router_model_template(self.teacher["id"], _document())
        self.personal = self.repo.issue_long_lived_key(self.teacher["id"])

    def set_choice(self, choice: str) -> None:
        self.repo.update_class_session(
            self.klass["id"],
            self.session["id"],
            session_chat_language_models=_document(),
            classroom_model_choice=choice,
            web_search_enabled=True,
        )


class Caller:
    """One program: its key, and the way it names its models."""

    def __init__(self, world: World, key: str, model: str | None = None, *, refused: bool = False):
        self.world = world
        self.key = key
        self._model = model
        self.refused = refused

    def model(self, named: str) -> str:
        return self._model or named

    def _check(self, response: httpx.Response) -> httpx.Response:
        if not self.refused:
            assert response.status_code < 400, response.text
        return response

    def get(self, path: str) -> httpx.Response:
        return self._check(self.world.client.get(path, headers={"Authorization": f"Bearer {self.key}"}))

    def post(self, path: str, body: dict | None = None, **fields) -> httpx.Response:
        return self._check(
            self.world.client.post(path, json=body, headers={"Authorization": f"Bearer {self.key}"}, **fields)
        )

    def both_ways(self, path: str, body: dict) -> None:
        self.post(path, body)
        assert "server_error" not in self.post(path, {**body, "stream": True}).text


def _transcription(caller: Caller) -> None:
    for stream in ({}, {"stream": "true"}):
        reply = caller.world.client.post(
            "/v1/audio/transcriptions",
            data={"model": caller.model(RECORDINGS), **stream},
            files={"file": ("a.wav", b"RIFF", "audio/wav")},
            headers={"Authorization": f"Bearer {caller.key}"},
        )
        assert caller.refused or (reply.status_code == 200 and "server_error" not in reply.text), reply.text


def _live_start(caller: Caller) -> str:
    reply = caller.post("/v1/live/sessions", {"model": caller.model(LIVE), "sdp": AUDIO_OFFER})
    return "no-call" if caller.refused else reply.json()["call_id"]


def _live(action: str) -> Callable[[Caller], object]:
    return lambda caller: caller.post(f"/v1/live/sessions/{_live_start(caller)}/{action}")


def _stored(world: World, table: str) -> list[dict]:
    """The rows of a session. A Voice Conversation has a Prompt Log too, but only captions are asked for by it."""
    return [row for row in world.rows(table) if table != "prompt_logs" or row["api_endpoint"] == "/v1/realtime"]


def _session(caller: Caller, address: str, table: str) -> None:
    """A session that OpenAI takes. The program leaves, and then the router stores the end."""
    world = caller.world
    before = len(_stored(world, table))
    with world._connect(address, caller.key) as program:
        if caller.refused:
            assert program.receive_json()["type"] == "error"
            return
        wait_for(lambda: len(world.openai.sockets) > 0)
        if table != "prompt_logs":
            wait_for(lambda: len(_stored(world, table)) > before)
    world.openai.sockets.clear()
    wait_for(lambda: len(_stored(world, table)) > before)
    if table != "prompt_logs":
        wait_for(lambda: _stored(world, table)[-1]["ended_at"] is not None)
    assert len(_stored(world, table)) == before + 1


def _realtime(caller: Caller) -> None:
    _session(caller, f"/v1/realtime?model={caller.model(CONVERSATION)}", "voice_conversations")
    _session(caller, f"/v1/realtime?intent=transcription&model={caller.model(CAPTIONS)}", "prompt_logs")


def _translation(caller: Caller) -> None:
    _session(caller, f"/v1/realtime/translations?model={caller.model(TRANSLATION)}", "realtime_translations")


def _internal(path: str, body: Callable[[World, Caller], dict]) -> Callable[[Caller], None]:
    def call(caller: Caller) -> None:
        reply = caller.world.client.post(
            path, json=body(caller.world, caller), headers={"Authorization": f"Bearer {CREDENTIAL}"}
        )
        assert reply.status_code == 200, reply.text
        assert caller.refused or reply.json().get("accepted", True), reply.text

    return call


CASES: dict[str, Callable[[Caller], object]] = {
    "GET /v1/models": lambda c: c.get("/v1/models"),
    "GET /v1/auth/check": lambda c: c.get("/v1/auth/check"),
    "POST /v1/chat/completions": lambda c: c.both_ways(
        "/v1/chat/completions", {"model": c.model(TEXT), "messages": MESSAGES}
    ),
    "POST /v1/responses": lambda c: c.both_ways("/v1/responses", {"model": c.model(TEXT), "input": "hi"}),
    "POST /v1/images": lambda c: c.both_ways("/v1/images", {"model": c.model(IMAGE), "prompt": "a cat"})
    if not c.refused
    else c.post("/v1/images", {"model": c.model(IMAGE), "prompt": "a cat", "stream": True}),
    "GET /v1/images/models": lambda c: c.get("/v1/images/models"),
    "POST /v1/embeddings": lambda c: c.post("/v1/embeddings", {"model": c.model(EMBEDDINGS), "input": "hi"}),
    "GET /v1/embeddings/models": lambda c: c.get("/v1/embeddings/models"),
    "POST /v1/search": lambda c: c.post("/v1/search", {"queries": ["cats"]}),
    "POST /v1/fetch": lambda c: c.post("/v1/fetch", {"urls": ["https://example.com/"]}),
    "GET /v1/audio/speech/models": lambda c: c.get("/v1/audio/speech/models"),
    "POST /v1/audio/speech": lambda c: c.post(
        "/v1/audio/speech", {"model": c.model(SPEECH), "input": "hi", "voice": "alloy"}
    ),
    "GET /v1/audio/transcriptions/models": lambda c: c.get("/v1/audio/transcriptions/models"),
    "POST /v1/audio/transcriptions": _transcription,
    "GET /v1/decisions/models": lambda c: c.get("/v1/decisions/models"),
    "POST /v1/decisions": lambda c: c.post("/v1/decisions", {"model": c.model(DECISION), "state": "s", "questions": {}}),
    "GET /v1/realtime/models": lambda c: c.get("/v1/realtime/models"),
    "GET /v1/realtime/transcription/models": lambda c: c.get("/v1/realtime/transcription/models"),
    "GET /v1/realtime/translations/models": lambda c: c.get("/v1/realtime/translations/models"),
    "GET /v1/realtime/usage": lambda c: c.get("/v1/realtime/usage"),
    "WS /v1/realtime": _realtime,
    "WS /v1/realtime/translations": _translation,
    "GET /v1/live/models": lambda c: c.get("/v1/live/models"),
    "GET /v1/live/usage": lambda c: c.get("/v1/live/usage"),
    "POST /v1/live/sessions": _live_start,
    "POST /v1/live/sessions/{call_id}/heartbeat": _live("heartbeat"),
    "POST /v1/live/sessions/{call_id}/close": _live("close"),
    "POST /internal/key-check": _internal("/internal/key-check", lambda w, c: {"api_key": c.key}),
    "POST /internal/student-check": _internal(
        "/internal/student-check",
        lambda w, c: {"student_id": w.student["id"], "class_session_id": w.session["id"], "sid": w.student_sid},
    ),
    "POST /internal/teacher-classes": _internal(
        "/internal/teacher-classes", lambda w, c: {"user_id": w.teacher["id"], "sid": w.teacher_sid}
    ),
    "POST /internal/class-session-status": _internal(
        "/internal/class-session-status", lambda w, c: {"class_session_id": w.session["id"]}
    ),
}


def _routes(app) -> set[str]:
    found = set()
    for route in app.routes:
        if not getattr(route, "path", "").startswith(("/v1/", "/internal/")):
            continue
        if isinstance(route, APIWebSocketRoute):
            found.add(f"WS {route.path}")
        else:
            assert isinstance(route, APIRoute), route
            found |= {f"{method} {route.path}" for method in route.methods}
    return found


@pytest.fixture
def world(tmp_path, monkeypatch) -> Iterator[World]:
    monkeypatch.setenv(LIVE_KEY_ENV, "fake-live-key-marker")
    with World(tmp_path) as world:
        yield world


@pytest.fixture
def connections(world, monkeypatch) -> dict[str, list[str]]:
    """Where the code opened each connection: on the event loop, or in a thread."""
    opened: dict[str, list[str]] = {"on the event loop": [], "in a thread": []}
    connect = world.repo._connect

    @contextmanager
    def watched():
        if asyncio._get_running_loop() is not None:
            callers = [frame for frame in traceback.extract_stack() if "src" in frame.filename]
            opened["on the event loop"].append(" > ".join(f"{frame.name}:{frame.lineno}" for frame in callers[-5:]))
        elif threading.current_thread() is not threading.main_thread():
            opened["in a thread"].append(threading.current_thread().name)
        with connect() as conn:
            yield conn

    monkeypatch.setattr(world.repo, "_connect", watched)
    return opened


def test_each_v1_and_internal_route_has_a_case(world):
    assert _routes(router_app.app) == set(CASES)
    assert _routes(world.app) == set(CASES)


@pytest.mark.parametrize("route", CASES)
def test_no_route_opens_a_database_connection_on_the_event_loop(world, connections, route):
    call = CASES[route]
    call(Caller(world, world.key))
    call(Caller(world, world.personal))
    call(Caller(world, world.personal, VCR_AUTO))
    call(Caller(world, world.key, NOT_ON_A_SHELF, refused=True))
    world.set_choice("automatic")
    call(Caller(world, world.key, VCR_AUTO))
    call(Caller(world, "vcr_sk_wrong", refused=True))

    assert connections["on the event loop"] == []
    assert connections["in a thread"]


class Gate:
    """A call to the database that waits until the test opens the gate."""

    def __init__(self) -> None:
        self.waiting = threading.Semaphore(0)
        self._open = threading.Event()

    def open(self) -> None:
        self._open.set()

    def wait(self) -> None:
        self.waiting.release()
        assert self._open.wait(10)

    def before(self, call: Callable) -> Callable:
        def gated(*args, **kwargs):
            self.wait()
            return call(*args, **kwargs)

        return gated


@pytest.fixture
def gate() -> Iterator[Gate]:
    gate = Gate()
    yield gate
    gate.open()


def _http(world: World) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=world.app), base_url="http://router")


def test_a_slow_database_does_not_hold_up_a_request_that_needs_no_database(world, gate, monkeypatch):
    monkeypatch.setattr(world.repo, "_connect", gate.before(world.repo._connect))

    async def scenario():
        async with _http(world) as http:
            waits = [
                asyncio.create_task(
                    http.post(
                        "/internal/key-check",
                        json={"api_key": world.key},
                        headers={"Authorization": f"Bearer {CREDENTIAL}"},
                    )
                ),
                asyncio.create_task(
                    http.post(
                        "/v1/chat/completions",
                        json={"model": TEXT, "messages": MESSAGES},
                        headers={"Authorization": f"Bearer {world.key}"},
                    )
                ),
            ]
            for _ in waits:
                assert await asyncio.to_thread(gate.waiting.acquire, timeout=5)
            health = await asyncio.wait_for(http.get("/health"), 5)
            refusal = await asyncio.wait_for(http.post("/internal/key-check", json={"api_key": "x"}), 5)
            assert [task.done() for task in waits] == [False, False]
            gate.open()
            replies = await asyncio.gather(*waits)
        assert (health.status_code, health.json()) == (200, {"ok": True})
        assert refusal.status_code == 401
        assert [reply.status_code for reply in replies] == [200, 200]

    asyncio.run(scenario())


def _usage_and_logs(world: World, endpoint: str) -> tuple[int, int]:
    return tuple(
        sum(row["api_endpoint"] == endpoint for row in world.rows(table)) for table in ("token_usage", "prompt_logs")
    )


@pytest.mark.parametrize("model", [TEXT, VCR_AUTO])
@pytest.mark.parametrize(
    ("path", "body", "upstream"),
    [
        ("/v1/chat/completions", {"messages": MESSAGES}, "chat_completions_stream"),
        ("/v1/responses", {"input": "hi"}, "responses_create_stream"),
    ],
    ids=["chat", "responses"],
)
def test_a_client_that_leaves_during_the_final_store_keeps_its_usage_and_its_log(
    world, gate, monkeypatch, path, body, upstream, model
):
    """All database threads are busy at the end of the reply, so the store did not even start when the client leaves."""
    if model == VCR_AUTO:
        world.set_choice("automatic")
    raw = json.dumps({**body, "model": model, "stream": True}).encode()
    sent: list[dict] = []

    async def scenario():
        requests = iter([{"type": "http.request", "body": raw, "more_body": False}])
        upstream_ended = asyncio.Event()
        busy: list[asyncio.Task] = []
        chunks_of = getattr(world.fake, upstream)

        async def busy_after_the_last_chunk(request):
            async for chunk in chunks_of(request):
                yield chunk
            busy.extend(asyncio.create_task(in_database_thread(gate.wait)) for _ in range(DATABASE_THREADS))
            for _ in busy:
                assert await asyncio.to_thread(gate.waiting.acquire, timeout=5)
            upstream_ended.set()

        monkeypatch.setattr(world.fake, upstream, busy_after_the_last_chunk)

        async def receive():
            if (message := next(requests, None)) is not None:
                return message
            await upstream_ended.wait()
            await asyncio.sleep(0.1)
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"authorization", f"Bearer {world.key}".encode()),
                (b"content-type", b"application/json"),
            ],
            "client": ("client", 1),
            "server": ("router", 80),
        }
        await asyncio.wait_for(world.app(scope, receive, send), 8)
        assert _usage_and_logs(world, path) == (0, 0)
        gate.open()
        await asyncio.gather(*busy)
        assert await wait_for_stores(5)

    asyncio.run(scenario())
    assert sent[0]["status"] == 200
    assert _usage_and_logs(world, path) == (1, 1)


@pytest.mark.parametrize(
    ("address", "endpoint"),
    [
        (f"/v1/realtime?model={VCR_AUTO}", "/v1/realtime/conversation"),
        (f"/v1/realtime?intent=transcription&model={VCR_AUTO}", "/v1/realtime"),
        (f"/v1/realtime/translations?model={VCR_AUTO}", "/v1/realtime/translations"),
    ],
    ids=["conversation", "captions", "translation"],
)
def test_a_session_gives_its_slot_back_before_its_log_is_stored(world, gate, monkeypatch, address, endpoint):
    monkeypatch.setattr(world.repo, "log_prompt", gate.before(world.repo.log_prompt))
    world.set_choice("automatic")
    with world._connect(address, world.key) as program:
        wait_for(lambda: len(world.openai.sockets) > 0)
        if "intent" not in address:
            table = "realtime_translations" if "translations" in address else "voice_conversations"
            wait_for(lambda: len(world.rows(table)) == 1)
        assert world.slots_in_use() == 1
        program.close()
        assert gate.waiting.acquire(timeout=5)
        wait_for(lambda: world.slots_in_use() == 0)
        assert world.rows("prompt_logs") == []
        gate.open()
    wait_for(lambda: len(world.rows("prompt_logs")) == 1)
    assert [row["api_endpoint"] for row in world.rows("prompt_logs")] == [endpoint]
