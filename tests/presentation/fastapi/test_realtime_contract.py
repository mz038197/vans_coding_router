import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK, InvalidStatus
from websockets.frames import Close
from websockets.http11 import Response

from fakes import FakeLLMGateway, FakeRequestLogger
from infrastructure.test_routing_gateway import FakeGateway
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.infrastructure.config import (
    AuthSettings,
    DatabaseSettings,
    ProviderSettings,
    RouterSettings,
)
from src.infrastructure.gateways.routing_gateway import RoutingGateway
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router
import asyncio


class FakeUpstreamSocket:
    def __init__(self):
        self.sent: list[str | bytes] = []
        self._outbound: asyncio.Queue[str | bytes | Exception | None] = asyncio.Queue()
        self.closed = False
        self.url = ""
        self.headers: dict[str, str] = {}

    async def send(self, message: str | bytes) -> None:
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

    def emit(self, *items: dict | Exception | None) -> None:
        """Queue events, then an exception for an abnormal close or None for a normal one."""
        for item in items:
            self._outbound.put_nowait(json.dumps(item) if isinstance(item, dict) else item)

    async def close(self) -> None:
        self.closed = True
        await self._outbound.put(None)


def _client_with_upstream(fake_repo, fake_gateway, fake_logger, *, connect_error: Exception | None = None):
    upstream = FakeUpstreamSocket()

    async def connect(url: str, headers: dict[str, str]):
        if connect_error is not None:
            raise connect_error
        upstream.url = url
        upstream.headers = headers
        return upstream

    auth_use_case = AuthUseCase(api_key_repo=fake_repo)
    api_use_case = ApiUseCase(gateway=fake_gateway, api_key_repo=fake_repo, logger=fake_logger)
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(ApiKeyMiddleware, auth_use_case=auth_use_case)
    app.include_router(
        create_api_router(api_use_case, auth_use_case=auth_use_case, realtime_connect=connect)
    )
    return TestClient(app), upstream


