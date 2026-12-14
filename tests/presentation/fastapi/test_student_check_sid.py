"""Student Check with `sid`: the answer also checks the Router Sign-in (ADR 0114)."""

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
from src.domain.entities.auth import SIGN_IN_NICKNAME
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.key_check_router import create_key_check_router

CREDENTIAL = "road-test-credential-fedcba9876543210"
CONTRACT_DIR = Path(__file__).resolve().parents[3] / "docs" / "contracts" / "student-check"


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
        create_key_check_router(KeyCheckUseCase(repo), {_sha256(CREDENTIAL): "road-test"}, PerMinuteRateLimiter(1000))
    )
    return TestClient(app), repo


def _student_check(client, body):
    return client.post("/internal/student-check", json=body, headers={"Authorization": f"Bearer {CREDENTIAL}"})


def _signed_in_student(repo, now=None):
    """A nickname student who joined one sitting and holds a Router Sign-in."""
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "Demo", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    redeemed = repo.redeem_invite_with_nickname(session["invite_code"], "07王小明")
    student_id = int(repo.verify_api_key_context(redeemed["api_key"]).user_id)
    _token, sign_in = repo.create_router_sign_in(student_id, "Test browser", now=now, sign_in_method=SIGN_IN_NICKNAME)
    return student_id, session, sign_in.sign_in_id, teacher


def test_a_live_router_sign_in_is_accepted(router):
    client, repo = router
    student_id, session, sid, _ = _signed_in_student(repo)

    response = _student_check(client, {"student_id": student_id, "class_session_id": session["id"], "sid": sid})

    assert response.status_code == 200
    assert response.json()["accepted"] is True


def test_a_request_without_sid_is_a_bad_request(router):
    client, repo = router
    student_id, session, _, _ = _signed_in_student(repo)

    response = _student_check(client, {"student_id": student_id, "class_session_id": session["id"]})

    assert response.status_code == 400
    assert response.json() == _example("bad-request.json")


def test_a_router_sign_in_that_signed_out_is_refused_as_signed_out(router):
    client, repo = router
    student_id, session, sid, _ = _signed_in_student(repo)
    repo.revoke_router_sign_in(student_id, sid, "user_logout")

    response = _student_check(client, {"student_id": student_id, "class_session_id": session["id"], "sid": sid})

    assert response.status_code == 200
    assert response.json() == _example("signed-out.json")


def test_a_router_sign_in_of_another_user_is_refused_as_signed_out(router):
    client, repo = router
    student_id, session, _, teacher = _signed_in_student(repo)
    _token, teachers_sign_in = repo.create_router_sign_in(teacher["id"], "Teacher browser")

    response = _student_check(
        client, {"student_id": student_id, "class_session_id": session["id"], "sid": teachers_sign_in.sign_in_id}
    )

    assert response.json() == _example("signed-out.json")


def test_a_router_sign_in_older_than_two_hours_is_refused_as_signed_out(router):
    client, repo = router
    student_id, session, sid, _ = _signed_in_student(repo, now=datetime.now(UTC) - timedelta(hours=2, minutes=1))

    response = _student_check(client, {"student_id": student_id, "class_session_id": session["id"], "sid": sid})

    assert response.json() == _example("signed-out.json")


def test_signed_out_has_the_same_format_as_the_other_refusals(router):
    client, repo = router
    student_id, session, sid, _ = _signed_in_student(repo)
    repo.revoke_router_sign_in(student_id, sid, "user_device_revoke")

    signed_out = _student_check(client, {"student_id": student_id, "class_session_id": session["id"], "sid": sid})

    assert set(signed_out.json()) == set(_example("refused.json"))
    assert signed_out.json()["accepted"] is False


@pytest.mark.parametrize("sid", ["12", True, None])
def test_a_sid_that_is_not_an_integer_is_a_bad_request(router, sid):
    client, repo = router
    student_id, session, _, _ = _signed_in_student(repo)

    response = _student_check(client, {"student_id": student_id, "class_session_id": session["id"], "sid": sid})

    assert response.status_code == 400
    assert response.json() == _example("bad-request.json")
