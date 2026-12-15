from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain.entities.chat import ChatCompletionRequest, ChatMessage
from src.domain.errors import UpstreamServiceError
from src.domain.extra_usage import is_key_failover_exhaustion
from src.infrastructure.config import ProviderSettings
from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway


def _gateway(monkeypatch) -> OpenAICompatibleGateway:
    monkeypatch.setenv("K1", "key-a")
    monkeypatch.setenv("K2", "key-b")
    return OpenAICompatibleGateway(
        ProviderSettings(
            name="ollama_cloud",
            type="openai_compatible",
            base_url="https://example.test/v1",
            api_key_envs=("K1", "K2"),
            max_concurrent_per_key=3,
            acquire_delay_ms=0,
            quarantine_ttl_sec=3600,
        ),
        timeout=5.0,
    )


def _openrouter_gateway(monkeypatch) -> OpenAICompatibleGateway:
    monkeypatch.setenv("K1", "key-a")
    monkeypatch.setenv("K2", "key-b")
    return OpenAICompatibleGateway(
        ProviderSettings(
            name="openrouter",
            type="openai_compatible",
            base_url="https://example.test/v1",
            api_key_envs=("K1", "K2"),
            max_concurrent_per_key=6,
            acquire_delay_ms=0,
            quarantine_ttl_sec=3600,
        ),
        timeout=5.0,
    )


def _response(status_code: int, text: str = "", json_body=None) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.text = text
    if json_body is not None:
        response.json = MagicMock(return_value=json_body)
    else:
        response.json = MagicMock(side_effect=ValueError("no json"))
    return response


@pytest.mark.asyncio
async def test_ollama_cloud_idle_requests_alternate_pool_keys(monkeypatch):
    gateway = _gateway(monkeypatch)
    ok = _response(200, text="{}", json_body={"ok": True})
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=ok)
    for _ in range(4):
        await gateway._request("POST", "/chat/completions", json={"model": "x"})
    auth_headers = [call.kwargs["headers"]["Authorization"] for call in gateway._client.request.await_args_list]
    assert auth_headers == [
        "Bearer key-a",
        "Bearer key-b",
        "Bearer key-a",
        "Bearer key-b",
    ]


@pytest.mark.asyncio
async def test_openrouter_idle_requests_stay_on_first_pool_key(monkeypatch):
    gateway = _openrouter_gateway(monkeypatch)
    ok = _response(200, text="{}", json_body={"ok": True})
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=ok)
    for _ in range(4):
        await gateway._request("POST", "/chat/completions", json={"model": "x"})
    auth_headers = [call.kwargs["headers"]["Authorization"] for call in gateway._client.request.await_args_list]
    assert auth_headers == ["Bearer key-a", "Bearer key-a", "Bearer key-a", "Bearer key-a"]


@pytest.mark.asyncio
async def test_request_failovers_to_second_key_on_extra_usage(monkeypatch):
    gateway = _gateway(monkeypatch)
    exhausted = _response(
        402,
        text='{"error":"extra usage balance is empty, add extra usage"}',
        json_body={"error": "extra usage balance is empty, add extra usage"},
    )
    ok = _response(200, text="{}", json_body={"ok": True})
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(side_effect=[exhausted, ok])

    response = await gateway._request("POST", "/chat/completions", json={"model": "x"})
    assert response.status_code == 200
    assert gateway._client.request.await_count == 2
    auth_headers = [call.kwargs["headers"]["Authorization"] for call in gateway._client.request.await_args_list]
    assert auth_headers == ["Bearer key-a", "Bearer key-b"] or auth_headers == [
        "Bearer key-b",
        "Bearer key-a",
    ]
    assert gateway._pool.status()["keys"][0]["quarantined"] or gateway._pool.status()["keys"][1]["quarantined"]
    assert gateway._pool.in_flight_snapshot() == [0, 0]


