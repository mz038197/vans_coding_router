"""Teacher Classes with `sid`: the answer also checks the Router Sign-in (ADR 0114)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.key_check_use_case import KeyCheckUseCase
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.key_check_router import create_key_check_router

CREDENTIAL = "club-booking-board-credential-0123456789"
CONTRACT_DIR = Path(__file__).resolve().parents[3] / "docs" / "contracts" / "teacher-classes"

SIGNED_OUT = {"accepted": False, "reason": "signed_out", "message": "已登出，請重新登入"}


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _example(name: str):
    return json.loads((CONTRACT_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def router(tmp_path):
    settings = RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@school.edu",),
            session_secret="test-session-secret",
            dev_auth_enabled=True,
        ),
    )
    repo = SqliteRouterRepository(settings.database.path, settings)
    app = FastAPI()
    app.include_router(
        create_key_check_router(
            KeyCheckUseCase(repo),
            {_sha256(CREDENTIAL): "club-booking-board"},
            PerMinuteRateLimiter(1000),
        )
    )
    return TestClient(app), repo


def _ask(client, body):
    return client.post("/internal/teacher-classes", json=body, headers={"Authorization": f"Bearer {CREDENTIAL}"})


def _signed_in_teacher(repo, email="teacher@school.edu", now=None):
    teacher = repo.upsert_google_user(email, "Teacher")
    repo.create_class(teacher["id"], "Mon AM", None)
    _token, sign_in = repo.create_router_sign_in(teacher["id"], "Test browser", now=now)
    return teacher, sign_in.sign_in_id


def test_a_live_router_sign_in_gets_the_same_answer_as_no_sid(router):
    client, repo = router
    teacher, sid = _signed_in_teacher(repo)

    with_sid = _ask(client, {"user_id": teacher["id"], "sid": sid})
    without_sid = _ask(client, {"user_id": teacher["id"]})

    assert with_sid.status_code == 200
    assert with_sid.json()["accepted"] is True
    assert with_sid.json() == without_sid.json()


def test_a_router_sign_in_that_signed_out_is_refused_as_signed_out(router):
    client, repo = router
    teacher, sid = _signed_in_teacher(repo)
    repo.revoke_router_sign_in(teacher["id"], sid, "user_logout")

    response = _ask(client, {"user_id": teacher["id"], "sid": sid})

    assert response.status_code == 200
    assert response.json() == SIGNED_OUT
    # Without sid the answer stays as before, for the switch (ADR 0114, Rollout).
    assert _ask(client, {"user_id": teacher["id"]}).json()["accepted"] is True


def test_a_router_sign_in_of_another_user_is_refused_as_signed_out(router):
    client, repo = router
    teacher, _ = _signed_in_teacher(repo)
    _, other_sid = _signed_in_teacher(repo, email="other@school.edu")

    response = _ask(client, {"user_id": teacher["id"], "sid": other_sid})

    assert response.json() == SIGNED_OUT


def test_a_router_sign_in_older_than_two_hours_is_refused_as_signed_out(router):
    client, repo = router
    teacher, sid = _signed_in_teacher(repo, now=datetime.now(UTC) - timedelta(hours=2, minutes=1))

    assert _ask(client, {"user_id": teacher["id"], "sid": sid}).json() == SIGNED_OUT


def test_an_unknown_sid_is_refused_as_signed_out(router):
    client, repo = router
    teacher, sid = _signed_in_teacher(repo)

    assert _ask(client, {"user_id": teacher["id"], "sid": sid + 1000}).json() == SIGNED_OUT


@pytest.mark.parametrize(
    "change",
    [{"roles": ["teacher", "admin"]}, {"status": "inactive"}],
    ids=["role change", "suspended"],
)
def test_a_role_change_or_a_suspension_ends_the_router_sign_in(router, change):
    client, repo = router
    teacher, sid = _signed_in_teacher(repo)
    repo.update_user(teacher["id"], **change)

    assert _ask(client, {"user_id": teacher["id"], "sid": sid}).json() == SIGNED_OUT


def test_a_switch_to_another_user_in_the_browser_ends_the_router_sign_in(router):
    client, repo = router
    teacher, sid = _signed_in_teacher(repo)
    repo.revoke_router_sign_in(teacher["id"], sid, "switch_user")

    assert _ask(client, {"user_id": teacher["id"], "sid": sid}).json() == SIGNED_OUT


@pytest.mark.parametrize("sid", ["12", 1.5, True, None, [1]])
def test_a_sid_that_is_not_an_integer_is_a_bad_request(router, sid):
    client, repo = router
    teacher, _ = _signed_in_teacher(repo)

    response = _ask(client, {"user_id": teacher["id"], "sid": sid})

    assert response.status_code == 400
    assert response.json() == _example("bad-request.json")


def test_the_signed_out_answer_is_the_contract_example(router):
    client, repo = router
    teacher, sid = _signed_in_teacher(repo)
    repo.revoke_router_sign_in(teacher["id"], sid, "user_logout")

    assert _ask(client, {"user_id": teacher["id"], "sid": sid}).json() == _example("signed-out.json")