def _wait_for(predicate, timeout: float = 1.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for condition")


MODEL_PATH = "/v1/realtime?model=openai@gpt-live-transcribe&intent=transcription"
VALID_KEY = {"Authorization": "Bearer valid-key"}
SESSION_WITH_MODEL = {
    "type": "session.update",
    "session": {
        "type": "transcription",
        "audio": {"input": {"transcription": {"model": "gpt-live-transcribe"}}},
    },
}


def _read_failure(ws) -> tuple[dict, WebSocketDisconnect]:
    """The `error` event that tells the reason, and the close that comes after it."""
    event = ws.receive_json()
    assert event["type"] == "error"
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    return event["error"], closed.value


def test_realtime_rejects_invalid_api_key(fake_repo, fake_gateway, fake_logger):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    with client.websocket_connect(MODEL_PATH) as ws:
        error, closed = _read_failure(ws)
    assert (closed.code, closed.reason) == (1008, "invalid_api_key")
    assert error["code"] == "invalid_api_key"
    assert error["message"]
    assert upstream.url == ""


def test_realtime_tells_that_vs_code_did_not_fill_in_the_key(fake_repo, fake_gateway, fake_logger):
    client, _upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    with client.websocket_connect(MODEL_PATH, headers={"Authorization": "Bearer ${apiKey}"}) as ws:
        error, closed = _read_failure(ws)
    assert (closed.code, closed.reason) == (1008, "invalid_api_key")
    assert "${apiKey}" in error["message"]


def test_realtime_tells_why_a_model_id_is_refused(fake_repo, fake_logger):
    routing = RoutingGateway({"openai": FakeGateway("openai")})
    client, upstream = _client_with_upstream(fake_repo, routing, fake_logger)
    with client.websocket_connect("/v1/realtime?model=nobody@x&intent=transcription", headers=VALID_KEY) as ws:
        error, closed = _read_failure(ws)
    assert (closed.code, closed.reason) == (1008, "invalid_model_id")
    assert error["code"] == "invalid_model_id"
    assert upstream.url == ""


def test_realtime_names_the_model_before_the_client_sends_anything(fake_repo, fake_gateway, fake_logger):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        ws.send_text('{"type":"input_audio_buffer.append","audio":"AA=="}')
        _wait_for(lambda: len(upstream.sent) == 2)
    assert json.loads(upstream.sent[0]) == SESSION_WITH_MODEL
    assert upstream.sent[1] == '{"type":"input_audio_buffer.append","audio":"AA=="}'
    assert "OpenAI-Beta" not in upstream.headers


@pytest.mark.parametrize(
    ("close", "message"),
    [
        (Close(4000, "invalid_request_error.invalid_model"), "invalid_request_error.invalid_model"),
        (Close(3000, "invalid_request_error.invalid_api_key"), "authentication failed"),
    ],
)
def test_realtime_tells_why_the_provider_closed(fake_repo, fake_gateway, fake_logger, close, message):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    upstream.emit(ConnectionClosedError(close, None))
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        error, closed = _read_failure(ws)
    assert (closed.code, closed.reason) == (1011, "upstream_error")
    assert error["code"] == "upstream_error"
    assert message in error["message"]


@pytest.mark.parametrize(
    ("connect_error", "close", "message"),
    [
        (
            InvalidStatus(Response(401, "Unauthorized", Headers(), b'{"error":{"message":"bad key sk-abc"}}')),
            (1011, "upstream_error"),
            "authentication failed",
        ),
        (
            InvalidStatus(Response(429, "Too Many", Headers(), b'{"error":{"message":"quota used up"}}')),
            (1011, "upstream_error"),
            "quota used up",
        ),
        (OSError("connection refused"), (1013, "upstream_unavailable"), "unavailable"),
        (TimeoutError(), (1013, "upstream_unavailable"), "unavailable"),
    ],
)
def test_realtime_tells_why_it_cannot_connect(
    fake_repo, fake_gateway, fake_logger, connect_error, close, message
):
    client, _upstream = _client_with_upstream(
        fake_repo, fake_gateway, fake_logger, connect_error=connect_error
    )
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        error, closed = _read_failure(ws)
    assert (closed.code, closed.reason) == close
    assert message in error["message"]
    assert "sk-abc" not in error["message"]


def test_realtime_does_not_show_the_provider_key_error(fake_repo, fake_gateway, fake_logger):
    # OpenAI sends this event before it closes. It names the masked key of the router, not of the user.
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    upstream.emit(
        {"type": "error", "error": {"code": "invalid_api_key", "message": "Incorrect API key: sk-abc***xyz"}},
        ConnectionClosedError(Close(3000, "invalid_request_error.invalid_api_key"), None),
    )
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        error, _closed = _read_failure(ws)
    assert error["code"] == "upstream_error"
    assert "sk-abc" not in error["message"]


def test_realtime_passes_on_other_provider_errors(fake_repo, fake_gateway, fake_logger):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    event = {"type": "error", "error": {"code": "invalid_value", "message": "Bad language"}}
    upstream.emit(event)
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        assert ws.receive_json() == event


def test_realtime_passes_on_events_that_arrive_before_a_failed_send(fake_repo, fake_gateway, fake_logger):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    close = Close(4000, "session_expired")

    async def send(_message):
        raise ConnectionClosedError(close, None)

    upstream.send = send
    upstream.emit({"type": "session.created"}, ConnectionClosedError(close, None))
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        assert ws.receive_json() == {"type": "session.created"}
        error, _closed = _read_failure(ws)
    assert "session_expired" in error["message"]


def test_realtime_closes_normally_when_the_provider_does(fake_repo, fake_gateway, fake_logger):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    upstream.emit(None)
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1000


@pytest.fixture
def logged_transcripts(monkeypatch) -> list[str]:
    logged: list[str] = []
    monkeypatch.setattr(
        ApiUseCase, "log_realtime_transcription", lambda _self, *args: logged.append(args[-1])
    )
    return logged


def test_realtime_closes_normally_when_a_send_meets_a_normal_close(fake_repo, fake_gateway, fake_logger):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)

    async def send(_message):
        raise ConnectionClosedOK(Close(1000, ""), None)

    upstream.send = send
    upstream.emit(None)
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1000


def test_realtime_logs_the_transcript_when_the_provider_fails(
    fake_repo, fake_gateway, fake_logger, logged_transcripts
):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    close = Close(1011, "server_error")
    upstream.emit(
        {"type": "conversation.item.input_audio_transcription.delta", "item_id": "a", "delta": "哈囉"},
        ConnectionClosedError(close, None),
    )
    with client.websocket_connect(MODEL_PATH, headers=VALID_KEY) as ws:
        assert ws.receive_json()["delta"] == "哈囉"
        _read_failure(ws)
    _wait_for(lambda: bool(logged_transcripts))
    assert logged_transcripts == ["哈囉"]