@pytest.mark.asyncio
async def test_request_failovers_to_second_key_on_credit_exhaustion(monkeypatch):
    gateway = _gateway(monkeypatch)
    exhausted = _response(
        402,
        text=(
            '{"error":{"code":402,"message":"Insufficient credits. Add more using '
            'https://openrouter.ai/credits","metadata":{"error_type":"payment_required"}}}'
        ),
        json_body={
            "error": {
                "code": 402,
                "message": "Insufficient credits. Add more using https://openrouter.ai/credits",
                "metadata": {"error_type": "payment_required"},
            }
        },
    )
    ok = _response(200, text="{}", json_body={"ok": True})
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(side_effect=[exhausted, ok])

    response = await gateway._request("POST", "/chat/completions", json={"model": "x"})
    assert response.status_code == 200
    assert gateway._client.request.await_count == 2
    auth_headers = [call.kwargs["headers"]["Authorization"] for call in gateway._client.request.await_args_list]
    assert auth_headers == ["Bearer key-a", "Bearer key-b"] or auth_headers == [
        "Bearer key-b",
        "Bearer key-a",
    ]
    assert gateway._pool.status()["keys"][0]["quarantined"] or gateway._pool.status()["keys"][1]["quarantined"]
    assert gateway._pool.in_flight_snapshot() == [0, 0]


@pytest.mark.asyncio
async def test_request_raises_when_all_keys_extra_usage(monkeypatch):
    gateway = _gateway(monkeypatch)
    body = {"error": "extra usage balance is empty, add extra usage"}
    exhausted = _response(402, text='{"error":"extra usage balance is empty, add extra usage"}', json_body=body)
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=exhausted)

    with pytest.raises(UpstreamServiceError) as exc_info:
        await gateway._request("POST", "/chat/completions", json={"model": "x"})
    assert exc_info.value.status_code == 402
    assert "extra usage" in exc_info.value.user_facing_message().lower()
    assert gateway._pool.all_quarantined()
    assert gateway._pool.in_flight_snapshot() == [0, 0]


@pytest.mark.asyncio
async def test_request_skips_upstream_when_all_already_quarantined(monkeypatch):
    gateway = _gateway(monkeypatch)
    gateway._pool.quarantine(0, "extra usage balance is empty")
    gateway._pool.quarantine(1, "extra usage balance is empty")
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock()

    with pytest.raises(UpstreamServiceError) as exc_info:
        await gateway._request("POST", "/chat/completions", json={"model": "x"})
    assert exc_info.value.status_code == 402
    gateway._client.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_request_does_not_failover_on_non_extra_usage_402(monkeypatch):
    gateway = _gateway(monkeypatch)
    response = _response(402, text='{"error":"payment required"}', json_body={"error": "payment required"})
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=response)

    result = await gateway._request("POST", "/chat/completions", json={"model": "x"})
    assert result.status_code == 402
    assert gateway._client.request.await_count == 1
    assert not gateway._pool.status()["keys"][0]["quarantined"]
    assert not gateway._pool.status()["keys"][1]["quarantined"]


@pytest.mark.asyncio
async def test_request_failovers_on_429_session_usage_limit(monkeypatch):
    gateway = _gateway(monkeypatch)
    session_limit = (
        '{"error":{"message":"you (mz038197) have reached your session usage limit, '
        'upgrade for higher limits or add extra usage: https://ollama.com/settings"}}'
    )
    exhausted = _response(429, text=session_limit, json_body={"error": {"message": session_limit}})
    ok = _response(200, text="{}", json_body={"ok": True})
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(side_effect=[exhausted, ok])

    response = await gateway._request("POST", "/chat/completions", json={"model": "gpt-oss:120b-cloud"})
    assert response.status_code == 200
    assert gateway._client.request.await_count == 2
    assert gateway._pool.status()["keys"][0]["quarantined"] or gateway._pool.status()["keys"][1]["quarantined"]


@pytest.mark.asyncio
async def test_request_does_not_failover_on_generic_429(monkeypatch):
    gateway = _gateway(monkeypatch)
    response = _response(
        429,
        text='{"error":{"message":"rate limit exceeded, try again later"}}',
        json_body={"error": {"message": "rate limit exceeded, try again later"}},
    )
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=response)

    result = await gateway._request("POST", "/chat/completions", json={"model": "x"})
    assert result.status_code == 429
    assert gateway._client.request.await_count == 1
    assert not gateway._pool.status()["keys"][0]["quarantined"]
    assert not gateway._pool.status()["keys"][1]["quarantined"]


