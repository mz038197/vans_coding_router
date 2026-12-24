"""The cost of Voice Conversations in the usage of a Class: conversations in, the teacher's usage endpoint out."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.portal_use_case import PortalUseCase
from src.domain.voice_conversation_usage import VoiceConversation
from src.infrastructure.config import AuthSettings, RouterSettings
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.routers.portal_router import create_portal_router
from voice_conversation_fakes import REALTIME, REALTIME_MINI, VoiceWorld, response_created, response_done

# What one `response_done()` costs with the prices of REALTIME.
ONE_ANSWER_USD = pytest.approx(0.0072056)
START = datetime(2026, 12, 24, 4, 0, tzinfo=UTC)


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(realtime=(REALTIME, REALTIME_MINI), choice="picked")
        yield world


def get_usage(world: VoiceWorld, user: dict | None = None):
    settings = RouterSettings(
        path="router.yaml", public_url="http://testserver", auth=AuthSettings(session_secret="test-secret")
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(create_portal_router(PortalUseCase(world.repo, settings), settings))
    token, _ = world.repo.create_router_sign_in((user or world.teacher)["id"], "Test browser")
    return TestClient(app).get(f"/teacher/classes/{world.klass['id']}/usage", cookies={"vcr_portal_session": token})


def members(world: VoiceWorld) -> dict[int, dict]:
    response = get_usage(world)
    assert response.status_code == 200, response.text
    return {item["user_id"]: item for item in response.json()["items"]}


def by_sitting(item: dict) -> dict[int, dict | None]:
    return {sitting["session_id"]: sitting["voice_conversations"] for sitting in item["sessions"]}


def talk(world: VoiceWorld, model: str = REALTIME, *, key: str | None = None, ended: int) -> None:
    """One conversation with one answer. `ended`: how many conversations have ended after it."""
    with world.open(model, key=key) as ws:
        world.upstream().emit(response_created(), response_done())
        assert [ws.receive_json()["type"] for _ in range(2)] == ["response.created", "response.done"]
        ws.close()
    world.ended_rows(ended)


def store(world: VoiceWorld, name: str, *, ended: bool = True, **changes) -> None:
    row = VoiceConversation(
        conversation_id=name,
        user_id=world.student["id"],
        class_id=world.klass["id"],
        session_id=world.session["id"],
        model=REALTIME,
        started_at=START,
        conversation_cost_usd=0.0,
    )
    row = replace(row, **changes)
    if ended:
        world.repo.finish_voice_conversation(
            replace(row, ended_at=START, end_reason="client_close"), counts_as_request=True
        )
    else:
        world.repo.save_voice_conversation(row)


def cost(conversations: int, known_usd, *, unknown: int = 0, incomplete: int = 0, running: int = 0) -> dict:
    return {
        "conversations": conversations,
        "known_usd": known_usd,
        "unknown": unknown,
        "incomplete": incomplete,
        "running": running,
    }


def test_a_student_who_only_talks_is_in_the_usage_with_the_cost(world):
    talk(world, ended=1)

    student = members(world)[world.student["id"]]
    assert student["voice_conversations"] == cost(1, ONE_ANSWER_USD)
    assert by_sitting(student) == {world.session["id"]: cost(1, ONE_ANSWER_USD)}
    assert (student["total_tokens"], student["request_count"]) == (253, 1)


def test_the_cost_of_each_sitting_and_of_the_whole_class_with_captions(world):
    second = world.repo.create_class_session(world.klass["id"], world.teacher["id"], "第二堂")["id"]
    first = world.session["id"]
    store(world, "a", conversation_cost_usd=0.25, caption_cost_usd=0.05)
    store(world, "b", conversation_cost_usd=0.5)
    store(world, "c", conversation_cost_usd=1.0, caption_cost_usd=0.125, session_id=second)

    student = members(world)[world.student["id"]]
    assert student["voice_conversations"] == cost(3, pytest.approx(1.925))
    assert by_sitting(student) == {first: cost(2, pytest.approx(0.8)), second: cost(1, pytest.approx(1.125))}


def test_known_unknown_and_incomplete_costs_stay_apart(world):
    talk(world, ended=1)
    talk(world, REALTIME_MINI, ended=2)
    store(world, "captions-without-a-price", conversation_cost_usd=0.5, caption_cost_usd=None, incomplete=True)

    student = members(world)[world.student["id"]]
    assert student["voice_conversations"] == cost(3, pytest.approx(0.5072056), unknown=2, incomplete=1)


def test_a_conversation_that_runs_now_is_marked_and_has_its_cost_up_to_now(world):
    store(world, "ended", conversation_cost_usd=0.5)
    store(world, "running", conversation_cost_usd=0.25, ended=False)

    student = members(world)[world.student["id"]]
    assert student["voice_conversations"] == cost(2, pytest.approx(0.75), running=1)


def test_each_student_has_only_their_own_cost(world):
    other = world.repo.upsert_google_user("other@school.edu", "Other")
    world.repo.redeem_invite(world.session["invite_code"], other["id"])
    store(world, "a", conversation_cost_usd=0.5)

    found = members(world)
    assert found[world.student["id"]]["voice_conversations"] == cost(1, 0.5)
    silent = found[other["id"]]
    assert silent["voice_conversations"] is None
    assert by_sitting(silent) == {world.session["id"]: None}
    assert (silent["prompt_tokens"], silent["completion_tokens"], silent["total_tokens"], silent["request_count"]) == (
        0, 0, 0, 0,
    )


def test_a_personal_api_key_conversation_is_not_in_the_usage_of_the_class(world):
    world.repo.redeem_invite(world.session["invite_code"], world.teacher["id"])
    talk(world, key=world.personal_key(realtime=(REALTIME,)), ended=1)
    store(world, "personal", class_id=None, session_id=None, conversation_cost_usd=1.0)

    found = members(world)
    assert set(found) == {world.student["id"], world.teacher["id"]}
    assert [item["voice_conversations"] for item in found.values()] == [None, None]


def test_a_conversation_that_lost_its_person_does_not_break_the_usage(world):
    store(world, "before", conversation_cost_usd=0.5)
    world.repo.delete_prompt_logs_for_users([world.student["id"]])
    assert members(world)[world.student["id"]]["voice_conversations"] is None

    store(world, "after", conversation_cost_usd=0.25)
    assert members(world)[world.student["id"]]["voice_conversations"] == cost(1, 0.25)


def test_another_teacher_cannot_read_the_cost_of_the_class(world):
    store(world, "a", conversation_cost_usd=0.5)
    other = world.repo.upsert_google_user("other-teacher@school.edu", "Other")
    world.repo.update_user(other["id"], roles=["teacher"])

    response = get_usage(world, other)
    assert response.status_code in (403, 404)
    assert "voice_conversations" not in response.text
