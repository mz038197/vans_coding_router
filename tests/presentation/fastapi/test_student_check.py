"""Student Check over HTTP: a Partner Service asks about one student in one Class Session (ADR 0109)."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.key_check_use_case import KeyCheckUseCase
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.key_check_router import create_key_check_router

MCP_CREDENTIAL = "mcp-credential-0123456789abcdef"
ROAD_TEST_CREDENTIAL = "road-test-credential-fedcba9876543210"
CONTRACT_DIR = Path(__file__).resolve().parents[3] / "docs" / "contracts" / "student-check"


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _example(name: str):
    return json.loads((CONTRACT_DIR / name).read_text(encoding="utf-8"))


def _shape(value):
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    return type(value).__name__


def _client(tmp_path, rate_limiter=None):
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
    service_tokens = {
        _sha256(MCP_CREDENTIAL): "vans-mcp-server",
        _sha256(ROAD_TEST_CREDENTIAL): "road-test",
    }
    app = FastAPI()
    limiter = rate_limiter if rate_limiter is not None else PerMinuteRateLimiter(1000)
    app.include_router(create_key_check_router(KeyCheckUseCase(repo), service_tokens, limiter))
    return TestClient(app), repo


def _student_check(client, body, credential=MCP_CREDENTIAL):
    headers = {"Authorization": f"Bearer {credential}"} if credential is not None else {}
    return client.post("/internal/student-check", json=body, headers=headers)


def _joined_student(repo, session_at=None):
    """A student who joined one sitting. A sitting that has not started is not redeemable, so its key is issued."""
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "Demo", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1", session_at=session_at)
    if session_at is None:
        redeemed = repo.redeem_invite_with_nickname(session["invite_code"], "07王小明")
        student_id = repo.verify_api_key_context(redeemed["api_key"]).user_id
    else:
        student_id = repo.upsert_google_user("student@gmail.com", "Student")["id"]
        repo.issue_session_key(student_id, session["id"])
    return int(student_id), klass, session


def _sid(repo, user_id):
    """A live Router Sign-in of the user: the `sid` that a website keeps (ADR 0114)."""
    _token, sign_in = repo.create_router_sign_in(user_id, "Test browser")
    return sign_in.sign_in_id


def _body(repo, student_id, session):
    return {"student_id": student_id, "class_session_id": session["id"], "sid": _sid(repo, student_id)}


def test_a_student_of_the_sitting_is_accepted_with_the_key_check_fields(tmp_path):
    client, repo = _client(tmp_path)
    student_id, klass, session = _joined_student(repo)

    response = _student_check(client, _body(repo, student_id, session))

    assert response.status_code == 200
    assert response.json() == {
        "accepted": True,
        "kind": "classroom",
        "student_id": student_id,
        "class_id": klass["id"],
        "class_session_id": session["id"],
        "display_name": "07王小明",
    }
    assert _shape(response.json()) == _shape(_example("accepted.json"))


INVALID = {"accepted": False, "reason": "invalid", "message": "無效的 API 金鑰"}
DISABLED = {"accepted": False, "reason": "disabled", "message": "無效的 API 金鑰"}
EXPIRED = {"accepted": False, "reason": "expired", "message": "API 金鑰已過期，請至 Portal 重新取得邀請碼"}
NOT_STARTED = {"accepted": False, "reason": "not_started", "message": "課堂尚未開始，請在開始時間後再使用"}


def test_a_student_who_never_joined_the_sitting_is_refused_as_invalid(tmp_path):
    client, repo = _client(tmp_path)
    _, klass, session = _joined_student(repo)
    other_session = repo.create_class_session(klass["id"], klass["teacher_id"], "Week 2")
    outsider = repo.upsert_google_user("outsider@gmail.com", "Outsider")
    repo.redeem_invite(other_session["invite_code"], outsider["id"])

    response = _student_check(client, _body(repo, outsider["id"], session))

    assert response.status_code == 200
    assert response.json() == INVALID


def test_a_class_session_that_does_not_exist_is_refused_as_invalid(tmp_path):
    client, repo = _client(tmp_path)
    student_id, _, session = _joined_student(repo)
    body = {"student_id": student_id, "class_session_id": 999999, "sid": _sid(repo, student_id)}

    assert _student_check(client, body).json() == INVALID


def test_a_student_that_does_not_exist_is_refused_as_signed_out(tmp_path):
    # No Router Sign-in belongs to an unknown student, so the sid check refuses first (ADR 0114).
    client, repo = _client(tmp_path)
    student_id, _, session = _joined_student(repo)
    body = {"student_id": 999999, "class_session_id": session["id"], "sid": _sid(repo, student_id)}

    assert _student_check(client, body).json() == _example("signed-out.json")


def test_a_disabled_student_is_refused_as_disabled(tmp_path):
    client, repo = _client(tmp_path)
    student_id, _, session = _joined_student(repo)
    repo.update_user(student_id, status="inactive")

    assert _student_check(client, _body(repo, student_id, session)).json() == DISABLED


def test_a_student_of_an_ended_sitting_is_refused_as_expired_as_in_the_contract_example(tmp_path):
    client, repo = _client(tmp_path)
    student_id, klass, session = _joined_student(repo)
    repo.update_class_session(klass["id"], session["id"], status="ended")

    response = _student_check(client, _body(repo, student_id, session))

    assert response.status_code == 200
    assert response.json() == EXPIRED == _example("refused.json")


def test_a_student_of_an_ended_class_is_refused_as_expired(tmp_path):
    client, repo = _client(tmp_path)
    student_id, klass, session = _joined_student(repo)
    repo.set_class_status(klass["id"], "ended")

    assert _student_check(client, _body(repo, student_id, session)).json() == EXPIRED


def test_a_student_of_a_sitting_not_yet_started_is_refused_as_not_started(tmp_path):
    client, repo = _client(tmp_path)
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    student_id, _, session = _joined_student(repo, session_at=tomorrow)

    assert _student_check(client, _body(repo, student_id, session)).json() == NOT_STARTED


def test_the_answer_carries_no_key(tmp_path):
    client, repo = _client(tmp_path)
    student_id, _, session = _joined_student(repo)

    response = _student_check(client, _body(repo, student_id, session))

    assert repo.classroom_api_key(student_id, session["id"]) not in response.text
    assert "vcr_sk_" not in response.text


def test_a_body_without_three_integer_ids_is_the_contract_400(tmp_path):
    client, _ = _client(tmp_path)
    headers = {"Authorization": f"Bearer {MCP_CREDENTIAL}"}
    bodies = [
        b"not json",
        b"[1, 2]",
        b"{}",
        b'{"student_id": 1}',
        b'{"class_session_id": 2}',
        b'{"student_id": "1", "class_session_id": 2}',
        b'{"student_id": 1, "class_session_id": 2.5}',
        b'{"student_id": true, "class_session_id": 2}',
        b'{"student_id": 1, "class_session_id": null}',
        b'{"student_id": 1, "class_session_id": 2}',
        b'{"student_id": 1, "class_session_id": 2, "sid": "3"}',
        b'{"student_id": 1, "class_session_id": 2, "sid": null}',
        b"",
        b"\xff\xfe",
    ]

    for body in bodies:
        response = client.post("/internal/student-check", content=body, headers=headers)
        assert response.status_code == 400
        assert response.json() == _example("bad-request.json")


def test_a_missing_or_wrong_service_credential_is_the_contract_401(tmp_path):
    client, repo = _client(tmp_path)
    student_id, _, session = _joined_student(repo)
    api_key = repo.classroom_api_key(student_id, session["id"])

    calls = [
        _student_check(client, _body(repo, student_id, session), credential=None),
        _student_check(client, _body(repo, student_id, session), credential="wrong-credential"),
        _student_check(client, _body(repo, student_id, session), credential=api_key),
        client.post(
            "/internal/student-check",
            json=_body(repo, student_id, session),
            headers={"Authorization": f"Basic {MCP_CREDENTIAL}"},
        ),
    ]

    for response in calls:
        assert response.status_code == 401
        assert response.json() == _example("unauthorized.json")


def test_each_partner_service_may_ask_about_any_student(tmp_path):
    client, repo = _client(tmp_path)
    student_id, _, session = _joined_student(repo)

    assert _student_check(client, _body(repo, student_id, session), credential=ROAD_TEST_CREDENTIAL).json()["accepted"]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _error_records(caplog):
    return [record for record in caplog.records if record.levelno >= logging.ERROR]


def test_the_student_check_and_the_key_check_share_one_limit_per_partner_service(tmp_path):
    client, _ = _client(tmp_path, PerMinuteRateLimiter(3, clock=FakeClock()))
    headers = {"Authorization": f"Bearer {MCP_CREDENTIAL}"}
    body = {"student_id": 1, "class_session_id": 2, "sid": 3}
    client.post("/internal/key-check", json={"api_key": "vcr_sk_unknown"}, headers=headers)
    client.post("/internal/student-check", json=body, headers=headers)
    client.post("/internal/key-check", json={"api_key": "vcr_sk_unknown"}, headers=headers)

    over = client.post("/internal/student-check", json=body, headers=headers)

    assert over.status_code == 429
    assert over.json() == _example("rate-limited.json")
    assert client.post("/internal/key-check", json={"api_key": "x"}, headers=headers).status_code == 429
    assert _student_check(client, body, credential=ROAD_TEST_CREDENTIAL).status_code == 200


def test_the_limit_frees_up_a_minute_later(tmp_path):
    clock = FakeClock()
    client, _ = _client(tmp_path, PerMinuteRateLimiter(1, clock=clock))
    body = {"student_id": 1, "class_session_id": 2, "sid": 3}
    _student_check(client, body)
    assert _student_check(client, body).status_code == 429

    clock.now += 60

    assert _student_check(client, body).status_code == 200


def test_each_refused_call_sends_one_error_signal_naming_only_the_service(tmp_path, caplog):
    client, _ = _client(tmp_path, PerMinuteRateLimiter(1, clock=FakeClock()))
    body = {"student_id": 1234, "class_session_id": 789, "sid": 9001}
    with caplog.at_level(logging.ERROR, logger="src"):
        _student_check(client, body)
        assert _error_records(caplog) == []

        _student_check(client, body)
        _student_check(client, body)

    records = _error_records(caplog)
    assert len(records) == 2
    message = records[0].getMessage()
    assert records[0].name.startswith("src.")
    assert "vans-mcp-server" in message
    assert MCP_CREDENTIAL not in message
    assert records[0].exc_info is None
