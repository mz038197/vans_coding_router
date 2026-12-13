"""Resource types of a Prompt Log: the groups of router endpoints that the Portal log filters offer.

This table is the only place that sorts an endpoint into a type. A new endpoint that writes a
Prompt Log goes into one entry here; the Portal reads the list from the router, so its filters
need no change. tests/domain/test_log_resource_type.py fails when a logged path has no type.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LogResourceType:
    key: str
    label: str
    endpoints: tuple[str, ...]


LOG_RESOURCE_TYPES: tuple[LogResourceType, ...] = (
    LogResourceType("text", "文字對話", ("/v1/chat/completions", "/v1/responses")),
    LogResourceType("decision", "Decision", ("/v1/decisions",)),
    LogResourceType("image", "影像", ("/v1/images",)),
    LogResourceType("transcript", "Transcript", ("/v1/audio/transcriptions", "/v1/realtime")),
    LogResourceType("speech", "語音合成", ("/v1/audio/speech",)),
    LogResourceType("embedding", "Embedding", ("/v1/embeddings",)),
    LogResourceType("web", "網路搜尋與讀取", ("/v1/search", "/v1/fetch")),
)


def endpoints_of_resource_type(key: str) -> tuple[str, ...]:
    for kind in LOG_RESOURCE_TYPES:
        if kind.key == key:
            return kind.endpoints
    raise ValueError(f"未知的資源類型：{key}")


def resource_type_of_endpoint(endpoint: str) -> str | None:
    for kind in LOG_RESOURCE_TYPES:
        if endpoint in kind.endpoints:
            return kind.key
    return None


def public_log_resource_types() -> list[dict[str, str]]:
    return [{"key": kind.key, "label": kind.label} for kind in LOG_RESOURCE_TYPES]
