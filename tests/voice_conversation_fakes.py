"""Voice Conversations with a fake OpenAI Realtime socket, real key pools and a real SQLite database."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fakes import FakeRequestLogger
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.domain.voice_conversation_usage import TokenPrices
from src.infrastructure.config import AuthSettings, DatabaseSettings, ProviderSettings, RouterSettings
from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
from src.infrastructure.gateways.routing_gateway import RoutingGateway
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router

REALTIME = "openai@gpt-realtime-2.1"
REALTIME_MINI = "openai@gpt-realtime-2.1-mini"
REALTIME_OPENROUTER = "openrouter@openai/gpt-realtime-2.1"
CAPTIONS = "openai@gpt-live-transcribe"
# Not a key: the marker that the leak tests look for.
OPENAI_KEY = "sk-fake-openai-key-marker"

# The official prices on 2026-12-24. No other model has a price here.
PRICES = {
    REALTIME: TokenPrices(
        audio_input=32.0, audio_input_cached=0.4, audio_output=64.0, text_input=4.0, text_input_cached=0.4, text_output=24.0
    )
}
# US dollars for one minute.
CAPTION_PRICES = {"openai@gpt-transcribe": 0.0045}


# OpenAI sends this first in each conversation that it takes. `VoiceWorld.open` hides it from the test.
GREETING = json.dumps({"type": "session.created", "session": {"id": "the greeting of the fake"}})

REAL_SECONDS_LIMIT = 10


class FakeClock:
    """The time and the waits of the router. Time passes only in `advance`, which the test thread calls."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 24, 4, 0, tzinfo=UTC)
        self._lock = threading.Lock()
        self._waits: list[tuple[datetime, asyncio.AbstractEventLoop, asyncio.Future[None]]] = []

    def __call__(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        loop = asyncio.get_running_loop()
        wait = loop.create_future()
        with self._lock:
            entry = (self.now + timedelta(seconds=seconds), loop, wait)
            self._waits.append(entry)
        try:
            # A test that fails in the middle must not leave the router in a wait without an end.
            await asyncio.wait_for(wait, REAL_SECONDS_LIMIT)
        finally:
            with self._lock:
                self._waits = [other for other in self._waits if other is not entry]

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += timedelta(seconds=seconds)
            due = [entry for entry in self._waits if entry[0] <= self.now]
        for _until, loop, wait in due:
            loop.call_soon_threadsafe(lambda wait=wait: wait.done() or wait.set_result(None))

    def waits(self) -> list[float]:
        """The seconds that each wait of the router still takes."""
        with self._lock:
            return sorted((until - self.now).total_seconds() for until, _loop, _wait in self._waits)


class FakeRealtimeSocket:
    """One connection to OpenAI. `emit` works from the test thread."""

    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.headers = headers
        self.sent: list[str | bytes] = []
        self.closed = False
        self.send_error: Exception | None = None
        # OpenAI takes no more data: each later send, or the close, waits without an end.
        self.send_hangs = False
        self.close_hangs = False
        self._loop = asyncio.get_running_loop()
        self._outbound: asyncio.Queue[Any] = asyncio.Queue()

    async def send(self, message: str | bytes) -> None:
        if self.send_error is not None:
            raise self.send_error
        if self.send_hangs:
            await asyncio.Event().wait()
        self.sent.append(message)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._outbound.get()
        if item is None:
            raise StopAsyncIteration
        if isinstance(item, Exception):
            raise item
        return item

    def emit(self, *items: dict | str | Exception | None) -> None:
        """Queue events, then an exception for an abnormal close or None for a normal one."""
        for item in items:
            self._loop.call_soon_threadsafe(
                self._outbound.put_nowait, json.dumps(item) if isinstance(item, dict) else item
            )

    async def close(self) -> None:
        # A real close waits for the network, so a cancelled request could cut it off here.
        await asyncio.sleep(0.03)
        if self.close_hangs:
            await asyncio.Event().wait()
        self.closed = True
        self._outbound.put_nowait(None)

    def events(self) -> list[dict]:
        """What the router and the program sent, as JSON."""
        return [json.loads(message) for message in self.sent]


class FakeOpenAIRealtime:
    def __init__(self):
        self.sockets: list[FakeRealtimeSocket] = []
        self.connect_error: Exception | None = None
        # The router waits in the connect until the test sets this back to None.
        self.connect_gate: asyncio.Event | None = None
        self.connects = 0
        # False: OpenAI takes the connection and says nothing, or refuses with the events of the test.
        self.greets = True

    async def connect(self, url: str, headers: dict[str, str]) -> FakeRealtimeSocket:
        self.connects += 1
        if self.connect_gate is not None:
            await self.connect_gate.wait()
        if self.connect_error is not None:
            raise self.connect_error
        socket = FakeRealtimeSocket(url, headers)
        self.sockets.append(socket)
        if self.greets and "intent=transcription" not in url:
            socket.emit(GREETING)
        return socket


class SlowProgram:
    """The network of the program. While `hangs`, it takes no data, so each send of the router waits."""

    def __init__(self, app):
        self.app = app
        self.hangs = False
        # Only the first connection hangs, so that a second program can go on.
        self.only_the_first_hangs = False
        self._connections = 0
        # What the router tries to send now.
        self.waiting: list[dict] = []
        self.most_waiting_sends = 0

    @property
    def waiting_sends(self) -> int:
        return len(self.waiting)

    async def __call__(self, scope, receive, send):
        number = self._connections
        if scope["type"] == "websocket":
            self._connections += 1

        def hangs() -> bool:
            return scope["type"] == "websocket" and self.hangs and not (self.only_the_first_hangs and number)

        async def slow_send(message):
            if hangs():
                self.waiting.append(message)
                self.most_waiting_sends = max(self.most_waiting_sends, self.waiting_sends)
                try:
                    while hangs():
                        await asyncio.sleep(0.005)
                finally:
                    self.waiting.remove(message)
            await send(message)

        await self.app(scope, receive, slow_send)


def _provider(name: str, base_url: str, key: str, cap: int) -> OpenAICompatibleGateway:
    return OpenAICompatibleGateway(
        ProviderSettings(
            name=name,
            base_url=base_url,
            api_key=key,
            max_concurrent_per_key=cap,
            queue_timeout_sec=0.05,
            acquire_delay_ms=0,
        )
    )


def shelf_document(
    *, realtime: tuple[str, ...] = (), captions: tuple[str, ...] = (), recordings: tuple[str, ...] = ()
) -> list[dict]:
    """`captions` is the shelf of Realtime Transcription, `recordings` that of File Transcription."""
    models = [{"id": "openrouter@text", "name": "Text"}]
    models += [{"id": model_id, "name": model_id, "realtimeShelf": True} for model_id in realtime]
    models += [{"id": model_id, "name": model_id, "realtimeTranscriptionShelf": True} for model_id in captions]
    models += [{"id": model_id, "name": model_id, "speechTranscriptionShelf": True} for model_id in recordings]
    return [{"name": "VCRouter", "vendor": "customendpoint", "models": models}]


class VoiceWorld:
    """One sitting with one student. Use it as a context manager: all sockets then share one event loop."""

    def __init__(self, tmp_path, *, cap: int = 2):
        settings = RouterSettings(
            path=str(tmp_path / "router.yaml"),
            public_url="http://testserver",
            database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
            auth=AuthSettings(session_secret="test-secret"),
        )
        self.repo = SqliteRouterRepository(settings.database.path, settings)
        self.openai = FakeOpenAIRealtime()
        self.clock = FakeClock()
        self.openai_gateway = _provider("openai", "https://api.openai.com/v1", OPENAI_KEY, cap)
        self.gateway = RoutingGateway(
            {
                "openai": self.openai_gateway,
                "openrouter": _provider("openrouter", "https://openrouter.ai/api/v1", "sk-or-fake", cap),
            }
        )
        self.api = ApiUseCase(gateway=self.gateway, api_key_repo=self.repo, logger=FakeRequestLogger())
        self.client = self.client_for(self.api)
        self.teacher = self.repo.upsert_google_user("teacher@school.edu", "Teacher")
        self.repo.update_user(self.teacher["id"], roles=["teacher"])
        self.klass = self.repo.create_class(self.teacher["id"], "AI 素養", None)
        self.session = self.repo.create_class_session(self.klass["id"], self.teacher["id"], "第一堂")
        self.student = self.repo.upsert_google_user("student@school.edu", "Student")
        self.key = self.repo.redeem_invite(self.session["invite_code"], self.student["id"])["api_key"]

    def client_for(self, api: ApiUseCase, *, caption_prices: Mapping[str, float] = CAPTION_PRICES) -> TestClient:
        auth = AuthUseCase(api_key_repo=api.api_key_repo)
        app = FastAPI()
        register_error_handlers(app)
        app.add_middleware(ApiKeyMiddleware, auth_use_case=auth)
        app.include_router(
            create_api_router(
                api,
                auth_use_case=auth,
                realtime_connect=self.openai.connect,
                realtime_prices=PRICES,
                realtime_caption_prices=caption_prices,
                realtime_clock=self.clock,
                realtime_sleep=self.clock.sleep,
            )
        )
        self.program = SlowProgram(app)
        return TestClient(self.program)

    def __enter__(self) -> VoiceWorld:
        self.client.__enter__()
        return self

    def __exit__(self, *args: Any) -> None:
        self.client.__exit__(*args)

    def check(
        self,
        *,
        realtime: tuple[str, ...] = (),
        captions: tuple[str, ...] = (),
        recordings: tuple[str, ...] = (),
        choice: str | None = None,
    ) -> None:
        """Set the models of the sitting. The choice fits the test: `automatic` takes only `vcr-auto`."""
        self.repo.update_class_session(
            self.klass["id"],
            self.session["id"],
            session_chat_language_models=shelf_document(realtime=realtime, captions=captions, recordings=recordings),
        )
        if choice is not None:
            self.repo.update_class_session(self.klass["id"], self.session["id"], classroom_model_choice=choice)

    def personal_key(
        self, *, realtime: tuple[str, ...] = (), captions: tuple[str, ...] = (), recordings: tuple[str, ...] = ()
    ) -> str:
        self.repo.save_router_model_template(
            self.teacher["id"], shelf_document(realtime=realtime, captions=captions, recordings=recordings)
        )
        return self.repo.issue_long_lived_key(self.teacher["id"])

    def open(self, model: str, *, intent: str | None = None, key: str | None = None):
        """The student's program connects. Use the result as a context manager."""
        query = f"model={model}" + (f"&intent={intent}" if intent else "")
        program = self.client.websocket_connect(
            f"/v1/realtime?{query}", headers={"Authorization": f"Bearer {key or self.key}"}
        )
        receive = program.receive

        def receive_after_the_greeting():
            message = receive()
            return receive() if message.get("text") == GREETING else message

        program.receive = receive_after_the_greeting
        return program

    def upstream(self, index: int = -1) -> FakeRealtimeSocket:
        """The connection to OpenAI, after the router sent its first event there."""
        wait_for(lambda: bool(self.openai.sockets) and bool(self.openai.sockets[index].sent))
        return self.openai.sockets[index]

    def rows(self, table: str = "voice_conversations") -> list[dict]:
        """What is in the database, oldest first."""
        with self.repo._connect() as conn:
            return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()]

    def ended_rows(self, count: int = 1) -> list[dict]:
        """The rows, after this many conversations have ended."""
        wait_for(lambda: sum(row["ended_at"] is not None for row in self.rows()) == count)
        return self.rows()

    def usage(self, key: str | None = None):
        """What `GET /v1/realtime/usage` answers."""
        return self.client.get("/v1/realtime/usage", headers={"Authorization": f"Bearer {key or self.key}"})

    def redeem(self, user_id: int) -> str:
        """The key of this person for the sitting."""
        return self.repo.redeem_invite(self.session["invite_code"], user_id)["api_key"]

    def slots_in_use(self) -> int:
        return sum(self.openai_gateway._pool.in_flight_snapshot())


def wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for condition")


def response_created(response_id: str = "r1") -> dict:
    return {"type": "response.created", "response": {"id": response_id, "status": "in_progress", "usage": None}}


def response_done(response_id: str = "r1", status: str = "completed", **usage: Any) -> dict:
    """`response.done` with the usage of OpenAI's reference: US$0.0072056 for gpt-realtime-2.1."""
    reported = {
        "total_tokens": 253,
        "input_tokens": 132,
        "output_tokens": 121,
        "input_token_details": {
            "text_tokens": 119,
            "audio_tokens": 13,
            "image_tokens": 0,
            "cached_tokens": 64,
            "cached_tokens_details": {"text_tokens": 64, "audio_tokens": 0, "image_tokens": 0},
        },
        "output_token_details": {"text_tokens": 30, "audio_tokens": 91},
    }
    response = {"id": response_id, "status": status, "usage": reported, **usage}
    return {"type": "response.done", "response": response}


def read_failure(ws) -> tuple[dict, WebSocketDisconnect]:
    """The `error` event that tells the reason, and the close that comes after it."""
    event = ws.receive_json()
    assert event["type"] == "error"
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    return event["error"], closed.value