@pytest.mark.asyncio
async def test_stream_failovers_on_extra_usage(monkeypatch):
    gateway = _gateway(monkeypatch)

    failed = MagicMock()
    failed.status_code = 402
    failed.aread = AsyncMock(return_value=b'{"error":"extra usage balance is empty"}')
    failed.__aenter__ = AsyncMock(return_value=failed)
    failed.__aexit__ = AsyncMock(return_value=None)

    class _OkStream:
        status_code = 200

        async def aiter_bytes(self):
            yield b"data: ok\n\n"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    gateway._client = MagicMock()
    gateway._client.stream = MagicMock(side_effect=[failed, _OkStream()])

    chunks = []
    async for chunk in gateway._stream("POST", "/responses", json={}):
        chunks.append(chunk)
    assert chunks == [b"data: ok\n\n"]
    assert gateway._client.stream.call_count == 2
    assert gateway._pool.in_flight_snapshot() == [0, 0]


@pytest.mark.asyncio
async def test_stream_failovers_on_credit_exhaustion(monkeypatch):
    gateway = _gateway(monkeypatch)

    failed = MagicMock()
    failed.status_code = 402
    failed.aread = AsyncMock(
        return_value=b'{"error":{"code":402,"message":"Insufficient credits. Add more using https://openrouter.ai/credits"}}'
    )
    failed.__aenter__ = AsyncMock(return_value=failed)
    failed.__aexit__ = AsyncMock(return_value=None)

    class _OkStream:
        status_code = 200

        async def aiter_bytes(self):
            yield b"data: ok\n\n"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    gateway._client = MagicMock()
    gateway._client.stream = MagicMock(side_effect=[failed, _OkStream()])

    chunks = []
    async for chunk in gateway._stream("POST", "/responses", json={}):
        chunks.append(chunk)
    assert chunks == [b"data: ok\n\n"]
    assert gateway._client.stream.call_count == 2
    assert gateway._pool.status()["keys"][0]["quarantined"] or gateway._pool.status()["keys"][1]["quarantined"]
    assert gateway._pool.in_flight_snapshot() == [0, 0]


@pytest.mark.asyncio
async def test_decision_extra_usage_quarantine_blocks_following_chat(monkeypatch):
    gateway = _openrouter_gateway(monkeypatch)
    exhausted = _response(
        402,
        text='{"error":"extra usage balance is empty, add extra usage"}',
        json_body={"error": "extra usage balance is empty, add extra usage"},
    )
    decision_ok = _response(
        200,
        text="{}",
        json_body={"model": "typesafe/jev-1.13", "answers": {}, "usage": {"input_tokens": 1, "output_tokens": 1}},
    )
    chat_ok = _response(
        200,
        text="{}",
        json_body={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
        },
    )
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(side_effect=[exhausted, decision_ok, chat_ok])

    await gateway.decisions_create(
        {"model": "typesafe/jev-1.13", "state": "付款失敗", "questions": {"urgent": {"type": "noul"}}}
    )
    await gateway.chat_completions_nonstream(
        ChatCompletionRequest(model="anthropic/claude", messages=[ChatMessage(role="user", content="hi")])
    )

    auth_headers = [call.kwargs["headers"]["Authorization"] for call in gateway._client.request.await_args_list]
    assert auth_headers == ["Bearer key-a", "Bearer key-b", "Bearer key-b"]
    paths = [call.args[1] for call in gateway._client.request.await_args_list]
    assert paths[0].endswith("/systemone")
    assert paths[2].endswith("/chat/completions")
    assert gateway._pool.status()["keys"][0]["quarantined"] is True
    assert gateway._pool.status()["keys"][1]["quarantined"] is False


def _openai_gateway(monkeypatch) -> OpenAICompatibleGateway:
    monkeypatch.setenv("K1", "key-a")
    monkeypatch.setenv("K2", "key-b")
    return OpenAICompatibleGateway(
        ProviderSettings(
            name="openai",
            type="openai_compatible",
            base_url="https://example.test/v1",
            api_key_envs=("K1", "K2"),
            acquire_delay_ms=0,
            quarantine_ttl_sec=3600,
        ),
        timeout=5.0,
    )


