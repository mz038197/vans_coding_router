from datetime import datetime, timezone
from unittest.mock import Mock

import httpx
import pytest

from src.infrastructure.config import ProviderSettings
from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
from src.infrastructure.gateways.routing_gateway import RoutingGateway

OLLAMA_USAGE_URL = "https://ollama.com/api/usage?range=30d"
OLLAMA_ME_URL = "https://ollama.com/api/me"


def _ollama_gateway(monkeypatch, *, envs: dict[str, str], usage_client: httpx.AsyncClient):
    for name, value in envs.items():
        monkeypatch.setenv(name, value)
    return OpenAICompatibleGateway(
        ProviderSettings(
            name="ollama_cloud",
            type="openai_compatible",
            base_url="https://ollama.com/v1",
            api_key_envs=tuple(envs),
            max_concurrent_per_key=3,
        ),
        timeout=30.0,
        usage_client=usage_client,
    )


def _usage_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=2.0)


def _bearer_key(request: httpx.Request) -> str:
    auth = request.headers.get("authorization") or ""
    return auth.removeprefix("Bearer ").strip()


def _month_start() -> str:
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _usage_payload(used_usd: float) -> dict:
    return {
        "from": "2020-01-01T00:00:00Z",
        "buckets": [{"from": _month_start(), "usage_usd": used_usd}],
    }


def _account_payload() -> dict:
    return {"Plan": "pro", "renews_at": "2020-01-01T00:00:00Z", "Email": "hidden@example.com"}


def _meter_response(request: httpx.Request, used_usd: float) -> httpx.Response:
    url = str(request.url)
    if url == OLLAMA_ME_URL:
        return httpx.Response(200, json=_account_payload())
    if url == OLLAMA_USAGE_URL:
        return httpx.Response(200, json=_usage_payload(used_usd))
    return httpx.Response(404, json={"error": "unexpected"})


