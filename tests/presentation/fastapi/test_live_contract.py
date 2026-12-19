"""Live Calls through the HTTP API, with a fake OpenAI behind the real gateway (ADR 0115)."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from fastapi import FastAPI

from fakes import FakeLLMGateway, FakeRequestLogger
from live_fakes import (
    AUDIO_ANSWER,
    AUDIO_OFFER,
    LIVE_KEY,
    LIVE_KEY_ENV,
    VIDEO_ANSWER,
    VIDEO_OFFER,
    VIDEO_SECTION,
    Clock,
    FakeOpenAILive,
)
from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.application.use_cases.live_use_case import LiveUseCase
from src.domain.entities.auth import AuthContext
from src.domain.errors import LiveUserRequiredError
from src.domain.ports.live_gateway import LiveOffer
from src.infrastructure.config import DatabaseSettings, LiveSettings, ProviderSettings, RouterSettings
from src.infrastructure.gateways.openai_live import OpenAILiveGateway
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router
from src.presentation.fastapi.routers.live_router import create_live_router

pytestmark = pytest.mark.asyncio

LIVE = "openai@gpt-live-1.2"
OTHER_LIVE = "openai@gpt-live-1.1"
TEXT = "openrouter@text"
START = "/v1/live/sessions"


def _document(*live_ids: str) -> list[dict]:
    return [{"models": [{"id": TEXT, "name": "T"}, *({"id": i, "name": i, "liveShelf": True} for i in live_ids)]}]


class World:
    """One router with its database, its clock and its fake OpenAI."""

    def __init__(self, tmp_path, *, per_user: float | None = 60, site: float | None = 600, key_env: str = LIVE_KEY_ENV):
        self.clock = Clock()
        self.openai = FakeOpenAILive()
        settings = RouterSettings(
            database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive"))
        )
        self.repo = SqliteRouterRepository(settings.database.path, settings)
        self.limits = LiveSettings(monthly_minutes_per_user=per_user, monthly_minutes_site=site)
        self.key_env = key_env
        self._classes = 0
        self.boot()

    def boot(self) -> None:
        """Start the router process: new memory, same database."""
        provider = ProviderSettings(
            name="openai", type="openai_compatible", base_url="https://api.openai.com/v1", live_api_key_env=self.key_env
        )
        gateway = OpenAILiveGateway(
            provider, identifier_secret="s", transport=self.openai.transport(), connect=self.openai.connect
        )
        api = ApiUseCase(gateway=FakeLLMGateway(), api_key_repo=self.repo, logger=FakeRequestLogger())

        async def sleep(seconds: float) -> None:
            self.clock.advance(seconds)
            await asyncio.sleep(0.001)

        self.live = LiveUseCase(
            api,
            self.repo,
            self.limits,
            gateway,
            clock=self.clock,
            sleep=sleep,
            start_limiter=PerMinuteRateLimiter(5, clock=lambda: self.clock.now.timestamp()),
            close_wait_seconds=1,
        )
        app = FastAPI()
        register_error_handlers(app)
        app.add_middleware(ApiKeyMiddleware, auth_use_case=AuthUseCase(api_key_repo=self.repo))
        app.include_router(create_api_router(api))
        app.include_router(create_live_router(self.live, api))
        self._http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://router"
        )

    def personal_key(self, email: str = "owner@school.edu", live: tuple[str, ...] = (LIVE,)) -> str:
        user = self.repo.upsert_google_user(email, email)
        self.repo.save_router_model_template(user["id"], _document(*live))
        return self.repo.issue_long_lived_key(user["id"])

    def sitting(self, *live: str, choice: str | None = "picked") -> dict:
        self._classes += 1
        teacher = self.repo.upsert_google_user("teacher@school.edu", "Teacher")
        self.repo.update_user(teacher["id"], roles=["teacher"])
        klass = self.repo.create_class(teacher["id"], f"Class {self._classes}", None)
        session = self.repo.create_class_session(klass["id"], teacher["id"], "Week 1")
        self.repo.update_class_session(
            klass["id"], session["id"], session_chat_language_models=_document(*live), classroom_model_choice=choice
        )
        return {"class_id": klass["id"], "session_id": session["id"], "invite": session["invite_code"]}

    def uncheck(self, sitting: dict) -> None:
        self.repo.update_class_session(
            sitting["class_id"], sitting["session_id"], session_chat_language_models=_document()
        )

    def student_key(self, sitting: dict, email: str = "student@school.edu") -> str:
        return self.repo.redeem_invite(sitting["invite"], self.user_id(email))["api_key"]

    def user_id(self, email: str) -> int:
        return self.repo.upsert_google_user(email, email)["id"]

    async def post(self, path: str, key: str, body: dict | None = None) -> httpx.Response:
        return await self._http.post(path, json=body, headers={"Authorization": f"Bearer {key}"})

    async def get(self, path: str, key: str) -> httpx.Response:
        return await self._http.get(path, headers={"Authorization": f"Bearer {key}"})

    async def start(self, key: str, *, model: str = LIVE, sdp: str = AUDIO_OFFER, **fields) -> httpx.Response:
        return await self.post(START, key, {"model": model, "sdp": sdp, **fields})

    async def started(self, key: str, **fields) -> dict:
        response = await self.start(key, **fields)
        assert response.status_code == 201, response.text
        return response.json()

    async def heartbeat(self, key: str, call: dict) -> httpx.Response:
        return await self.post(f"{START}/{call['call_id']}/heartbeat", key)

    async def close(self, key: str, call: dict) -> httpx.Response:
        return await self.post(f"{START}/{call['call_id']}/close", key)

    async def run(self, seconds: int, *beats: tuple[str, dict]) -> None:
        """Let time pass: a check every 5 seconds, and a Heartbeat every 15 for each named call."""
        for step in range(5, seconds + 1, 5):
            self.clock.advance(5)
            if step % 15 == 0:
                for key, call in beats:
                    await self.heartbeat(key, call)
            await self.sweep()

    async def sweep(self) -> None:
        await self.live.sweep()
        await self.settle()

    async def settle(self) -> None:
        await asyncio.gather(*self.live._ending.values())

    def row(self, call: dict):
        return self.repo.get_live_call(call["call_id"])


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    return World(tmp_path)


def _code(response: httpx.Response) -> tuple[int, str | None]:
    return response.status_code, response.json()["error"]["code"]


# Who may start a call


async def test_a_personal_key_and_a_classroom_key_start_a_call(world):
    sitting = world.sitting(LIVE)
    personal = await world.started(world.personal_key())
    student = await world.started(world.student_key(sitting))

    assert personal["model"] == LIVE
    assert personal["sdp"] == AUDIO_ANSWER
    assert personal["can_send_video"] is False
    assert personal["heartbeat_interval_seconds"] == 15
    assert personal["call_id"] != student["call_id"]
    mine, theirs = world.row(personal), world.row(student)
    assert (mine.class_id, mine.session_id) == (None, None)
    assert (theirs.class_id, theirs.session_id) == (sitting["class_id"], sitting["session_id"])
    assert theirs.user_id == world.user_id("student@school.edu")
    assert (mine.upstream_session_id, mine.key_env) == ("live_1", LIVE_KEY_ENV)


async def test_an_unchecked_shelf_refuses_both_keys_before_openai(world):
    for key in (world.personal_key(live=()), world.student_key(world.sitting())):
        assert _code(await world.start(key)) == (403, "live_disabled")
        assert _code(await world.start(key, model="vcr-auto")) == (403, "live_disabled")
        assert (await world.get("/v1/live/models", key)).json()["data"] == []
    assert world.openai.starts == []


async def test_an_automatic_class_takes_only_vcr_auto_and_a_picked_class_only_its_models(world):
    automatic = world.student_key(world.sitting(LIVE, choice="automatic"))
    picked = world.student_key(world.sitting(LIVE), "other@school.edu")

    assert (await world.start(automatic)).status_code == 403
    assert (await world.started(automatic, model="vcr-auto"))["model"] == LIVE
    assert (await world.start(picked, model="vcr-auto")).status_code == 403
    assert (await world.start(picked, model=OTHER_LIVE)).status_code == 403
    assert (await world.started(picked))["model"] == LIVE


async def test_the_list_follows_the_shelf_and_the_text_list_leaves_live_out(world):
    key = world.student_key(world.sitting(LIVE))
    assert [m["id"] for m in (await world.get("/v1/live/models", key)).json()["data"]] == [LIVE]
    assert LIVE not in [m["id"] for m in (await world.get("/v1/models", key)).json()["data"]]


async def test_a_model_of_another_provider_is_not_supported(world):
    key = world.personal_key(live=("openrouter@some/live",))
    assert _code(await world.start(key, model="openrouter@some/live")) == (400, "live_not_supported")
    assert world.openai.starts == []


async def test_a_bad_key_gets_401_and_a_key_with_no_user_cannot_start(world):
    assert (await world.start("vcr_sk_wrong")).status_code == 401
    with pytest.raises(LiveUserRequiredError):
        await world.live.start(AuthContext(user_id=None, email=None, name=None), LiveOffer(model=LIVE, sdp=AUDIO_OFFER))
    assert world.openai.starts == []


@pytest.mark.parametrize(("per_user", "site"), [(None, 10), (10, None), (None, None)])
async def test_live_is_off_while_a_limit_is_not_set(tmp_path, monkeypatch, per_user, site):
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    world = World(tmp_path, per_user=per_user, site=site)
    assert _code(await world.start(world.personal_key())) == (503, "live_unavailable")


async def test_live_is_off_without_its_own_key(world, monkeypatch):
    monkeypatch.delenv(LIVE_KEY_ENV)
    monkeypatch.setenv("OPENAI_API_KEY", "another-key")
    assert _code(await world.start(world.personal_key())) == (503, "live_unavailable")


# What a start accepts


@pytest.mark.parametrize(
    "extra",
    [
        {"delegation": {"type": "client"}},
        {"store": True},
        {"wake_policy": {}},
        {"input": [{"role": "developer", "content": [{"type": "input_text", "text": "x"}]}]},
        {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "x"}]}]},
        {"input": [{"role": "user", "content": [{"type": "input_text", "text": "x" * 32_001}]}]},
        {"instructions": "x" * 20_001},
        {"voice": {"id": "x"}},
        {"sdp": "x" * 65_537},
        {"sdp": VIDEO_SECTION},
    ],
)
async def test_a_start_refuses_other_fields_and_bad_values(world, extra):
    response = await world.post(START, world.personal_key(), {"model": LIVE, "sdp": AUDIO_OFFER, **extra})
    assert _code(response) == (400, "invalid_live_request")
    assert response.json()["error"]["param"] == next(iter(extra))
    assert "xxx" not in response.text
    assert world.openai.starts == []


async def test_a_start_refuses_a_body_that_is_too_large(world):
    response = await world.start(world.personal_key(), instructions="x" * 600_000)
    assert _code(response) == (413, "live_request_too_large")


async def test_a_start_passes_the_earlier_conversation_on(world):
    history = [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "hello"}]},
    ]
    await world.started(world.personal_key(), input=history, instructions="be kind", voice="marin")
    session = world.openai.starts[0]["session"]
    assert session["input"] == history
    assert (session["instructions"], session["audio"]) == ("be kind", {"output": {"voice": "marin"}})


async def test_a_sixth_start_within_a_minute_is_refused(world):
    key = world.personal_key()
    for _ in range(5):
        await world.started(key)
    assert _code(await world.start(key)) == (429, "live_rate_limited")
    await world.run(60)
    assert (await world.start(key)).status_code == 201


# Video


@pytest.mark.parametrize(
    ("offer", "answer", "video"),
    [
        (AUDIO_OFFER, AUDIO_ANSWER, False),
        (VIDEO_OFFER, VIDEO_ANSWER, True),
        (VIDEO_OFFER, AUDIO_ANSWER + VIDEO_SECTION.replace("video 9", "video 0"), False),
        (VIDEO_OFFER, "unreadable", True),
        (AUDIO_OFFER, "unreadable", False),
    ],
    ids=["audio", "video", "video-refused", "unreadable", "audio-unreadable"],
)
async def test_a_student_may_offer_video_and_the_answer_decides(world, offer, answer, video):
    world.openai.answer = answer
    call = await world.started(world.student_key(world.sitting(LIVE)), sdp=offer)
    assert call["can_send_video"] is video
    assert world.row(call).video is video
    assert world.openai.starts[0]["transport"]["sdp"] == offer


async def test_a_change_from_audio_to_video_gives_two_calls_with_their_own_rates(world):
    key = world.personal_key()
    audio = await world.started(key)
    await world.run(60, (key, audio))
    world.openai.closed_seconds, world.openai.answer = 60, VIDEO_ANSWER
    video = await world.started(key, sdp=VIDEO_OFFER)
    assert (world.row(audio).reason, world.row(audio).seconds) == ("replaced_by_new_call", 60)
    assert world.openai.closed_sessions == ["live_1"]

    await world.run(60, (key, video))
    assert (await world.close(key, video)).status_code == 200
    usage = (await world.get("/v1/live/usage", key)).json()
    assert usage == {
        "month": "2026-12",
        "actual_seconds": 120,
        "converted_minutes": 2.4,
        "monthly_limit_minutes": 60,
    }


# Heartbeats


async def test_a_call_with_heartbeats_is_not_ended_for_its_length(world):
    key = world.personal_key()
    call = await world.started(key)
    await world.run(1800, (key, call))
    assert not world.row(call).ended
    reply = (await world.heartbeat(key, call)).json()
    assert reply["remaining_seconds"] == 1800
    assert world.openai.closed_sessions == []


async def test_a_call_with_no_report_is_told_to_close_within_60_seconds(world):
    call = await world.started(world.personal_key())
    await world.run(40)
    assert world.openai.closed_sessions == []
    await world.run(15)
    assert world.openai.closed_sessions == ["live_1"]
    row = world.row(call)
    assert (row.reason, row.seconds, row.estimated) == ("heartbeat_timeout", 20, False)


async def test_after_a_restart_a_call_has_45_seconds_to_report_again(world):
    mine, theirs = world.personal_key(), world.personal_key("b@school.edu")
    kept, lost = await world.started(mine), await world.started(theirs)
    world.clock.advance(600)
    world.boot()
    await world.run(40, (mine, kept))
    assert not world.row(lost).ended
    await world.run(20, (mine, kept))
    assert world.row(lost).reason == "heartbeat_timeout"
    assert not world.row(kept).ended


async def test_an_end_that_a_restart_interrupted_goes_on(world):
    key = world.personal_key()
    call = await world.started(key)
    world.repo.request_live_call_close(call["call_id"], "client_close", world.clock())
    world.boot()
    await world.sweep()
    assert world.row(call).ended
    assert world.openai.closed_sessions == ["live_1"]


async def test_an_unchecked_model_ends_the_call_at_the_next_report(world):
    sitting = world.sitting(LIVE)
    key = world.student_key(sitting)
    call = await world.started(key)
    world.uncheck(sitting)
    await world.run(15, (key, call))
    assert world.row(call).reason == "model_unchecked"
    assert world.openai.closed_sessions == ["live_1"]


async def test_a_report_in_an_automatic_class_is_accepted(world):
    key = world.student_key(world.sitting(LIVE, choice="automatic"))
    call = await world.started(key, model="vcr-auto")
    assert (await world.heartbeat(key, call)).status_code == 200


async def test_a_key_that_is_no_longer_valid_ends_the_call_within_60_seconds(world):
    key = world.personal_key()
    call = await world.started(key)
    world.personal_key()  # A new Personal API Key replaces the old one.
    assert (await world.heartbeat(key, call)).status_code == 401
    await world.run(55, (key, call))
    assert world.row(call).ended


async def test_a_call_of_another_person_is_not_found(world):
    call = await world.started(world.personal_key())
    other = world.personal_key("other@school.edu")
    assert _code(await world.heartbeat(other, call)) == (404, "live_call_not_found")
    assert _code(await world.close(other, call)) == (404, "live_call_not_found")
    assert not world.row(call).ended


# Ends


async def test_a_close_can_be_repeated(world):
    key = world.personal_key()
    call = await world.started(key)
    first, second = await world.close(key, call), await world.close(key, call)
    assert first.json() == second.json() == {"call_id": call["call_id"], "status": "closed"}
    assert world.openai.closed_sessions == ["live_1"]
    assert (world.row(call).seconds, world.row(call).estimated) == (20, False)
    assert _code(await world.heartbeat(key, call)) == (409, "live_call_ended")


async def test_openais_own_reason_is_stored(world):
    key = world.personal_key()
    call = await world.started(key)
    world.openai.closed_reason = "expired"
    await world.close(key, call)
    assert world.row(call).reason == "expired"


@pytest.mark.parametrize("gone", [True, False])
async def test_seconds_that_openai_does_not_give_are_estimated_and_marked(world, gone):
    key = world.personal_key()
    call = await world.started(key)
    await world.run(30, (key, call))
    world.openai.attach_status = 404 if gone else None
    world.openai.closed_seconds = None
    await world.close(key, call)
    row = world.row(call)
    assert (row.seconds, row.estimated, row.reason) == (75, True, "client_close")


async def test_a_failed_end_is_retried_and_reported_once_after_5_minutes(world, caplog):
    key = world.personal_key()
    call = await world.started(key)
    world.openai.attach_status = 503
    sleeps = []
    real_sleep = world.live._sleep

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if sum(sleeps) > 900:
            world.openai.attach_status = None
        await real_sleep(seconds)

    world.live._sleep = sleep
    with caplog.at_level(logging.WARNING, logger="src"):
        await world.close(key, call)
        await world.settle()

    assert sleeps[:7] == [1, 2, 4, 8, 16, 32, 60]
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert errors[0].name.startswith("src.")
    assert call["call_id"] in errors[0].getMessage() and "HTTP 503" in errors[0].getMessage()
    assert world.row(call).ended
    assert not world.row(call).estimated


async def test_a_call_that_cannot_be_recorded_is_ended(world, monkeypatch):
    key = world.personal_key()

    def broken(call):
        raise RuntimeError("no database")

    monkeypatch.setattr(world.repo, "add_live_call", broken)
    assert (await world.start(key)).status_code == 500
    await world.settle()
    assert world.openai.closed_sessions == ["live_1"]


# Monthly limits


async def test_a_video_call_has_its_remaining_seconds_divided_and_ends_when_they_are_used(tmp_path, monkeypatch):
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    world = World(tmp_path, per_user=7, site=100)
    world.openai.answer = VIDEO_ANSWER
    key = world.personal_key()
    call = await world.started(key, sdp=VIDEO_OFFER)
    # 420 converted seconds are 300 seconds of video.
    assert call["remaining_seconds"] == 300
    await world.run(285, (key, call))
    assert not world.row(call).ended
    world.openai.closed_seconds = 300
    await world.run(15)
    assert world.row(call).reason == "user_monthly_limit"
    assert _code(await world.start(key)) == (429, "live_user_monthly_limit")


async def test_a_report_after_the_last_minute_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    world = World(tmp_path, per_user=1, site=100)
    key = world.personal_key()
    call = await world.started(key)
    for _ in range(3):
        world.clock.advance(15)
        assert (await world.heartbeat(key, call)).status_code == 200
    world.clock.advance(15)
    assert _code(await world.heartbeat(key, call)) == (429, "live_user_monthly_limit")
    await world.settle()
    assert world.openai.closed_sessions == ["live_1"]


async def test_the_site_limit_counts_running_calls_and_ends_every_call(tmp_path, monkeypatch):
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    world = World(tmp_path, per_user=60, site=2)
    first, second = world.personal_key("a@school.edu"), world.personal_key("b@school.edu")
    a, b = await world.started(first), await world.started(second)
    world.openai.closed_seconds = 60
    await world.run(60, (first, a), (second, b))
    assert (world.row(a).reason, world.row(b).reason) == ("site_monthly_limit", "site_monthly_limit")
    assert _code(await world.start(world.personal_key("c@school.edu"))) == (429, "live_site_monthly_limit")


async def test_less_than_15_seconds_left_cannot_start(tmp_path, monkeypatch):
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    world = World(tmp_path, per_user=0.3, site=100)
    key = world.personal_key()
    # 18 converted seconds are 18 of audio, but only 12 of video.
    assert _code(await world.start(key, sdp=VIDEO_OFFER)) == (429, "live_user_monthly_limit")
    assert (await world.start(key)).status_code == 201


async def test_two_classes_and_the_personal_key_add_up_for_one_person(world):
    keys = [
        world.student_key(world.sitting(LIVE)),
        world.student_key(world.sitting(LIVE)),
        world.personal_key("student@school.edu"),
    ]
    world.openai.closed_seconds = 600
    for key in keys:
        await world.close(key, await world.started(key))
    assert (await world.get("/v1/live/usage", keys[0])).json()["converted_minutes"] == 30


async def test_a_new_month_in_taiwan_starts_from_zero(world):
    key = world.personal_key()
    world.openai.closed_seconds = 3600
    await world.close(key, await world.started(key))
    assert _code(await world.start(key)) == (429, "live_user_monthly_limit")
    world.clock.advance(13 * 24 * 3600)
    assert (await world.get("/v1/live/usage", key)).json()["actual_seconds"] == 0
    assert (await world.start(key)).status_code == 201


# Records and secrets


async def test_a_start_adds_one_usage_record_with_no_tokens_and_no_prompt_log(world):
    sitting = world.sitting(LIVE)
    await world.started(world.student_key(sitting))
    with world.repo._connect() as conn:
        usage = [tuple(r) for r in conn.execute(
            "SELECT class_id, session_id, model, api_endpoint, total_tokens FROM token_usage"
        )]
        logs = conn.execute("SELECT COUNT(*) AS n FROM prompt_logs").fetchone()["n"]
    assert usage == [(sitting["class_id"], sitting["session_id"], LIVE, START, 0)]
    assert logs == 0


async def test_no_secret_reaches_a_reply_a_log_or_the_database(world, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    key = world.personal_key()
    world.openai.events_before_close = [
        json.dumps({"type": "session.output_audio.delta", "delta": "AUDIO-BYTES"}),
        json.dumps({"type": "session.delegation.video.delta", "delta": "VIDEO-BYTES"}),
    ]
    replies = []
    history = [{"role": "user", "content": [{"type": "input_text", "text": "SECRET-HISTORY"}]}]
    start = await world.start(key, instructions="SECRET-INSTRUCTIONS", input=history)
    replies.append(start.text)
    replies.append((await world.heartbeat(key, start.json())).text)
    replies.append((await world.close(key, start.json())).text)
    assert world.row(start.json()).seconds == 20
    for status, code in ((401, "invalid_api_key"), (400, "bad_request")):
        world.openai.start_error = (status, {"error": {"message": f"{LIVE_KEY} SECRET-INSTRUCTIONS", "code": code}})
        replies.append((await world.start(key, instructions="SECRET-INSTRUCTIONS")).text)

    stored = b"".join(path.read_bytes() for path in tmp_path.rglob("router.db*")).decode("latin-1")
    seen = caplog.text + stored + "".join(replies)
    for secret in (LIVE_KEY, "SECRET-INSTRUCTIONS", "SECRET-HISTORY", "SECRET-SNAPSHOT", "AUDIO-BYTES", "VIDEO-BYTES"):
        assert secret not in seen
    assert "m=audio" not in caplog.text + stored


async def test_an_idle_router_does_not_read_the_database(world, monkeypatch):
    await world.sweep()
    monkeypatch.setattr(world.repo, "list_open_live_calls", lambda: pytest.fail("the database was read"))
    await world.sweep()


async def test_the_starter_has_no_live_model_and_a_new_class_copies_the_owners_template(world):
    def live_ids(email: str) -> list[str]:
        owner = world.repo.upsert_google_user(email, email)
        world.repo.update_user(owner["id"], roles=["teacher"])
        klass = world.repo.create_class(owner["id"], "Demo", None)
        session = world.repo.create_class_session(klass["id"], owner["id"], "Week 1")
        return world.repo.get_shelf_model_ids(session["id"], "liveShelf")

    assert live_ids("starter@school.edu") == []
    world.personal_key("template@school.edu")
    assert live_ids("template@school.edu") == [LIVE]


# Faults and starts at the same moment


async def test_a_database_error_does_not_stop_the_check(world, monkeypatch):
    call = await world.started(world.personal_key())
    real = world.repo.list_open_live_calls

    def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(world.repo, "list_open_live_calls", broken)
    with pytest.raises(RuntimeError):
        await world.live.sweep()
    monkeypatch.setattr(world.repo, "list_open_live_calls", real)
    await world.run(55)
    assert world.row(call).ended


async def test_a_check_during_a_start_does_not_lose_the_new_call(world, monkeypatch):
    real = world.repo.add_live_call

    def add_after_a_check(call):
        # The check runs after the router knows of the start but before the row is there.
        asyncio.run_coroutine_threadsafe(world.live.sweep(), loop).result(5)
        real(call)

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(world.repo, "add_live_call", add_after_a_check)
    call = await world.started(world.personal_key())
    await world.run(55)
    assert world.row(call).ended


async def test_a_call_with_exactly_15_seconds_left_gets_them(tmp_path, monkeypatch):
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    world = World(tmp_path, per_user=0.25, site=100)
    call = await world.started(world.personal_key())
    assert call["remaining_seconds"] == 15
    await world.run(10)
    assert not world.row(call).ended
    await world.run(5)
    assert world.row(call).reason == "user_monthly_limit"


async def test_starts_at_the_same_moment_share_the_last_site_seconds(tmp_path, monkeypatch):
    monkeypatch.setenv(LIVE_KEY_ENV, LIVE_KEY)
    world = World(tmp_path, per_user=60, site=0.5)
    keys = [world.personal_key(f"s{n}@school.edu") for n in range(6)]
    codes = sorted(r.status_code for r in await asyncio.gather(*(world.start(key) for key in keys)))
    assert codes == [201, 201, 429, 429, 429, 429]


async def test_an_unsupported_first_model_does_not_end_the_running_call(world):
    key = world.personal_key()
    call = await world.started(key)
    user = world.user_id("owner@school.edu")
    world.repo.save_router_model_template(user, _document("openrouter@some/live", LIVE))
    assert _code(await world.start(key, model="vcr-auto")) == (400, "live_not_supported")
    assert not world.row(call).ended


async def test_a_failing_end_still_alarms_after_a_restart(world, caplog):
    key = world.personal_key()
    call = await world.started(key)
    world.repo.request_live_call_close(call["call_id"], "client_close", world.clock())
    world.clock.advance(400)
    world.openai.attach_status = 503
    world.boot()

    async def sleep(_: float) -> None:
        world.openai.attach_status = None

    world.live._sleep = sleep
    with caplog.at_level(logging.ERROR, logger="src"):
        await world.sweep()
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1
    assert world.row(call).ended
