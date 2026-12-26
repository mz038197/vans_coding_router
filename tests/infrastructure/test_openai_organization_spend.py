import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from src.infrastructure.config import ProviderSettings, load_router_settings, settings_summary
from src.infrastructure.gateways import openai_organization_spend
from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
from src.infrastructure.gateways.routing_gateway import RoutingGateway

COSTS_PATH = "/v1/organization/costs"
LIMIT_PATH = "/v1/organization/spend_limit"
FAKE_ADMIN_KEY = "fake-admin-secret"
CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def _bucket(*values, currency="usd") -> dict:
    return {
        "object": "bucket",
        "results": [{"amount": {"value": value, "currency": currency}} for value in values],
    }


def _costs(*buckets, next_page=None) -> dict:
    return {"object": "page", "data": list(buckets), "has_more": next_page is not None, "next_page": next_page}


def _limit(cents) -> dict:
    return {
        "object": "organization.spend_limit",
        "threshold_amount": cents,
        "currency": "USD",
        "interval": "month",
        "enforcement": {"status": "inactive"},
    }


class FakeOpenAI:
    """OpenAI's organization endpoints with made-up replies; it records each request."""

    def __init__(self, *, costs, limit):
        self.replies = {COSTS_PATH: costs, LIMIT_PATH: limit}
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies[request.url.path]
        if callable(reply):
            reply = reply(request)
        if asyncio.iscoroutine(reply):
            reply = await reply
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json=reply)

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


@pytest.fixture
def routing_for(monkeypatch):
    def build(fake: FakeOpenAI, *, admin_key: str = FAKE_ADMIN_KEY) -> RoutingGateway:
        monkeypatch.setenv("OPENAI_API_KEY", "fake-pool-a")
        monkeypatch.setenv("OPENAI_API_KEY_2", "fake-pool-b")
        monkeypatch.setenv("OPENAI_ADMIN_KEY", admin_key)
        gateway = OpenAICompatibleGateway(
            ProviderSettings(
                name="openai",
                base_url="https://api.openai.com/v1",
                api_key_envs=("OPENAI_API_KEY", "OPENAI_API_KEY_2"),
                admin_api_key_env="OPENAI_ADMIN_KEY",
            ),
            usage_client=httpx.AsyncClient(transport=httpx.MockTransport(fake)),
        )
        return RoutingGateway({"openai": gateway})

    return build


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(openai_organization_spend, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


async def _keys(routing: RoutingGateway) -> list[dict]:
    status = await routing.overlay_organization_monthly_spend(routing.pool_status())
    assert "fake-" not in str(status)
    return status["providers"]["openai"]["pool"]["keys"]


@pytest.mark.asyncio
async def test_the_first_key_shows_the_spend_and_the_limit_of_the_organization(routing_for):
    fake = FakeOpenAI(costs=_costs(_bucket(1.5, 0.25), _bucket(), _bucket("10.5")), limit=_limit(10000))

    first, second = await _keys(routing_for(fake))

    assert first["organization_monthly_spend"] == {
        "used_usd": 12.25,
        "limit_usd": 100.0,
        "summary": "$12.25 of $100",
    }
    # The second key can be of another account, so the spend is not on its tile.
    assert "organization_monthly_spend" not in second
    assert {request.headers["authorization"] for request in fake.requests} == {f"Bearer {FAKE_ADMIN_KEY}"}
    assert {request.method for request in fake.requests} == {"GET"}


@pytest.mark.asyncio
async def test_the_spend_starts_at_the_first_of_the_month_in_utc_and_reads_every_page(routing_for):
    def costs(request: httpx.Request) -> dict:
        if request.url.params.get("page") == "p2":
            return _costs(_bucket(2))
        return _costs(_bucket(1), next_page="p2")

    fake = FakeOpenAI(costs=costs, limit=_limit(500))

    first, _ = await _keys(routing_for(fake))

    assert first["organization_monthly_spend"]["summary"] == "$3 of $5"
    asked = [request.url.params for request in fake.requests if request.url.path == COSTS_PATH]
    start = datetime.fromtimestamp(int(asked[0]["start_time"]), timezone.utc)
    assert (start.day, start.hour, start.minute, start.second) == (1, 0, 0, 0)
    assert 0 <= (datetime.now(timezone.utc) - start).days <= 31
    assert asked[0]["limit"] == "31"
    assert asked[1]["start_time"] == asked[0]["start_time"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [httpx.Response(404, json={}), httpx.ConnectError("down"), _limit(None)])
async def test_without_a_readable_limit_only_the_spend_shows(routing_for, limit):
    first, _ = await _keys(routing_for(FakeOpenAI(costs=_costs(_bucket(12)), limit=limit)))

    assert first["organization_monthly_spend"] == {"used_usd": 12.0, "limit_usd": None, "summary": "$12"}


@pytest.mark.asyncio
async def test_a_month_with_no_costs_yet_is_zero(routing_for):
    first, _ = await _keys(routing_for(FakeOpenAI(costs=_costs(), limit=_limit(10000))))

    assert first["organization_monthly_spend"]["summary"] == "$0 of $100"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "costs",
    [
        httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {FAKE_ADMIN_KEY}"}}),
        httpx.ConnectError(f"bad header {FAKE_ADMIN_KEY}"),
        httpx.Response(200, text="not json"),
        _costs(_bucket(5, currency="eur")),
        _costs(_bucket(None)),
        {"data": "?"},
        lambda request: httpx.Response(500) if "page" in request.url.params else _costs(_bucket(1), next_page="p2"),
        # A cursor that never ends must not become an endless read.
        lambda request: _costs(_bucket(1), next_page="again"),
    ],
)
async def test_a_failed_read_keeps_the_tile_and_never_shows_the_key(routing_for, caplog, costs):
    caplog.set_level(logging.DEBUG)
    fake = FakeOpenAI(costs=costs, limit=_limit(10000))
    routing = routing_for(fake)

    first, second = await _keys(routing)
    asked = len(fake.requests)
    await _keys(routing)

    assert first.pop("organization_monthly_spend") is None
    assert {**first, "index": 1, "label": second["label"]} == second
    assert FAKE_ADMIN_KEY not in caplog.text
    assert f"openai_organization_document_unavailable path={COSTS_PATH.removeprefix('/v1')} reason=" in caplog.text
    # The page asks every 5 seconds: a failure is not sent to OpenAI again each time.
    assert len(fake.requests) == asked