@pytest.mark.asyncio
async def test_overlay_attaches_included_monthly_usage_and_hides_secrets(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = _bearer_key(request)
        calls.append(key)
        used = 2.14271 if key == "secret-a" else 0.0
        return _meter_response(request, used)

    client = _usage_client(handler)
    ollama = _ollama_gateway(
        monkeypatch,
        envs={"OLLAMA_CLOUD_API_KEY": "secret-a", "OLLAMA_CLOUD_API_KEY_2": "secret-b"},
        usage_client=client,
    )
    routing = RoutingGateway({"ollama_cloud": ollama})
    snapshot = routing.pool_status()
    status = await routing.overlay_included_monthly_usage(snapshot)
    keys = status["providers"]["ollama_cloud"]["pool"]["keys"]
    meters = [item["included_monthly_usage"] for item in keys]
    assert [item["summary"] for item in meters] == ["$2.14 of $60 used", "$0 of $60 used"]
    assert all(item["resets"].startswith("Resets in ") for item in meters)
    assert "extra_usage_remaining" not in keys[0]
    assert [item["in_flight"] for item in keys] == [0, 0]
    dumped = str(status)
    assert "secret-a" not in dumped
    assert "secret-b" not in dumped
    assert "hidden@example.com" not in dumped
    assert set(calls) == {"secret-a", "secret-b"}
    await client.aclose()


@pytest.mark.asyncio
async def test_one_key_usage_error_leaves_other_key_and_in_flight(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        key = _bearer_key(request)
        if key == "secret-a":
            return httpx.Response(401, json={"error": "unauthorized"})
        return _meter_response(request, 1.5)

    client = _usage_client(handler)
    ollama = _ollama_gateway(
        monkeypatch,
        envs={"OLLAMA_CLOUD_API_KEY": "secret-a", "OLLAMA_CLOUD_API_KEY_2": "secret-b"},
        usage_client=client,
    )
    routing = RoutingGateway({"ollama_cloud": ollama})
    status = await routing.overlay_included_monthly_usage(routing.pool_status())
    keys = status["providers"]["ollama_cloud"]["pool"]["keys"]
    assert len(keys) == 2
    assert keys[0]["included_monthly_usage"] is None
    assert keys[1]["included_monthly_usage"]["summary"] == "$1.50 of $60 used"
    assert keys[0]["in_flight"] == 0
    assert keys[1]["in_flight"] == 0
    await client.aclose()


@pytest.mark.asyncio
async def test_usage_timeout_marks_only_that_key_unavailable(monkeypatch, caplog):
    caplog.set_level("INFO", logger="src.infrastructure.gateways.openai_compatible_gateway")

    def handler(request: httpx.Request) -> httpx.Response:
        if _bearer_key(request) == "secret-a":
            raise httpx.ReadTimeout("secret-a ?token=private response-body")
        return _meter_response(request, 0.5)

    client = _usage_client(handler)
    ollama = _ollama_gateway(
        monkeypatch,
        envs={"OLLAMA_CLOUD_API_KEY": "secret-a", "OLLAMA_CLOUD_API_KEY_2": "secret-b"},
        usage_client=client,
    )
    routing = RoutingGateway({"ollama_cloud": ollama})
    status = await routing.overlay_included_monthly_usage(routing.pool_status())
    keys = status["providers"]["ollama_cloud"]["pool"]["keys"]
    assert keys[0]["included_monthly_usage"] is None
    assert keys[1]["included_monthly_usage"]["summary"] == "$0.50 of $60 used"
    assert "included_monthly_usage_unavailable provider=ollama_cloud index=0 exception=ReadTimeout" in caplog.text
    for sensitive in ("secret-a", "token=private", "response-body"):
        assert sensitive not in caplog.text
    await client.aclose()


@pytest.mark.asyncio
async def test_session_only_usage_is_unavailable(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == OLLAMA_ME_URL:
            return httpx.Response(200, json=_account_payload())
        return httpx.Response(200, json={"from": "2099-01-01T00:00:00Z", "buckets": []})

    client = _usage_client(handler)
    ollama = _ollama_gateway(
        monkeypatch,
        envs={"OLLAMA_CLOUD_API_KEY": "secret-a"},
        usage_client=client,
    )
    routing = RoutingGateway({"ollama_cloud": ollama})
    status = await routing.overlay_included_monthly_usage(routing.pool_status())
    keys = status["providers"]["ollama_cloud"]["pool"]["keys"]
    assert len(keys) == 1
    assert keys[0]["included_monthly_usage"] is None
    await client.aclose()


@pytest.mark.asyncio
async def test_unset_second_key_fetches_only_configured_key(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(_bearer_key(request))
        return _meter_response(request, 0.01)

    client = _usage_client(handler)
    ollama = _ollama_gateway(
        monkeypatch,
        envs={"OLLAMA_CLOUD_API_KEY": "secret-a"},
        usage_client=client,
    )
    routing = RoutingGateway({"ollama_cloud": ollama})
    status = await routing.overlay_included_monthly_usage(routing.pool_status())
    keys = status["providers"]["ollama_cloud"]["pool"]["keys"]
    assert [item["label"] for item in keys] == ["OLLAMA_CLOUD 1"]
    assert set(calls) == {"secret-a"}
    await client.aclose()


@pytest.mark.asyncio
async def test_successful_meter_is_cached_failures_are_retried(monkeypatch):
    usage_by_call = {"secret-a": [0.07], "secret-b": [httpx.Response(401), 0.04]}
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = _bearer_key(request)
        calls.append(key)
        if str(request.url) == OLLAMA_ME_URL:
            return httpx.Response(200, json=_account_payload())
        next_value = usage_by_call[key].pop(0)
        if isinstance(next_value, httpx.Response):
            return next_value
        return httpx.Response(200, json=_usage_payload(next_value))

    client = _usage_client(handler)
    ollama = _ollama_gateway(
        monkeypatch,
        envs={"OLLAMA_CLOUD_API_KEY": "secret-a", "OLLAMA_CLOUD_API_KEY_2": "secret-b"},
        usage_client=client,
    )
    routing = RoutingGateway({"ollama_cloud": ollama})
    first = await routing.overlay_included_monthly_usage(routing.pool_status())
    second = await routing.overlay_included_monthly_usage(routing.pool_status())
    assert first["providers"]["ollama_cloud"]["pool"]["keys"][0]["included_monthly_usage"]["used_usd"] == 0.07
    assert first["providers"]["ollama_cloud"]["pool"]["keys"][1]["included_monthly_usage"] is None
    assert second["providers"]["ollama_cloud"]["pool"]["keys"][0]["included_monthly_usage"]["used_usd"] == 0.07
    assert second["providers"]["ollama_cloud"]["pool"]["keys"][1]["included_monthly_usage"]["used_usd"] == 0.04
    assert calls.count("secret-a") == 2
    assert calls.count("secret-b") == 4
    await client.aclose()


@pytest.mark.asyncio
async def test_failed_refresh_keeps_amount_updates_countdown_and_retries(monkeypatch):
    clock = Mock()
    clock.now.return_value = datetime(2026, 1, 30, tzinfo=timezone.utc)
    monkeypatch.setattr("src.infrastructure.gateways.openai_compatible_gateway.datetime", clock)
    timer = Mock()
    timer.monotonic.return_value = 0
    monkeypatch.setattr("src.infrastructure.gateways.openai_compatible_gateway.time", timer)
    replies = iter([2, None, None, 3, 4, None])

    def handler(request):
        if str(request.url) == OLLAMA_ME_URL:
            return httpx.Response(200, json=_account_payload())
        amount = next(replies)
        if amount is None:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json={
            "from": "2026-01-01T00:00:00Z",
            "buckets": [{"from": "2026-01-30T00:00:00Z", "usage_usd": amount}],
        })

    async with _usage_client(handler) as client:
        gateway = _ollama_gateway(monkeypatch, envs={"OLLAMA_CLOUD_API_KEY": "secret-a"}, usage_client=client)

        async def read_meter():
            pool = await gateway.attach_included_monthly_usage({"keys": [{"index": 0}]})
            return pool["keys"][0]["included_monthly_usage"]

        first = await read_meter()
        assert first["used_usd"] == 2
        clock.now.return_value = datetime(2026, 1, 31, tzinfo=timezone.utc)
        timer.monotonic.return_value = 86400
        fallback = await read_meter()
        assert fallback["used_usd"] == 2
        assert fallback["resets"] != first["resets"]
        assert await read_meter() == fallback
        assert (await read_meter())["used_usd"] == 3

        clock.now.return_value = datetime(2026, 1, 31, 23, 59, 59, tzinfo=timezone.utc)
        timer.monotonic.return_value = 172799
        assert (await read_meter())["used_usd"] == 4

        # The last success is only one second old, but belongs to the previous period.
        clock.now.return_value = datetime(2026, 2, 1, tzinfo=timezone.utc)
        timer.monotonic.return_value = 172800
        assert await read_meter() is None
