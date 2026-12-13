import pytest

from src.domain import log_resource_type
from src.domain.log_resource_type import (
    LOG_RESOURCE_TYPES,
    endpoints_of_resource_type,
    resource_type_of_endpoint,
)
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


def test_the_ticket_types_are_listed_in_order_with_their_labels():
    assert [(kind.key, kind.label) for kind in LOG_RESOURCE_TYPES] == [
        ("text", "文字對話"),
        ("decision", "Decision"),
        ("image", "影像"),
        ("transcript", "Transcript"),
        ("speech", "語音合成"),
        ("embedding", "Embedding"),
        ("web", "網路搜尋與讀取"),
    ]


def test_text_covers_chat_completions_and_responses():
    assert endpoints_of_resource_type("text") == ("/v1/chat/completions", "/v1/responses")


def test_transcript_covers_the_upload_and_the_realtime_stream():
    assert endpoints_of_resource_type("transcript") == ("/v1/audio/transcriptions", "/v1/realtime")


def test_an_unknown_resource_type_is_refused():
    with pytest.raises(ValueError):
        endpoints_of_resource_type("video")


def test_an_endpoint_maps_back_to_its_resource_type():
    assert resource_type_of_endpoint("/v1/decisions") == "decision"
    assert resource_type_of_endpoint("/v1/fetch") == "web"
    assert resource_type_of_endpoint("") is None
    assert resource_type_of_endpoint("/v1/unknown") is None


def test_the_public_list_is_key_and_label_only():
    assert log_resource_type.public_log_resource_types()[0] == {"key": "text", "label": "文字對話"}