def test_realtime_proxies_text_and_rewrites_model(fake_repo, fake_gateway, fake_logger):
    client, upstream = _client_with_upstream(fake_repo, fake_gateway, fake_logger)
    with client.websocket_connect(
        "/v1/realtime?model=openai@gpt-live-transcribe&intent=transcription",
        headers={"Authorization": "Bearer valid-key"},
    ) as ws:
        ws.send_text(
            '{"type":"session.update","session":{"audio":{"input":{"transcription":'
            '{"model":"openai@gpt-live-transcribe"}}}}}'
        )
        _wait_for(lambda: len(upstream.sent) == 2)
        assert json.loads(upstream.sent[1]) == SESSION_WITH_MODEL
        assert upstream.url.endswith("/v1/realtime?intent=transcription")
        assert upstream.headers["Authorization"] == "Bearer sk-test"


def test_realtime_proxies_a_provider_without_a_capability_flag(fake_repo, fake_logger):
    openrouter = FakeGateway("openrouter")
    openrouter.provider = ProviderSettings(
        name="openrouter",
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-or",
    )
    routing = RoutingGateway({"ollama_cloud": FakeGateway("ollama_cloud"), "openrouter": openrouter})
    client, upstream = _client_with_upstream(fake_repo, routing, FakeRequestLogger())
    with client.websocket_connect(
        "/v1/realtime?model=openrouter@gpt-live-transcribe&intent=transcription",
        headers={"Authorization": "Bearer valid-key"},
    ) as ws:
        ws.send_text('{"type":"input_audio_buffer.append"}')
        _wait_for(lambda: bool(upstream.url))
        assert upstream.url.endswith("/v1/realtime?intent=transcription")
        assert upstream.headers["Authorization"] == "Bearer sk-or"


def test_realtime_captions_need_a_model_on_their_shelf(tmp_path):
    settings = RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(session_secret="test-secret"),
    )
    repo = SqliteRouterRepository(settings.database.path, settings)
    gateway = FakeLLMGateway()
    logger = FakeRequestLogger()
    upstream = FakeUpstreamSocket()

    async def connect(url: str, headers: dict[str, str]):
        upstream.url = url
        upstream.headers = headers
        return upstream

    auth_use_case = AuthUseCase(api_key_repo=repo)
    api_use_case = ApiUseCase(gateway=gateway, api_key_repo=repo, logger=logger)
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(ApiKeyMiddleware, auth_use_case=auth_use_case)
    app.include_router(
        create_api_router(api_use_case, auth_use_case=auth_use_case, realtime_connect=connect)
    )
    client = TestClient(app)

    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    repo.update_user(teacher["id"], roles=["teacher"])
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    with repo._connect() as conn:
        conn.execute(
            repo._sql("UPDATE class_sessions SET classroom_model_choice = NULL WHERE id = ?"),
            (session["id"],),
        )
    student = repo.upsert_google_user("student@school.edu", "Student")
    redeem = repo.redeem_invite(session["invite_code"], student["id"])
    student_key = redeem["api_key"]

    with client.websocket_connect(
        "/v1/realtime?model=openai@gpt-live-transcribe&intent=transcription",
        headers={"Authorization": f"Bearer {student_key}"},
    ) as ws:
        error, closed = _read_failure(ws)
    assert (closed.code, closed.reason) == (1008, "realtime_transcription_disabled")
    assert error["message"] == "沒有放即時字幕的模型，所以不能使用。課堂的模型由老師選擇。"
    assert upstream.url == ""

    repo.update_class_session(
        klass["id"],
        session["id"],
        session_chat_language_models=[
            {
                "name": "VCRouter",
                "vendor": "customendpoint",
                "models": [
                    {
                        "id": "openai@gpt-live-transcribe",
                        "name": "Live",
                        "realtimeTranscriptionShelf": True,
                    }
                ],
            }
        ],
    )
    with client.websocket_connect(
        "/v1/realtime?model=openai@gpt-live-transcribe&intent=transcription",
        headers={"Authorization": f"Bearer {student_key}"},
    ) as ws:
        ws.send_text('{"type":"input_audio_buffer.append","audio":"AA=="}')
        _wait_for(lambda: len(upstream.sent) == 2)
        assert upstream.sent[1] == '{"type":"input_audio_buffer.append","audio":"AA=="}'