_OPENAI_INSUFFICIENT_QUOTA = (
    '{"error":{"message":"You exceeded your current quota.","type":"insufficient_quota",'
    '"param":null,"code":"insufficient_quota"}}'
)
_OPENAI_RATE_LIMIT = (
    '{"error":{"message":"Rate limit reached for requests.","type":"requests",'
    '"param":null,"code":"rate_limit_exceeded"}}'
)


def _quarantined(gateway: OpenAICompatibleGateway) -> list[bool]:
    return [item["quarantined"] for item in gateway._pool.status()["keys"]]


@pytest.mark.asyncio
async def test_openai_request_quarantines_key_and_failovers_on_insufficient_quota(monkeypatch):
    gateway = _openai_gateway(monkeypatch)
    exhausted = _response(429, text=_OPENAI_INSUFFICIENT_QUOTA)
    ok = _response(200, text="{}", json_body={"ok": True})
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(side_effect=[exhausted, ok])

    response = await gateway._request("POST", "/chat/completions", json={"model": "x"})

    assert response.status_code == 200
    auth_headers = [call.kwargs["headers"]["Authorization"] for call in gateway._client.request.await_args_list]
    assert auth_headers == ["Bearer key-a", "Bearer key-b"]
    assert _quarantined(gateway) == [True, False]
    assert gateway._pool.in_flight_snapshot() == [0, 0]


@pytest.mark.asyncio
async def test_openai_stream_quarantines_key_and_failovers_on_insufficient_quota(monkeypatch):
    gateway = _openai_gateway(monkeypatch)

    failed = MagicMock()
    failed.status_code = 429
    failed.aread = AsyncMock(return_value=_OPENAI_INSUFFICIENT_QUOTA.encode())
    failed.__aenter__ = AsyncMock(return_value=failed)
    failed.__aexit__ = AsyncMock(return_value=None)

    class _OkStream:
        status_code = 200

        async def aiter_bytes(self):
            yield b"data: ok\n\n"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    gateway._client = MagicMock()
    gateway._client.stream = MagicMock(side_effect=[failed, _OkStream()])

    chunks = [chunk async for chunk in gateway._stream("POST", "/responses", json={})]

    assert chunks == [b"data: ok\n\n"]
    auth_headers = [call.kwargs["headers"]["Authorization"] for call in gateway._client.stream.call_args_list]
    assert auth_headers == ["Bearer key-a", "Bearer key-b"]
    assert _quarantined(gateway) == [True, False]
    assert gateway._pool.in_flight_snapshot() == [0, 0]


@pytest.mark.asyncio
async def test_openai_request_does_not_quarantine_on_rate_limit(monkeypatch):
    gateway = _openai_gateway(monkeypatch)
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=_response(429, text=_OPENAI_RATE_LIMIT))

    result = await gateway._request("POST", "/chat/completions", json={"model": "x"})

    assert result.status_code == 429
    assert gateway._client.request.await_count == 1
    assert _quarantined(gateway) == [False, False]


@pytest.mark.asyncio
async def test_openrouter_request_does_not_quarantine_on_openai_insufficient_quota(monkeypatch):
    gateway = _openrouter_gateway(monkeypatch)
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=_response(429, text=_OPENAI_INSUFFICIENT_QUOTA))

    result = await gateway._request("POST", "/chat/completions", json={"model": "x"})

    assert result.status_code == 429
    assert gateway._client.request.await_count == 1
    assert _quarantined(gateway) == [False, False]


@pytest.mark.asyncio
async def test_openai_all_keys_out_of_credit_raise_a_credit_exhaustion_error(monkeypatch):
    gateway = _openai_gateway(monkeypatch)
    gateway._client = MagicMock()
    gateway._client.request = AsyncMock(return_value=_response(429, text=_OPENAI_INSUFFICIENT_QUOTA))

    with pytest.raises(UpstreamServiceError) as first:
        await gateway._request("POST", "/chat/completions", json={"model": "x"})
    with pytest.raises(UpstreamServiceError) as later:
        await gateway._request("POST", "/chat/completions", json={"model": "x"})

    assert gateway._client.request.await_count == 2
    assert _quarantined(gateway) == [True, True]
    for exc in (first.value, later.value):
        assert exc.status_code == 402
        assert is_key_failover_exhaustion(exc.status_code, exc.details["body"])
        assert exc.user_facing_message() == "You exceeded your current quota."
