import pytest

from src.domain import log_resource_type
from src.domain.log_resource_type import LOG_RESOURCE_TYPES, endpoints_of_resource_type
from src.infrastructure.logging import message_preview


def _logged_endpoint_paths() -> set[str]:
    """Every endpoint path the router writes into a Prompt Log, as message_preview names them."""
    return {
        value
        for name, value in vars(message_preview).items()
        if name.endswith("_PATH") and isinstance(value, str) and value.startswith("/v1/")
    }


def test_every_logged_endpoint_belongs_to_exactly_one_resource_type():
    paths = _logged_endpoint_paths()
    assert "/v1/realtime" in paths
    for path in paths:
        owners = [kind.key for kind in LOG_RESOURCE_TYPES if path in kind.endpoints]
        assert len(owners) == 1, f"{path} must belong to exactly one resource type, not {owners}"


def test_no_code_writes_a_literal_endpoint_into_a_prompt_log():
    """A logged endpoint must be a *_PATH constant of message_preview, so the test above sees it."""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "src"
    literal = re.compile(r"api_endpoint\s*=\s*[\"']/")
    offenders = [
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if literal.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_resource_types_are_listed_in_order_with_their_glossary_labels():
    assert [(kind.key, kind.label) for kind in LOG_RESOURCE_TYPES] == [
        ("text", "文字對話"),
        ("decision", "決策"),
        ("image", "生圖"),
        ("transcript", "語音轉文字（STT）"),
        ("caption", "即時字幕"),
        ("translation", "即時口譯"),
        ("voice", "語音對話"),
        ("speech", "文字轉語音（TTS）"),
        ("embedding", "嵌入"),
        ("web", "網路搜尋與讀取"),
    ]


def test_text_covers_chat_completions_and_responses():
    assert endpoints_of_resource_type("text") == ("/v1/chat/completions", "/v1/responses")


def test_transcript_covers_only_the_upload():
    assert endpoints_of_resource_type("transcript") == ("/v1/audio/transcriptions",)


def test_captions_have_a_type_of_their_own():
    assert endpoints_of_resource_type("caption") == ("/v1/realtime",)


def test_voice_conversations_have_an_endpoint_of_their_own():
    assert endpoints_of_resource_type("voice") == ("/v1/realtime/conversation",)


def test_realtime_translations_have_a_type_of_their_own():
    assert endpoints_of_resource_type("translation") == ("/v1/realtime/translations",)


def test_an_unknown_resource_type_is_refused():
    with pytest.raises(ValueError):
        endpoints_of_resource_type("video")


def test_the_public_list_is_key_and_label_only():
    assert log_resource_type.public_log_resource_types()[0] == {"key": "text", "label": "文字對話"}
