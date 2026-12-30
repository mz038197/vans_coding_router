from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from src.infrastructure.logging.message_preview import (
    PREVIEW_MAX_LEN,
    PREVIEW_TRUNCATED_SUFFIX,
    build_message_preview,
    messages_for_log,
)
from src.infrastructure.logging.file_request_logger import FileRequestLogger


def test_summary_log_excludes_messages(tmp_path: Path):
    logger = FileRequestLogger(log_dir=tmp_path)
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "hello student"},
    ]

    logger.log_validation_result(
        teacher_name="TeacherA",
        api_key="valid-key",
        model="gemma4:26b",
        messages=messages,
        is_valid=True,
        client_ip="203.71.78.5",
    )

    summary = json.loads(next(tmp_path.glob("log_*.log")).read_text(encoding="utf-8").strip())
    assert "messages" not in summary
    assert summary["message_preview"] == "hello student"
    assert summary["client_ip"] == "203.71.78.5"
    assert summary["message_count"] == 2
    assert summary["request_id"]


def test_full_log_stores_complete_messages(tmp_path: Path):
    logger = FileRequestLogger(log_dir=tmp_path)
    long_content = "user-question-" + ("x" * 800)
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": long_content},
    ]

    logger.log_validation_result(
        teacher_name="TeacherA",
        api_key="valid-key",
        model="gemma4:26b",
        messages=messages,
        is_valid=True,
    )

    full = json.loads(next((tmp_path / "full").glob("log_*.log")).read_text(encoding="utf-8").strip())
    assert len(full["messages"]) == 2
    assert full["messages"][1]["content"] == long_content


def test_request_id_links_summary_and_full(tmp_path: Path):
    logger = FileRequestLogger(log_dir=tmp_path)
    logger.log_validation_result(
        teacher_name="TeacherA",
        api_key="valid-key",
        model="gemma4:26b",
        messages=[{"role": "user", "content": "linked"}],
        is_valid=True,
    )

    summary = json.loads(next(tmp_path.glob("log_*.log")).read_text(encoding="utf-8").strip())
    detail = logger.get_log_detail(summary["request_id"])
    assert detail is not None
    assert detail["request_id"] == summary["request_id"]
    assert detail["messages"][0]["content"] == "linked"


def test_build_message_preview_extracts_user_request():
    wrapped = (
        "<context>\nThe current date is 2026-06-15.\n</context>\n"
        "<reminderInstructions>tool rules</reminderInstructions>\n"
        "<userRequest>幫我新增番茄鐘頁面</userRequest>"
    )
    preview = build_message_preview([{"role": "user", "content": wrapped}])
    assert preview == "幫我新增番茄鐘頁面"


def test_build_message_preview_prefers_last_user_request():
    messages = [
        {
            "role": "user",
            "content": "<userRequest>建立 Pomodoro 頁</userRequest>",
        },
        {
            "role": "user",
            "content": (
                "<context>noise</context>"
                "<userRequest>調整計時器顏色</userRequest>"
            ),
        },
    ]
    preview = build_message_preview(messages)
    assert preview == "調整計時器顏色"


def test_build_message_preview_extracts_user_query_for_cursor():
    wrapped = (
        "<context>noise</context>\n"
        "<user_query>學生真正的問題</user_query>\n"
        "<reminderInstructions>more noise</reminderInstructions>"
    )
    preview = build_message_preview([{"role": "user", "content": wrapped}])
    assert preview == "學生真正的問題"


def test_build_message_preview_drops_the_client_datetime_tag():
    stamped = "<current_datetime>2026-11-13T12:34:32.618+08:00</current_datetime>\n幫我解釋這段程式"
    preview = build_message_preview([{"role": "user", "content": stamped}])
    assert preview == "幫我解釋這段程式"


def test_build_message_preview_skips_a_datetime_only_message_for_the_real_question():
    messages = [
        {"role": "user", "content": "幫我解釋這段程式"},
        {"role": "user", "content": "<current_datetime>2026-11-13T12:34:32.618+08:00</current_datetime>"},
    ]
    assert build_message_preview(messages) == "幫我解釋這段程式"


def test_build_message_preview_without_tags_uses_raw_user_text():
    preview = build_message_preview([{"role": "user", "content": "hello from langchain"}])
    assert preview == "hello from langchain"


def test_build_message_preview_truncates_long_text():
    long_text = "a" * (PREVIEW_MAX_LEN + 100)
    preview = build_message_preview([{"role": "user", "content": long_text}])
    assert preview.endswith(PREVIEW_TRUNCATED_SUFFIX)
    assert len(preview) < len(long_text)


def test_messages_for_log_flattens_assistant_output_text():
    logged = messages_for_log(
        [
            {
                "role": "assistant",
                "content": [{"type": "output_text", "text": "done"}],
            }
        ]
    )
    assert logged[0]["content"] == "done"


def test_get_log_detail_returns_none_for_missing_id(tmp_path: Path):
    logger = FileRequestLogger(log_dir=tmp_path)
    assert logger.get_log_detail("missing-id") is None


def test_requests_in_two_threads_each_keep_a_whole_line(tmp_path: Path):
    logger = FileRequestLogger(log_dir=tmp_path)
    # More than one buffer of the file, so that a write takes more than one step.
    messages = [{"role": "user", "content": "x" * 100_000}]

    def log(number: int) -> None:
        logger.log_validation_result(
            teacher_name="TeacherA", api_key="valid-key", model=f"model-{number}", messages=messages, is_valid=True
        )

    with ThreadPoolExecutor(8) as threads:
        list(threads.map(log, range(200)))

    for folder in (tmp_path, tmp_path / "full"):
        lines = next(folder.glob("log_*.log")).read_text(encoding="utf-8").splitlines()
        assert sorted(json.loads(line)["model"] for line in lines) == sorted(f"model-{n}" for n in range(200))
