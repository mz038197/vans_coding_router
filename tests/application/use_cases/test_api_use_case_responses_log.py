import json

from src.application.use_cases.api_use_case import _responses_input_for_log
from src.infrastructure.logging.message_preview import (
    build_message_preview,
    flatten_content,
    infer_log_role,
    messages_for_log,
    unpack_preview,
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
        '```xml\n<tagged_files>\n* /work/example.py (1 lines)\n</tagged_files>\n```',
        '<tagged_files>這是學生的文字</tagged_files>',
        'print("<attachment>hello</attachment>")',
        'print("範例 <attachment>hello</attachment>")',
        '請解釋 <attachment>hello</attachment> 這段文字。',
        """print('<attachment id="a.py">hello</attachment>')""",
        '```xml\n<attachment id="a.py">hello</attachment>\n```',
    ):
        message = {"role": "user", "content": text}
        assert messages_for_log([message]) == [message]
        assert build_message_preview([message]) == text


REMINDER = "<system_reminder>\nTool search is no longer required.\n</system_reminder>"


def _selection(file="docs/a.txt (line 11)", text="選取的內容"):
    return (
        "<ide_selection>\nThe user has the following text selected in their IDE. "
        "This may or may not be related to their request.\n"
        f"File: {file}\n```\n{text}\n```\n</ide_selection>"
    )


def _logged_preview(logged):
    item = {"message_preview": build_message_preview(logged)}
    unpack_preview(item)
    return item


def test_an_editor_selection_keeps_only_its_file_name():
    for file, name in (
        ("docs/a.txt (line 11)", "a.txt"),
        (r"C:\work\作業 (1).py (lines 3-9)", "作業 (1).py"),
        ("a.txt", "a.txt"),
    ):
        # The selected text can itself hold a code fence or the closing tag.
        for text in ("選取的內容", "```py\n選取的內容\n```", "選取的\n</ide_selection>\n內容"):
            logged = messages_for_log([{"role": "user", "content": _selection(file, text) + "\n\n這段在做什麼？"}])
            assert logged[0]["content"] == "這段在做什麼？"
            assert _logged_preview(logged) == {
                "message_preview": "這段在做什麼？", "attachments": [{"kind": "file", "name": name}],
            }


def test_tagged_files_keep_names_in_the_log_and_preview_without_changing_the_request():
    root = r"C:\Users\student\agentSessionData\session\attachments"
    text = (
        "幫我完成這格\r\n<tagged_files>\r\n"
        f"* {root}\\one\\file_高麗菜猜價_進階.ipynb (4 lines)\r\n"
        f"* {root}\\two\\file_高麗菜猜價_進階.ipynb output.json (1 lines)\r\n"
        "- /work/file_作業 (1).py (1 line)\r\n</tagged_files>"
    )
    request = [{"role": "user", "content": text}]
    files = [
        {"kind": "file", "name": "高麗菜猜價_進階.ipynb"},
        {"kind": "file", "name": "高麗菜猜價_進階.ipynb output.json"},
        {"kind": "file", "name": "file_作業 (1).py"},
    ]
    logged = messages_for_log(request)
    assert logged == [{"role": "user", "content": "幫我完成這格", "attachments": files}]
    assert _logged_preview(logged) == {"message_preview": "幫我完成這格", "attachments": files}
    assert request == [{"role": "user", "content": text}]


def test_tagged_files_without_line_counts_do_not_expose_paths_in_a_mixed_list():
    text = (
        "請整理\n<tagged_files>\n"
        "* /work/a.py (4 lines)\n"
        "* C:\\work\\課堂 (一) (3 items)\n"
        "* /work/data set.csv (large file: 12.5MB)\n"
        "* /work/lost.txt (error: cannot open '/work/lost.txt' (missing))\n"
        "* /work/b.py (line 2 of 7 lines)\n"
        "* /work/c.py (lines 3-5 of 9 lines)\n"
        "* /work/notes (draft).txt\n"
        "</tagged_files>"
    )
    names = ["a.py", "課堂 (一)", "data set.csv", "lost.txt", "b.py", "c.py", "notes (draft).txt"]
    files = [{"kind": "file", "name": name} for name in names]
    logged = messages_for_log([{"role": "user", "content": text}])
    assert logged == [{"role": "user", "content": "請整理", "attachments": files}]
    assert _logged_preview(logged) == {"message_preview": "請整理", "attachments": files}


def test_only_the_tagged_files_outside_the_code_sample_are_attachments():
    sample = "~~~xml\n<tagged_files>\n* /work/sample.py (2 lines)\n</tagged_files>\n~~~"
    text = sample + "\n<tagged_files> * /work/real.py (1 lines) </tagged_files>"
    logged = messages_for_log([{"role": "user", "content": [{"type": "input_text", "text": text}]}])
    assert logged == [{"role": "user", "content": sample, "attachments": [{"kind": "file", "name": "real.py"}]}]


def test_a_question_about_the_opening_tag_does_not_hide_the_attachment():
    question = "請解釋 <tagged_files> 的用途"
    text = question + "\n<tagged_files>\n* /work/sample.py (2 lines)\n</tagged_files>"
    assert messages_for_log([{"role": "user", "content": text}]) == [
        {"role": "user", "content": question, "attachments": [{"kind": "file", "name": "sample.py"}]},
    ]


def test_a_system_reminder_is_not_logged():
    for content in (
        f"{REMINDER}\n\n這段在做什麼？",
        f"這段在做什麼？\n\n{REMINDER}",
        [{"type": "text", "text": REMINDER}, {"type": "text", "text": "這段在做什麼？"}],
    ):
        logged = messages_for_log([{"role": "user", "content": content}])
        assert logged[0]["content"] == "這段在做什麼？"
        assert _logged_preview(logged) == {"message_preview": "這段在做什麼？"}


def test_a_reminder_and_two_selections_keep_the_words_between_them():
    content = f"{REMINDER}\n{_selection()}\n比較這兩段\n{_selection('b.py (line 2)')}\n謝謝\n{REMINDER}"
    logged = messages_for_log([{"role": "user", "content": content}])
    assert logged[0]["content"].split() == ["比較這兩段", "謝謝"]
    assert [item["name"] for item in logged[0]["attachments"]] == ["a.txt", "b.py"]


def test_a_message_with_only_a_reminder_shows_the_previous_words():
    logged = messages_for_log([
        {"role": "user", "content": "上一句話"},
        {"role": "assistant", "content": "好"},
        {"role": "user", "content": REMINDER},
        {"role": "user", "content": [{"type": "input_text", "text": REMINDER}]},
    ])
    assert logged == [{"role": "user", "content": "上一句話"}, {"role": "assistant", "content": "好"}]
    assert _logged_preview(logged) == {"message_preview": "上一句話"}


def test_pasted_tool_tags_stay_in_the_log():
    for text in (
        f"```xml\n{REMINDER}\n```",
        f"```xml\n{_selection()}\n```",
        f'print("{REMINDER}")',
        "請解釋 <system_reminder>hello</system_reminder> 這段文字。",
        "請解釋 <ide_selection>hello</ide_selection> 這段文字。",
        "<system_reminder>\n沒有結尾",
    ):
        message = {"role": "user", "content": text}
        assert messages_for_log([message]) == [message]
        assert build_message_preview([message]) == text
