import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.logging.message_preview import without_images
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router
from fakes import FakeLLMGateway, FakeRequestLogger

CHAT_BODY = {
    "model": "ollama_cloud@minimax-m3:cloud",
    "messages": [{"role": "user", "content": "hello"}],
}


def _sqlite_api_client(tmp_path) -> tuple[TestClient, SqliteRouterRepository, FakeLLMGateway]:
    settings = RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(session_secret="test-secret"),
    )
    repo = SqliteRouterRepository(settings.database.path, settings)
    gateway = FakeLLMGateway()
    gateway.nonstream_response = {
        **gateway.nonstream_response,
        "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
    }
    logger = FakeRequestLogger()
    auth_use_case = AuthUseCase(api_key_repo=repo)
    api_use_case = ApiUseCase(gateway=gateway, api_key_repo=repo, logger=logger)
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(ApiKeyMiddleware, auth_use_case=auth_use_case)
    app.include_router(create_api_router(api_use_case))
    return TestClient(app), repo, gateway


def _prompt_log_count(repo: SqliteRouterRepository, teacher_id: int, class_id: int, session_id: int) -> int:
    return len(
        repo.list_prompt_logs(
            teacher_id,
            class_id,
            session_id=session_id,
            limit=100,
        )
    )


def _student_in_session(repo: SqliteRouterRepository) -> tuple[dict, dict, dict, dict, dict[str, str]]:
    """A teacher's class with one sitting open to any model, and a student who joined it."""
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
    student_key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    return teacher, klass, session, student, {"Authorization": f"Bearer {student_key}"}


def test_session_prompt_logging_skips_db_when_disabled(tmp_path):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    teacher, klass, session, student, headers = _student_in_session(repo)

    assert repo.is_prompt_logging_enabled(session["id"]) is True

    enabled = client.post("/v1/chat/completions", headers=headers, json=CHAT_BODY)
    assert enabled.status_code == 200
    assert _prompt_log_count(repo, teacher["id"], klass["id"], session["id"]) == 1
    logs = repo.list_prompt_logs(teacher["id"], klass["id"], session_id=session["id"], limit=1)
    assert logs[0]["total_tokens"] == 33
    assert "hello" in logs[0]["message_preview"]

    repo.update_class_session(klass["id"], session["id"], prompt_logging_enabled=False)
    assert repo.is_prompt_logging_enabled(session["id"]) is False

    disabled = client.post("/v1/chat/completions", headers=headers, json=CHAT_BODY)
    assert disabled.status_code == 200
    assert _prompt_log_count(repo, teacher["id"], klass["id"], session["id"]) == 1

    usage = repo.class_usage(teacher["id"], klass["id"])
    student_usage = next(row for row in usage if row["user_id"] == student["id"])
    # Token Usage is recorded whether or not prompt logging is on.
    assert student_usage["total_tokens"] == 66

    repo.update_class_session(klass["id"], session["id"], prompt_logging_enabled=True)

    reenabled = client.post("/v1/chat/completions", headers=headers, json=CHAT_BODY)
    assert reenabled.status_code == 200
    assert _prompt_log_count(repo, teacher["id"], klass["id"], session["id"]) == 2


def test_prompt_log_records_the_caller_ip_fly_reports(tmp_path):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    teacher, klass, session, _student, headers = _student_in_session(repo)

    behind_fly = client.post(
        "/v1/chat/completions",
        headers={**headers, "Fly-Client-IP": "203.0.113.7"},
        json=CHAT_BODY,
    )
    direct = client.post("/v1/chat/completions", headers=headers, json=CHAT_BODY)

    assert behind_fly.status_code == 200
    assert direct.status_code == 200
    logs = repo.list_prompt_logs(teacher["id"], klass["id"], session_id=session["id"], limit=10)
    assert sorted(log["client_ip"] for log in logs) == ["203.0.113.7", "testclient"]


