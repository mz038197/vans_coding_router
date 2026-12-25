"""Resource types of a Prompt Log: the groups of router endpoints that the Portal log filters offer.

This table is the only place that sorts an endpoint into a type. A new endpoint that writes a
Prompt Log goes into one entry here; the Portal reads the list from the router, so its filters
need no change. tests/domain/test_log_resource_type.py fails when a logged path has no type.
"""

from __future__ import annotations

from dataclasses import dataclass

# Labels are the Portal labels of GLOSSARY.md (Decision 決策, Image Generation 生圖, ...).


@dataclass(frozen=True)
class LogResourceType:
    key: str
    label: str
    endpoints: tuple[str, ...]


LOG_RESOURCE_TYPES: tuple[LogResourceType, ...] = (
    LogResourceType("text", "文字對話", ("/v1/chat/completions", "/v1/responses")),
    LogResourceType("decision", "決策", ("/v1/decisions",)),
    LogResourceType("image", "生圖", ("/v1/images",)),
    LogResourceType("transcript", "語音轉文字（STT）", ("/v1/audio/transcriptions",)),
    LogResourceType("caption", "即時字幕", ("/v1/realtime",)),
    LogResourceType("translation", "即時口譯", ("/v1/realtime/translations",)),
    LogResourceType("voice", "語音對話", ("/v1/realtime/conversation",)),
    LogResourceType("speech", "文字轉語音（TTS）", ("/v1/audio/speech",)),
    LogResourceType("embedding", "嵌入", ("/v1/embeddings",)),
    LogResourceType("web", "網路搜尋與讀取", ("/v1/search", "/v1/fetch")),
)


def endpoints_of_resource_type(key: str) -> tuple[str, ...]:
    for resource_type in LOG_RESOURCE_TYPES:
        if resource_type.key == key:
            return resource_type.endpoints
    raise ValueError(f"未知的資源類型：{key}")


def public_log_resource_types() -> list[dict[str, str]]:
    return [{"key": resource_type.key, "label": resource_type.label} for resource_type in LOG_RESOURCE_TYPES]
