"""Class Session Status over HTTP: a Partner Service asks whether one Class Session is in progress,
and its status (ADR 0102, ADR 0104)."""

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
CONTRACT_DIR = Path(__file__).resolve().parents[3] / "docs" / "contracts" / "class-session-status"
NOW = datetime(2026, 11, 5, 10, 0, tzinfo=UTC)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _example(name: str):
    return json.loads((CONTRACT_DIR / name).read_text(encoding="utf-8"))


def _client(tmp_path):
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
            KeyCheckUseCase(repo, clock=lambda: NOW),
            {_sha256(CREDENTIAL): "club-booking-board"},
            PerMinuteRateLimiter(1000),
        )
    )
    return TestClient(app), repo


def _ask(client, body, credential=CREDENTIAL):
    headers = {"Authorization": f"Bearer {credential}"} if credential is not None else {}
    return client.post("/internal/class-session-status", json=body, headers=headers)


def _class(repo, name="Mon AM"):
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    return repo.create_class(teacher["id"], name, None)


def _sitting(repo, klass, starts_in_hours, ends_in_hours, name="Today"):
    return repo.create_class_session(
        klass["id"],
        klass["teacher_id"],
        name,
        session_at=(NOW + timedelta(hours=starts_in_hours)).isoformat(),
        expires_at=(NOW + timedelta(hours=ends_in_hours)).isoformat(),
    )


def test_a_class_session_in_progress_is_answered_yes_with_its_class(tmp_path):
    client, repo = _client(tmp_path)
    klass = _class(repo)
    live = _sitting(repo, klass, -1, 1)

    response = _ask(client, {"class_session_id": live["id"]})

    assert response.status_code == 200
    assert response.json() == {
        "in_progress": True,
        "status": "in_progress",
        "class_session_id": live["id"],
        "class_id": klass["id"],
    }


@pytest.mark.parametrize(
    ("starts_in_hours", "ends_in_hours", "status"),
    [(1, 3, "upcoming"), (-3, -1, "ended"), (-2, 0, "ended")],
    ids=["not started (未開始)", "ended", "ends exactly now"],
)
def test_a_class_session_outside_its_window_is_answered_no_with_its_status(
    tmp_path, starts_in_hours, ends_in_hours, status
):
    client, repo = _client(tmp_path)
    sitting = _sitting(repo, _class(repo), starts_in_hours, ends_in_hours)

    response = _ask(client, {"class_session_id": sitting["id"]})

    assert response.status_code == 200
    assert response.json() == {"in_progress": False, "status": status, "class_session_id": sitting["id"]}


@pytest.mark.parametrize(("starts_in_hours", "ends_in_hours"), [(-1, 1), (1, 3)], ids=["in its window", "未開始"])
def test_a_class_session_is_ended_when_its_class_has_ended(tmp_path, starts_in_hours, ends_in_hours):
    client, repo = _client(tmp_path)
    klass = _class(repo)
    sitting = _sitting(repo, klass, starts_in_hours, ends_in_hours)
    repo.set_class_status(klass["id"], "ended")

    assert _ask(client, {"class_session_id": sitting["id"]}).json() == {
        "in_progress": False,
        "status": "ended",
        "class_session_id": sitting["id"],
    }


def test_a_class_session_in_its_window_is_answered_no_after_its_class_end_date(tmp_path):
    client, repo = _client(tmp_path)
    klass = _class(repo)
    live = _sitting(repo, klass, -1, 1)
    with repo._connect() as conn:
        conn.execute(
            "UPDATE classes SET ends_at = ? WHERE id = ?",
            ((NOW - timedelta(minutes=1)).isoformat(), klass["id"]),
        )

    assert repo.get_class(klass["id"])["status"] == "active"
    assert _ask(client, {"class_session_id": live["id"]}).json() == {
        "in_progress": False,
        "status": "ended",
        "class_session_id": live["id"],
    }


def test_an_unknown_class_session_gets_the_same_answer_as_an_ended_one(tmp_path):
    client, repo = _client(tmp_path)
    over = _sitting(repo, _class(repo), -3, -1)

    unknown = _ask(client, {"class_session_id": 99999})
    ended = _ask(client, {"class_session_id": over["id"]})

    assert unknown.status_code == ended.status_code == 200
    assert unknown.json() == {"in_progress": False, "status": "ended", "class_session_id": 99999}
    assert {**unknown.json(), "class_session_id": over["id"]} == ended.json()


def test_the_answer_agrees_with_teacher_classes_for_the_same_class_session(tmp_path):
    client, repo = _client(tmp_path)
    klass = _class(repo)
    sittings = [_sitting(repo, klass, start, end, name) for start, end, name in
                [(-170, -168, "Last week"), (-1, 1, "Today"), (23, 25, "Tomorrow")]]
    _token, sign_in = repo.create_router_sign_in(klass["teacher_id"], "Test browser")
    teacher_classes = client.post(
        "/internal/teacher-classes",
        json={"user_id": klass["teacher_id"], "sid": sign_in.sign_in_id},
        headers={"Authorization": f"Bearer {CREDENTIAL}"},
    ).json()
    listed = {s["id"]: s["status"] for c in teacher_classes["classes"] for s in c["class_sessions"]}

    answered = {s["id"]: _ask(client, {"class_session_id": s["id"]}).json() for s in sittings}

    assert {i: a["status"] for i, a in answered.items()} == listed == {
        sittings[0]["id"]: "ended",
        sittings[1]["id"]: "in_progress",
        sittings[2]["id"]: "upcoming",
    }
    assert {i for i, a in answered.items() if a["in_progress"]} == {sittings[1]["id"]}


@pytest.mark.parametrize(
    "header",
    [None, "Bearer wrong-credential", f"Basic {CREDENTIAL}", "Bearer ", CREDENTIAL],
)
def test_missing_or_wrong_service_credential_gets_the_teacher_classes_401(tmp_path, header):
    client, repo = _client(tmp_path)
    live = _sitting(repo, _class(repo), -1, 1)
    headers = {"Authorization": header} if header is not None else {}

    response = client.post("/internal/class-session-status", json={"class_session_id": live["id"]}, headers=headers)
    teacher_classes = client.post("/internal/teacher-classes", json={"user_id": 1}, headers=headers)

    assert response.status_code == 401
    assert response.json() == teacher_classes.json() == _example("unauthorized.json")


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b"{}",
        b'{"class_session_id": "301"}',
        b'{"class_session_id": true}',
        b'{"class_session_id": 3.01}',
        b'{"user_id": 301}',
        b"\xff",
    ],
)
def test_unreadable_body_gets_a_fixed_400(tmp_path, body):
    client, _ = _client(tmp_path)

    response = client.post(
        "/internal/class-session-status",
        content=body,
        headers={"Authorization": f"Bearer {CREDENTIAL}", "Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json() == _example("bad-request.json")


def _shape(value):
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    return type(value).__name__


def test_answers_match_the_contract_examples(tmp_path):
    client, repo = _client(tmp_path)
    klass = _class(repo)
    sittings = {
        "in-progress.json": _sitting(repo, klass, -1, 1),
        "upcoming.json": _sitting(repo, klass, 1, 3),
        "ended.json": _sitting(repo, klass, -3, -1),
    }

    for name, sitting in sittings.items():
        answer = _ask(client, {"class_session_id": sitting["id"]}).json()
        example = _example(name)
        assert _shape(answer) == _shape(example), name
        assert answer["in_progress"] is example["in_progress"], name
        assert answer["status"] == example["status"], name