def test_stream_still_completes_when_the_prompt_log_cannot_be_written(tmp_path, monkeypatch, caplog):
    client, repo, gateway = _sqlite_api_client(tmp_path)
    teacher, klass, _session, student, headers = _student_in_session(repo)

    def broken_log_prompt(**_kwargs):
        raise RuntimeError("prompt_logs is unavailable")

    monkeypatch.setattr(repo, "log_prompt", broken_log_prompt)

    response = client.post("/v1/chat/completions", headers=headers, json={**CHAT_BODY, "stream": True})

    assert response.status_code == 200
    assert response.content == b"".join(gateway.stream_chunks)
    assert any(
        record.levelname == "ERROR" and "prompt log" in record.getMessage().lower() for record in caplog.records
    )
    # Token Usage is written before the Prompt Log, so the failure loses only the log.
    student_usage = next(row for row in repo.class_usage(teacher["id"], klass["id"]) if row["user_id"] == student["id"])
    assert student_usage["request_count"] == 1


IMAGE_BYTES = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"
IMAGE_URL = f"data:image/png;base64,{IMAGE_BYTES}"
CHAT_IMAGE = {"type": "image_url", "image_url": {"url": IMAGE_URL}}
RESPONSES_IMAGE = {"type": "input_image", "image_url": IMAGE_URL}


def _chat_call(*content):
    parts = [{"type": "text", "text": part} if isinstance(part, str) else CHAT_IMAGE for part in content]
    return "/v1/chat/completions", {"model": CHAT_BODY["model"], "messages": [{"role": "user", "content": parts}]}


def _responses_call(*content):
    parts = [{"type": "input_text", "text": part} if isinstance(part, str) else RESPONSES_IMAGE for part in content]
    return "/v1/responses", {"model": CHAT_BODY["model"], "input": [{"role": "user", "content": parts}]}


def _stored_log(repo: SqliteRouterRepository) -> dict:
    """The one stored Prompt Log, with every column, so that no column can hide an image."""
    with repo._connect() as conn:
        rows = conn.execute("SELECT * FROM prompt_logs").fetchall()
    assert len(rows) == 1
    return dict(rows[0])


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("call", [_chat_call, _responses_call])
def test_prompt_log_keeps_the_text_and_a_stand_in_for_each_image(tmp_path, call, stream):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    path, body = call("這是", object(), "什麼動物？")

    response = client.post(path, headers=headers, json={**body, "stream": stream})

    assert response.status_code == 200
    log = _stored_log(repo)
    assert IMAGE_BYTES not in str(log)
    for column in ("raw_prompt", "final_prompt", "message_preview", "messages_json"):
        text = log[column]
        assert text.index("這是") < text.index("（圖片，未儲存）") < text.index("什麼動物？"), column


@pytest.mark.parametrize("call", [_chat_call, _responses_call])
def test_prompt_log_of_a_message_with_only_an_image_shows_the_stand_in(tmp_path, call):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    path, body = call(object())

    assert client.post(path, headers=headers, json=body).status_code == 200

    log = _stored_log(repo)
    assert IMAGE_BYTES not in str(log)
    assert log["message_preview"] == "（圖片，未儲存）"
    assert json.loads(log["messages_json"])[0] == {"role": "user", "content": "（圖片，未儲存）"}


@pytest.mark.parametrize("call", [_chat_call, _responses_call])
def test_personal_prompt_log_does_not_store_an_image(tmp_path, call):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    repo.update_user(teacher["id"], roles=["teacher"])
    key = repo.issue_long_lived_key(teacher["id"])
    path, body = call("這是什麼？", object())

    response = client.post(path, headers={"Authorization": f"Bearer {key}"}, json=body)

    assert response.status_code == 200
    log = _stored_log(repo)
    assert log["session_id"] is None
    assert IMAGE_BYTES not in str(log)
    assert log["message_preview"].split() == ["這是什麼？", "（圖片，未儲存）"]


def test_the_model_still_receives_the_image(tmp_path):
    client, repo, gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)

    for call in (_chat_call, _responses_call):
        path, body = call("這是什麼？", object())
        assert client.post(path, headers=headers, json=body).status_code == 200

    assert gateway.last_nonstream_req.messages[0].content[1] == CHAT_IMAGE
    assert gateway.last_responses_body["input"][0]["content"][1] == RESPONSES_IMAGE


@pytest.mark.parametrize("call", [_chat_call, _responses_call])
def test_preview_keeps_the_stand_in_beside_a_tagged_question(tmp_path, call):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    path, body = call("<context>檔案</context><userRequest>這是什麼？</userRequest>", object())

    assert client.post(path, headers=headers, json=body).status_code == 200

    assert _stored_log(repo)["message_preview"] == "這是什麼？\n（圖片，未儲存）"


