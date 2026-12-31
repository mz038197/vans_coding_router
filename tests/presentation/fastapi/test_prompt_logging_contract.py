import base64
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.logging.log_images import without_images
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


def _prompt_log_count(repo: SqliteRouterRepository, class_id: int, session_id: int) -> int:
    return len(
        repo.list_prompt_logs(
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
    assert _prompt_log_count(repo, klass["id"], session["id"]) == 1
    logs = repo.list_prompt_logs(klass["id"], session_id=session["id"], limit=1)
    assert logs[0]["total_tokens"] == 33
    assert "hello" in logs[0]["message_preview"]

    repo.update_class_session(klass["id"], session["id"], prompt_logging_enabled=False)
    assert repo.is_prompt_logging_enabled(session["id"]) is False

    disabled = client.post("/v1/chat/completions", headers=headers, json=CHAT_BODY)
    assert disabled.status_code == 200
    assert _prompt_log_count(repo, klass["id"], session["id"]) == 1

    usage = repo.class_usage(klass["id"])
    student_usage = next(row for row in usage if row["user_id"] == student["id"])
    # Token Usage is recorded whether or not prompt logging is on.
    assert student_usage["total_tokens"] == 66

    repo.update_class_session(klass["id"], session["id"], prompt_logging_enabled=True)

    reenabled = client.post("/v1/chat/completions", headers=headers, json=CHAT_BODY)
    assert reenabled.status_code == 200
    assert _prompt_log_count(repo, klass["id"], session["id"]) == 2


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
    logs = repo.list_prompt_logs(klass["id"], session_id=session["id"], limit=10)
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
    student_usage = next(row for row in repo.class_usage(klass["id"]) if row["user_id"] == student["id"])
    assert student_usage["request_count"] == 1


IMAGE_BYTES = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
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
def test_prompt_log_keeps_the_text_and_image_kind(tmp_path, call, stream):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    path, body = call("這是", object(), "什麼動物？")

    response = client.post(path, headers=headers, json={**body, "stream": stream})

    assert response.status_code == 200
    log = _stored_log(repo)
    assert IMAGE_BYTES not in str(log)
    for column in ("raw_prompt", "final_prompt", "message_preview", "messages_json"):
        text = log[column]
        assert text.index("這是") < text.index("什麼動物？"), column
    assert json.loads(log["messages_json"])[0]["attachments"] == [{"kind": "image", "name": ""}]


@pytest.mark.parametrize("call", [_chat_call, _responses_call])
def test_prompt_log_of_a_message_with_only_an_image_keeps_an_unnamed_image(tmp_path, call):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    _teacher, _klass, _session, _student, headers = _student_in_session(repo)
    path, body = call(object())

    assert client.post(path, headers=headers, json=body).status_code == 200

    log = _stored_log(repo)
    assert IMAGE_BYTES not in str(log)
    preview = json.loads(log["message_preview"].split(":", 1)[1])
    assert preview == {"message_preview": "", "attachments": [{"kind": "image", "name": ""}]}
    assert json.loads(log["messages_json"])[0] == {"role": "user", "content": "", "attachments": preview["attachments"]}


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
    assert "這是什麼？" in log["message_preview"]
    assert "image" in log["message_preview"]


@pytest.mark.parametrize("call", [_chat_call, _responses_call])
def test_only_attachment_names_reach_the_prompt_log(tmp_path, call):
    client, repo, gateway = _sqlite_api_client(tmp_path)
    *_, headers = _student_in_session(repo)
    path, body = call("print(123)")
    parts = body.get("messages", body.get("input"))[0]["content"]
    file = {"filename": "private/main.py", "file_data": "hidden"}
    parts.insert(0, {"type": "file", "file": file} if call is _chat_call else {"type": "input_file", **file})
    parts.append({"type": "input_image", "filename": "錯誤.png", "image_url": "https://private/img"})

    assert client.post(path, headers=headers, json=body).status_code == 200
    sent = gateway.last_nonstream_req.messages[0].content if call is _chat_call else gateway.last_responses_body["input"][0]["content"]
    assert sent == parts
    log = _stored_log(repo)
    assert "hidden" not in str(log) and "private" not in str(log)
    assert json.loads(log["messages_json"])[0]["attachments"] == [
        {"kind": "file", "name": "main.py"}, {"kind": "image", "name": "錯誤.png"},
    ]
    for text in ("main.py", "print(123)", "錯誤.png"):
        assert text in log["message_preview"]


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

    preview = json.loads(_stored_log(repo)["message_preview"].split(":", 1)[1])
    assert preview == {"message_preview": "這是什麼？", "attachments": [{"kind": "image", "name": ""}]}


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


LABEL = "（圖片，未儲存）"
FULL_LINE = "QUJD" * 19
WRAPPED = [IMAGE_BYTES + FULL_LINE[len(IMAGE_BYTES):], FULL_LINE, FULL_LINE]
JPEG_BYTES = "/9j/4AAQSkZJRgABAQAAAQABAAD" + FULL_LINE
GIF_BYTES = "R0lGODlhAQABAIAAAAAAAP" + FULL_LINE
WEBP_BYTES = "UklGRiIAAABXRUJQVlA4" + FULL_LINE


@pytest.mark.parametrize(
    ("tool_result", "expected"),
    [
        pytest.param(f"看 {IMAGE_URL} 這張", f"看 {LABEL} 這張", id="data-url"),
        pytest.param(f'{{"url":"data:image\\/png;base64,{JPEG_BYTES}"}}', f'{{"url":"{LABEL}"}}', id="escaped-slash"),
        *(
            pytest.param(
                f"{start}{line_break.join([*WRAPPED, last_line])}{line_break}done",
                f"{LABEL}{line_break}done",
                id=f"wrapped-{start_id}-{break_id}-{last_id}",
            )
            for start_id, start in (("data-url", "data:image/png;base64,"), ("bare", ""))
            for break_id, line_break in (("lf", "\n"), ("crlf", "\r\n"), ("json-lf", "\\n"), ("json-crlf", "\\r\\n"))
            for last_id, last_line in (("full", FULL_LINE), ("short", "UvYprpvm7Q0aBcDeFgHiJk123Q=="), ("tiny", "Qg=="))
        ),
        pytest.param(f'[{{"type":"image","data":"{IMAGE_BYTES}"}}]', f'[{{"type":"image","data":"{LABEL}"}}]', id="bare-png"),
        pytest.param(f"{JPEG_BYTES} 完成", f"{LABEL} 完成", id="bare-jpeg"),
        pytest.param(f"{GIF_BYTES} 完成", f"{LABEL} 完成", id="bare-gif"),
        pytest.param(f"{WEBP_BYTES} 完成", f"{LABEL} 完成", id="bare-webp"),
        pytest.param(f'{{"d":"Result:\\n{IMAGE_BYTES}"}}', f'{{"d":"Result:\\n{LABEL}"}}', id="png-after-json-line-break"),
        pytest.param(f'{{"d":"Result:\\n{JPEG_BYTES}"}}', f'{{"d":"Result:\\n{LABEL}"}}', id="jpeg-after-json-line-break"),
        *(
            pytest.param(text, text, id=text_id)
            for text_id, text in (
                ("only-the-url-start", "寫法是 data:image/png;base64, 開頭"),
                ("format-next-line", "data:image/png;base64,%s\n" + "dir/" * 10),
                ("placeholder-next-line", "data:image/png;base64,YOUR_BASE64_HERE\r\n" + "dir/" * 10),
                ("placeholder", "src=data:image/png;base64,YOUR_BASE64_HERE"),
                ("format-string", '"data:image/png;base64,%s" % b64'),
                ("only-the-png-start", "iVBORw0KGgo 是 PNG 的開頭"),
            )
        ),
    ],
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

    preview = json.loads(_stored_log(repo)["message_preview"].split(":", 1)[1])
    assert preview["message_preview"].startswith("長長長")
    assert preview["attachments"] == [{"kind": "image", "name": ""}]
    assert len(preview["message_preview"]) <= 500


def test_long_text_without_an_image_stays_the_same_and_is_quick():
    text = "\\" * 200_000

    started = time.perf_counter()

    assert without_images(text) == text
    assert time.perf_counter() - started < 5


def _image_files(size: int) -> list[bytes]:
    """A PNG, a JPEG, a GIF and a WebP file: a real start and end around `size` bytes."""
    body = bytes((index * 37 + size) % 251 for index in range(size))
    return [
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + body + b"\x00\x00\x00\x00IEND\xaeB`\x82",
        b"\xff\xd8\xff\xe0" + body + b"\xff\xd9",
        b"GIF89a" + body + b"\x00;",
        b"RIFF" + (size + 4).to_bytes(4, "little") + b"WEBP" + body,
    ]


@pytest.mark.parametrize("start", ["", "data:image/png;base64,"])
@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\\n", "\\r\\n"])
@pytest.mark.parametrize("width", [64, 76, 100_000])
def test_an_image_ends_where_its_file_ends(start, line_break, width):
    """The last line of a wrapped image can look like a word, and a line of text can look like base64."""
    next_lines = ["done", "calculateAverageScore2", "/home/student/project/images/output", "=" * 30, "-" * 70, "abc="]
    for size in range(100, 260):
        for file in _image_files(size):
            data = base64.b64encode(file).decode()
            image = line_break.join(data[at:at + width] for at in range(0, len(data), width))
            for next_line in next_lines:
                text = f"{start}{image}{line_break}{next_line}"
                assert without_images(text) == f"{LABEL}{line_break}{next_line}", text


@pytest.mark.parametrize("encode", [base64.b64encode, base64.urlsafe_b64encode], ids=["standard", "url-safe"])
@pytest.mark.parametrize("start", ["", "data:image/png;base64,"], ids=["bare", "data-url"])
@pytest.mark.parametrize("width", [64, 70, 100_000])
@pytest.mark.parametrize(
    "line_break",
    ["\n", "\n    ", "\n\t", "\n> ", "\n> > ", " \n", " \r\n  ", "\\n", "\\n    ", "\\n\\t", "\\r\\n> "],
)
def test_an_image_with_indented_lines_or_url_safe_data_is_replaced_whole(encode, start, width, line_break):
    next_lines = ["done", "calculate_average_score", "return total", "-" * 70, "_" * 70, "abc=", "- item"]
    for size in (*range(100, 130), *range(1000, 1010)):
        for file in _image_files(size):
            data = encode(file).decode()
            image = line_break.join(data[at:at + width] for at in range(0, len(data), width))
            for next_line in next_lines:
                text = f"看{line_break}{start}{image}{line_break}{next_line}"
                assert without_images(text) == f"看{line_break}{LABEL}{line_break}{next_line}", text


@pytest.mark.parametrize("line_break", ["\n", "\r\n", "\n    ", "\\n"])
@pytest.mark.parametrize("first", [0, 1, 11, 20, 39])
def test_an_image_with_little_data_on_its_first_line_is_replaced_whole(first, line_break):
    for size in (*range(100, 130), *range(1000, 1010)):
        for file in _image_files(size):
            data = base64.b64encode(file).decode()
            lines = [data[:first], *(data[at:at + 76] for at in range(first, len(data), 76))]
            text = f'<img src="data:image/png;base64,{line_break.join(lines)}{line_break}done'
            assert without_images(text) == f'<img src="{LABEL}{line_break}done', text


@pytest.mark.parametrize("start", ["", "data:image\\u002Fpng;base64,"])
@pytest.mark.parametrize("line_break", ["", "\\n"])
def test_an_image_with_json_escapes_in_its_data_is_replaced_whole(start, line_break):
    for size in (*range(100, 130), *range(1000, 1010)):
        for file in _image_files(size):
            data = base64.b64encode(file).decode()
            lines = [data[at:at + 76] for at in range(0, len(data), 76)]
            image = line_break.join(lines)
            for character in "/+=":
                image = image.replace(character, f"\\u{ord(character):04X}")
            text = f'{{"d":"{start}{image}\\ndone"}}'
            assert without_images(text) == f'{{"d":"{LABEL}\\ndone"}}', text


@pytest.mark.parametrize("space", [" ", "\t", "  "])
def test_an_image_after_a_space_in_its_data_url_is_replaced(space):
    data = base64.b64encode(b"<svg>" + b"a" * 90 + b"</svg>").decode()

    assert without_images(f"看 data:image/svg+xml;base64,{space}{data} 這張") == f"看 {LABEL} 這張"


def test_chat_log_still_omits_non_text_blocks(tmp_path):
    client, repo, _gateway = _sqlite_api_client(tmp_path)
    *_, headers = _student_in_session(repo)
    path, body = _chat_call()
    body["messages"][0]["content"] = [{"type": "input_audio", "input_audio": {"data": "private", "format": "wav"}}]
    assert client.post(path, headers=headers, json=body).status_code == 200
    assert "private" not in str(_stored_log(repo))