@pytest.mark.asyncio
async def test_a_key_that_cannot_be_a_header_is_a_failed_read(routing_for, caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeOpenAI(costs=_costs(_bucket(1)), limit=_limit(10000))

    first, _ = await _keys(routing_for(fake, admin_key="fake-admin-金鑰"))

    assert first["organization_monthly_spend"] is None
    assert "fake-admin" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("admin_key", ["", "  \n"])
async def test_without_an_admin_key_nothing_is_asked_and_the_keys_do_not_change(routing_for, admin_key):
    fake = FakeOpenAI(costs=_costs(_bucket(1)), limit=_limit(10000))
    routing = routing_for(fake, admin_key=admin_key)

    assert await _keys(routing) == routing.pool_status()["providers"]["openai"]["pool"]["keys"]
    assert fake.requests == []


OLD = (_costs(_bucket(1)), _limit(10000))
NEW = (_costs(_bucket(50)), _limit(10000))
NO_LIMIT = (_costs(_bucket(1)), httpx.Response(500))
NO_COSTS = (httpx.Response(500), _limit(10000))
MINUTE = 60


# The numbers are the rows of the table on VC-271. Rows 1, 2, 12 and 13 have their own tests.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "age", "after", "shown", "shown_next", "asks_again"),
    [
        pytest.param(OLD, 5 * MINUTE - 1, NEW, "$1 of $100", "$1 of $100", False, id="3-complete-fresh"),
        pytest.param(OLD, 5 * MINUTE, NEW, "$1 of $100", "$50 of $100", True, id="4-complete-old"),
        pytest.param(OLD, 15 * MINUTE, NEW, "$50 of $100", "$50 of $100", True, id="5-complete-too-old"),
        pytest.param(NO_LIMIT, MINUTE - 1, NEW, "$1", "$1", False, id="6-no-limit-fresh"),
        pytest.param(NO_LIMIT, MINUTE, NEW, "$1", "$50 of $100", True, id="7-no-limit-old"),
        pytest.param(NO_LIMIT, 15 * MINUTE, NEW, "$50 of $100", "$50 of $100", True, id="8-no-limit-too-old"),
        pytest.param(NO_COSTS, MINUTE - 1, NEW, None, None, False, id="9-failed-fresh"),
        pytest.param(NO_COSTS, MINUTE, NEW, "$50 of $100", "$50 of $100", True, id="10-failed-old"),
        pytest.param(OLD, 5 * MINUTE, NO_COSTS, "$1 of $100", None, True, id="11-old-then-failed"),
    ],
)
async def test_what_a_refresh_shows_after_an_earlier_read(
    routing_for, clock, before, age, after, shown, shown_next, asks_again
):
    async def summary() -> str | None:
        first, _ = await _keys(routing)
        return (first["organization_monthly_spend"] or {}).get("summary")

    fake = FakeOpenAI(costs=before[0], limit=before[1])
    routing = routing_for(fake)
    await summary()
    fake.replies = {COSTS_PATH: after[0], LIMIT_PATH: after[1]}
    clock.now += age

    assert await summary() == shown
    await asyncio.sleep(0.05)
    assert await summary() == shown_next
    assert sorted(fake.paths()) == sorted([COSTS_PATH, LIMIT_PATH] * (2 if asks_again else 1))