def test_prompt_log_replaces_an_image_written_inside_text(tmp_path):
    """A tool result, a tool call or a reply can carry an image as a data URL inside its text."""
    client, repo, gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    gateway.nonstream_response["choices"][0]["message"]["content"] = f"![貓]({IMAGE_URL}) 畫好了"
    call = {"id": "c1", "type": "function", "function": {"name": "show", "arguments": json.dumps({"url": IMAGE_URL})}}
    messages = [
        {"role": "user", "content": "拍照"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"url": IMAGE_URL, "ok": True})},
    ]

    response = client.post(
        "/v1/chat/completions", headers=headers, json={"model": CHAT_BODY["model"], "messages": messages}
    )

    assert response.status_code == 200
    log = _stored_log(repo)
    assert IMAGE_BYTES not in str(log)
    logged = json.loads(log["messages_json"])
    assert json.loads(logged[1]["tool_calls"][0]["function"]["arguments"]) == {"url": "（圖片，未儲存）"}
    assert json.loads(logged[2]["content"]) == {"url": "（圖片，未儲存）", "ok": True}
    assert logged[3]["content"] == "![貓](（圖片，未儲存）) 畫好了"


LONG_IMAGE_BYTES = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB" * 6


@pytest.mark.parametrize(
    ("tool_result", "expected"),
    [
        (f'{{"url":"data:image\\/png;base64,{IMAGE_BYTES}"}}', '{"url":"（圖片，未儲存）"}'),
        (f'[{{"type":"image","data":"{LONG_IMAGE_BYTES}"}}]', '[{"type":"image","data":"（圖片，未儲存）"}]'),
        (f"/9j/{LONG_IMAGE_BYTES} 完成", "（圖片，未儲存） 完成"),
        (f"data:image/png;base64,{LONG_IMAGE_BYTES}\n{LONG_IMAGE_BYTES}\n完成", "（圖片，未儲存）\n完成"),
        ("寫法是 data:image/png;base64, 開頭", "寫法是 data:image/png;base64, 開頭"),
        ("iVBORw0KGgo 是 PNG 的開頭", "iVBORw0KGgo 是 PNG 的開頭"),
    ],
    ids=["escaped-slash", "part-as-json-text", "bare-jpeg", "wrapped-lines", "only-the-url-start", "only-the-png-start"],
)
def test_prompt_log_of_a_tool_result_replaces_only_image_content(tmp_path, tool_result, expected):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    messages = [{"role": "user", "content": "拍照"}, {"role": "tool", "tool_call_id": "c1", "content": tool_result}]

    response = client.post(
        "/v1/chat/completions", headers=headers, json={"model": CHAT_BODY["model"], "messages": messages}
    )

    assert response.status_code == 200
    assert json.loads(_stored_log(repo)["messages_json"])[1]["content"] == expected


@pytest.mark.parametrize("stream", [False, True])
def test_prompt_log_keeps_the_reply_text_after_a_large_image(tmp_path, stream):
    client, repo, gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    reply = f"前文 data:image/png;base64,{'A' * 200_000} 後文"
    gateway.nonstream_response["choices"][0]["message"]["content"] = reply
    chunk = {"choices": [{"index": 0, "delta": {"content": reply}}]}
    gateway.stream_chunks = [f"data: {json.dumps(chunk)}\n\n".encode(), b"data: [DONE]\n\n"]

    response = client.post("/v1/chat/completions", headers=headers, json={**CHAT_BODY, "stream": stream})

    assert response.status_code == 200
    assert _stored_log(repo)["response_preview"] == "前文 （圖片，未儲存） 後文"


@pytest.mark.parametrize("call", [_chat_call, _responses_call])
def test_preview_of_a_long_question_still_shows_the_stand_in(tmp_path, call):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    path, body = call("長" * 600, object())

    assert client.post(path, headers=headers, json=body).status_code == 200

    preview = _stored_log(repo)["message_preview"]
    assert preview.startswith("長長長")
    assert preview.endswith("\n（圖片，未儲存）")
    assert len(preview) <= 500


def test_a_long_run_of_backslashes_does_not_slow_the_log_down():
    text = "\\" * 200_000

    started = time.perf_counter()

    assert without_images(text) == text
    assert time.perf_counter() - started < 5
