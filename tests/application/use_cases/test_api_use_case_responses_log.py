import json

from src.application.use_cases.api_use_case import _responses_input_for_log
from src.infrastructure.logging.message_preview import (
    build_message_preview,
    flatten_content,
    infer_log_role,
    messages_for_log,
)


def test_flatten_content_output_text_array():
    content = [{"type": "output_text", "text": "Hello **world**"}]
    assert flatten_content(content) == "Hello **world**"


def test_messages_for_log_infers_responses_roles():
    raw = [
        {"type": "reasoning", "content": [{"type": "reasoning_text", "text": "thinking"}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "hello back"}],
        },
    ]
    logged = messages_for_log(raw)
    assert logged[0]["role"] == "reasoning"
    assert logged[1]["role"] == "user"
    assert logged[1]["content"] == "hi"
    assert logged[2]["role"] == "assistant"
    assert logged[2]["content"] == "hello back"


def test_build_message_preview_from_attachment_with_user_request():
    attachment = (
        '\n<attachment id="prompt:SKILL.md" filePath="c:\\\\Users\\\\dev\\\\SKILL.md"></attachment>'
        "<userRequest>幫我做簡報</userRequest>"
    )
    messages = messages_for_log([{"type": "message", "role": "user", "content": attachment}])
    preview = build_message_preview(messages)
    assert json.loads(preview.split(":", 1)[1])["message_preview"] == "幫我做簡報"


def test_build_message_preview_attachment_only():
    attachment = '<attachment id="prompt:SKILL.md" filePath="c:\\\\Users\\\\dev\\\\SKILL.md"></attachment>'
    messages = messages_for_log([{"type": "message", "role": "user", "content": attachment}])
    preview = build_message_preview(messages)
    assert json.loads(preview.split(":", 1)[1])["attachments"] == [{"kind": "file", "name": "SKILL.md"}]


def test_build_message_preview_responses_input_pipeline():
    body = {
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": (
                            '<attachment id="prompt:SKILL.md"></attachment>'
                            "<userRequest>建立 Ollama 簡報</userRequest>"
                        ),
                    }
                ],
            }
        ]
    }
    messages = messages_for_log(_responses_input_for_log(body))
    preview = build_message_preview(messages)
    assert json.loads(preview.split(":", 1)[1])["message_preview"] == "建立 Ollama 簡報"
    assert infer_log_role(body["input"][0]) == "user"


def test_attachment_bodies_cannot_supply_the_question():
    content = (
        '<attachment id="a.py" filePath="/private/a.py" />'
        'print("我的問題")'
        '<attachment id="b.py"><userRequest>hidden</userRequest></attachment>'
    )
    logged = messages_for_log([{"role": "user", "content": content}])
    assert logged[0]["content"] == 'print("我的問題")'
    assert [item["name"] for item in logged[0]["attachments"]] == ["a.py", "b.py"]
    assert json.loads(build_message_preview(logged).split(":", 1)[1])["message_preview"] == 'print("我的問題")'


def test_codex_local_image_and_file_only_keep_their_names():
    content = [
        {"type": "input_text", "text": r'<image name=[Image #1] path="C:\private\貓.png">'},
        {"type": "input_image", "image_url": "https://private/picture"},
        {"type": "input_text", "text": "</image>"},
        {"type": "input_file", "file_url": "https://private/file", "file_data": "hidden"},
    ]
    logged = messages_for_log([{"role": "user", "content": content}])
    assert logged == [{"role": "user", "content": "", "attachments": [
        {"kind": "image", "name": "貓.png"}, {"kind": "file", "name": ""},
    ]}]


def test_pasted_code_is_not_an_attachment():
    for text in (
        'print("<attachment>hello</attachment>")',
        'print("範例 <attachment>hello</attachment>")',
        '請解釋 <attachment>hello</attachment> 這段文字。',
        """print('<attachment id="a.py">hello</attachment>')""",
        '```xml\n<attachment id="a.py">hello</attachment>\n```',
    ):
        message = {"role": "user", "content": text}
        assert messages_for_log([message]) == [message]
        assert build_message_preview([message]) == text