@pytest.mark.asyncio
async def test_a_number_too_old_does_not_show_while_a_slow_read_runs(routing_for, clock, monkeypatch):
    answer = asyncio.Event()

    async def slow() -> dict:
        await answer.wait()
        return _costs(_bucket(50))

    fake = FakeOpenAI(costs=_costs(_bucket(1)), limit=_limit(10000))
    routing = routing_for(fake)
    await _keys(routing)
    fake.replies[COSTS_PATH] = lambda request: slow()
    clock.now += 15 * MINUTE
    monkeypatch.setattr(openai_organization_spend, "FIRST_READ_WAIT_SEC", 0.01)

    waiting, _ = await _keys(routing)
    answer.set()
    monkeypatch.setattr(openai_organization_spend, "FIRST_READ_WAIT_SEC", 5)
    later, _ = await _keys(routing)

    assert waiting["organization_monthly_spend"] is None
    assert later["organization_monthly_spend"]["summary"] == "$50 of $100"


@pytest.mark.asyncio
async def test_a_slow_read_does_not_hold_the_panel_and_shows_later(routing_for, monkeypatch):
    monkeypatch.setattr(openai_organization_spend, "FIRST_READ_WAIT_SEC", 0.01)
    answer = asyncio.Event()

    async def slow() -> dict:
        await answer.wait()
        return _costs(_bucket(7))

    fake = FakeOpenAI(costs=lambda request: slow(), limit=_limit(10000))
    routing = routing_for(fake)

    waiting, _ = await _keys(routing)
    answer.set()
    monkeypatch.setattr(openai_organization_spend, "FIRST_READ_WAIT_SEC", 5)
    later, _ = await _keys(routing)

    assert waiting["organization_monthly_spend"] is None
    assert later["organization_monthly_spend"]["summary"] == "$7 of $100"
    assert fake.paths().count(COSTS_PATH) == 1


@pytest.mark.asyncio
async def test_the_spend_of_last_month_does_not_show_in_a_new_month(routing_for, monkeypatch):
    now = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)
    monkeypatch.setattr(openai_organization_spend, "utc_now", lambda: now)
    december = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
    fake = FakeOpenAI(
        costs=lambda request: _costs(_bucket(90 if int(request.url.params["start_time"]) == december else 1)),
        limit=_limit(10000),
    )
    routing = routing_for(fake)

    old, _ = await _keys(routing)
    now = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
    new, _ = await _keys(routing)

    assert old["organization_monthly_spend"]["summary"] == "$90 of $100"
    assert new["organization_monthly_spend"]["summary"] == "$1 of $100"


@pytest.mark.asyncio
async def test_shutdown_stops_a_read_that_still_runs(routing_for, monkeypatch):
    monkeypatch.setattr(openai_organization_spend, "FIRST_READ_WAIT_SEC", 0.01)
    stopped = []

    async def hang() -> dict:
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)

    routing = routing_for(FakeOpenAI(costs=lambda request: hang(), limit=_limit(10000)))
    await _keys(routing)

    await routing.shutdown()

    assert stopped == [True]


@pytest.mark.parametrize("name", ["router.prod.yaml", "router.example.yaml", "router.stg.example.yaml"])
def test_each_config_names_the_admin_key_variable_and_the_summary_hides_the_key(monkeypatch, name):
    monkeypatch.setenv("OPENAI_ADMIN_KEY", FAKE_ADMIN_KEY)

    settings = load_router_settings(str(CONFIG_DIR / name))

    assert settings.providers["openai"].admin_api_key_env == "OPENAI_ADMIN_KEY"
    assert FAKE_ADMIN_KEY not in str(settings) + str(settings_summary(settings))
