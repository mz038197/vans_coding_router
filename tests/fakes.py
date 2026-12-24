from collections.abc import AsyncGenerator
import uuid
from typing import Any

from src.domain.entities.chat import ChatCompletionRequest
from src.domain.ports.web_fetch import WebFetchPage
from src.domain.ports.web_search import WebSearchResult
from src.infrastructure.gateways.realtime_proxy import RealtimeUpstreamTarget
from src.infrastructure.logging.message_preview import build_message_preview


class FakeApiKeyRepository:
    def __init__(self, config_data: dict[str, Any] | None = None, force_enabled: bool | None = None):
        self.config_data = config_data or {}
        self.force_enabled = force_enabled

    def verify_api_key(self, api_key: str) -> tuple[bool, str | None]:
        if not api_key:
            return False, None
        for teacher_name, teacher_data in self.config_data.items():
            for key_info in teacher_data.get("api_keys", []):
                if key_info["key"] == api_key and key_info.get("enabled", False):
                    return True, teacher_name
        return False, None

    def is_enabled(self) -> bool:
        if self.force_enabled is not None:
            return self.force_enabled
        return bool(self.config_data)

    def get_all_config(self) -> dict[str, Any]:
        return self.config_data

    def add_teacher(self, teacher_name: str) -> None:
        if teacher_name not in self.config_data:
            self.config_data[teacher_name] = {"api_keys": []}

    def delete_teacher(self, teacher_name: str) -> bool:
        if teacher_name not in self.config_data:
            return False
        del self.config_data[teacher_name]
        return True

    def add_api_key(self, teacher_name: str, name: str, key: str, enabled: bool = True) -> None:
        self.add_teacher(teacher_name)
        self.config_data[teacher_name]["api_keys"].append(
            {"name": name, "key": key, "enabled": enabled}
        )

    def update_api_key(
        self,
        teacher_name: str,
        old_key: str,
        name: str,
        key: str,
        enabled: bool,
    ) -> bool:
        if teacher_name not in self.config_data:
            return False
        api_keys = self.config_data[teacher_name].get("api_keys", [])
        for key_info in api_keys:
            if key_info["key"] == old_key:
                key_info["name"] = name
                key_info["key"] = key
                key_info["enabled"] = enabled
                return True
        return False

    def update_api_key_status(self, teacher_name: str, key: str, enabled: bool) -> bool:
        if teacher_name not in self.config_data:
            return False
        for key_info in self.config_data[teacher_name].get("api_keys", []):
            if key_info["key"] == key:
                key_info["enabled"] = enabled
                return True
        return False

    def delete_api_key(self, teacher_name: str, key: str) -> bool:
        if teacher_name not in self.config_data:
            return False
        api_keys = self.config_data[teacher_name].get("api_keys", [])
        for idx, key_info in enumerate(api_keys):
            if key_info["key"] == key:
                api_keys.pop(idx)
                return True
        return False


class FakeRequestLogger:
    def __init__(self):
        self.entries: list[dict[str, Any]] = []

    def log_validation_result(
        self,
        teacher_name: str | None,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        is_valid: bool,
        client_ip: str | None = None,
    ) -> None:
        request_id = str(uuid.uuid4())
        self.entries.append(
            {
                "request_id": request_id,
                "teacher_name": teacher_name,
                "api_key": api_key,
                "model": model,
                "messages": messages,
                "is_valid": is_valid,
                "client_ip": client_ip or "unknown",
                "message_preview": build_message_preview(messages),
            }
        )

    def get_log_detail(self, request_id: str, date: str | None = None) -> dict[str, Any] | None:
        for entry in self.entries:
            if entry.get("request_id") == request_id:
                return {
                    "request_id": entry["request_id"],
                    "timestamp": "2026-03-13 00:00:00",
                    "client_ip": entry.get("client_ip", "unknown"),
                    "teacher": entry.get("teacher_name") or "未知",
                    "api_key": entry.get("api_key", ""),
                    "model": entry.get("model", ""),
                    "is_valid": entry.get("is_valid", False),
                    "validation_result": "通過" if entry.get("is_valid") else "拒絕",
                    "messages": entry.get("messages") or [],
                }
        return None

    def query_logs(
        self,
        date: str | None = None,
        teacher: str | None = None,
        model: str | None = None,
        is_valid: bool | None = None,
        keyword: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        matched = []
        keyword_filter = keyword.strip().lower() if keyword else None
        for entry in self.entries:
            message_preview = entry.get("message_preview", "")
            messages = entry.get("messages") or []

            if teacher and entry.get("teacher_name") != teacher:
                continue
            if model and entry.get("model") != model:
                continue
            if is_valid is not None and bool(entry.get("is_valid")) is not is_valid:
                continue
            if keyword_filter and keyword_filter not in "\n".join(
                [message_preview] + [str(msg.get("content", "")) for msg in messages]
            ).lower():
                continue

            matched.append(
                {
                    "request_id": entry.get("request_id"),
                    "timestamp": "2026-03-13 00:00:00",
                    "client_ip": entry.get("client_ip", "unknown"),
                    "teacher": entry.get("teacher_name") or "未知",
                    "api_key": entry.get("api_key", ""),
                    "model": entry.get("model", ""),
                    "is_valid": entry.get("is_valid", False),
                    "validation_result": "通過" if entry.get("is_valid") else "拒絕",
                    "message_preview": message_preview,
                }
            )

        matched.reverse()
        start = max(offset, 0)
        end = start + max(limit, 1)
        items = matched[start:end]
        return {"items": items, "total": len(matched), "has_more": end < len(matched)}


class FakeLLMGateway:
    def __init__(self):
        self.last_nonstream_req: ChatCompletionRequest | None = None
        self.last_stream_req: ChatCompletionRequest | None = None
        self.health_response = {"queue_waiting": 0, "backends": []}
        self.models_response = {"object": "list", "data": [{"id": "fake-model", "object": "model", "owned_by": "ollama"}]}
        self.nonstream_response = {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "created": 123,
            "model": "fake-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "hello"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
        self.stream_chunks = [
            b'data: {"id":"chatcmpl-fake","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant","content":""},"finish_reason":null}]}\n\n',
            b"data: [DONE]\n\n",
        ]
        self.last_responses_body: dict[str, Any] | None = None
        self.responses_response = {
            "id": "resp_fake",
            "object": "response",
            "status": "completed",
            "output": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "thinking"}]},
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "hello"}]},
            ],
        }
        self.responses_stream_chunks = [
            b'event: response.created\ndata: {"type":"response.created"}\n\n',
            b'event: response.completed\ndata: {"type":"response.completed"}\n\n',
        ]
        self.last_images_body: dict[str, Any] | None = None
        self.last_embeddings_body: dict[str, Any] | None = None
        self.embeddings_error: Exception | None = None
        self.embeddings_response = {
            "object": "list",
            "model": "openai/text-embedding-3-small",
            "data": [{"object": "embedding", "index": 0, "embedding": [0.25, -0.5]}],
            "usage": {"prompt_tokens": 4, "total_tokens": 4},
        }
        self.embeddings_models_response = {
            "object": "list",
            "data": [{"id": "openai/text-embedding-3-small", "object": "model"}],
        }
        self.images_response = {
            "created": 123,
            "data": [{"b64_json": "abc123"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        }
        self.images_models_response = {
            "object": "list",
            "data": [{"id": "flux.2-pro", "object": "model"}],
        }
        self.images_stream_chunks = [
            b'data: {"type":"image_generation.completed","data":[{"b64_json":"abc"}],"usage":{"total_tokens":3}}\n\n',
            b"data: [DONE]\n\n",
        ]
        self.last_audio_speech_body: dict[str, Any] | None = None
        self.audio_speech_stream_chunks = [b"\x00\x01", b"\x00\x02"]
        self.last_decision_body: dict[str, Any] | None = None
        self.decision_response = {
            "id": "gen-dec-fake",
            "model": "typesafe/jev-1.13",
            "answers": {},
            "usage": {"input_tokens": 1, "output_tokens": 1, "cost": 0},
        }
        self.last_audio_transcriptions_fields: dict[str, Any] | None = None
        self.last_audio_transcriptions_file: tuple[str, bytes, str | None] | None = None
        self.audio_transcriptions_response = {"text": "hello from audio"}
        self.audio_transcriptions_stream_chunks = [
            b'data: {"type":"transcript.text.delta","delta":"hello"}\n\n',
            b"data: [DONE]\n\n",
        ]

    async def startup(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def health(self) -> dict[str, Any]:
        return self.health_response

    async def models(self, *, output_modalities: str | None = None) -> dict[str, Any]:
        self.last_output_modalities = output_modalities
        by_modality = getattr(self, "models_by_modality", None) or {}
        if output_modalities and output_modalities in by_modality:
            return by_modality[output_modalities]
        return self.models_response

    async def chat_completions_nonstream(self, req: ChatCompletionRequest) -> dict[str, Any]:
        self.last_nonstream_req = req
        return self.nonstream_response

    async def chat_completions_stream(
        self, req: ChatCompletionRequest
    ) -> AsyncGenerator[bytes, None]:
        self.last_stream_req = req
        for chunk in self.stream_chunks:
            yield chunk

    async def responses_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.last_responses_body = body
        return self.responses_response

    async def responses_create_stream(
        self, body: dict[str, Any]
    ) -> AsyncGenerator[bytes, None]:
        self.last_responses_body = body
        for chunk in self.responses_stream_chunks:
            yield chunk

    async def images_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.last_images_body = body
        return self.images_response

    async def images_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        self.last_images_body = body
        for chunk in self.images_stream_chunks:
            yield chunk

    async def images_models(self) -> dict[str, Any]:
        return self.images_models_response

    async def embeddings_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.last_embeddings_body = body
        if self.embeddings_error is not None:
            raise self.embeddings_error
        return self.embeddings_response

    async def embeddings_models(self) -> dict[str, Any]:
        return self.embeddings_models_response

    async def audio_speech_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        self.last_audio_speech_body = body
        for chunk in self.audio_speech_stream_chunks:
            yield chunk

    async def decisions_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.last_decision_body = body
        return self.decision_response

    async def audio_transcriptions_create(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> dict[str, Any]:
        self.last_audio_transcriptions_fields = fields
        self.last_audio_transcriptions_file = file
        return self.audio_transcriptions_response

    async def audio_transcriptions_create_stream(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> AsyncGenerator[bytes, None]:
        self.last_audio_transcriptions_fields = fields
        self.last_audio_transcriptions_file = file
        for chunk in self.audio_transcriptions_stream_chunks:
            yield chunk

    def resolve_realtime(self, model_id: str) -> RealtimeUpstreamTarget:
        from src.infrastructure.routing.model_id import parse_model_id

        _provider, upstream = parse_model_id(model_id, {"openai", "openrouter", "ollama_cloud"})
        return RealtimeUpstreamTarget(
            provider_name="openai",
            upstream_model=upstream,
            ws_url="ws://upstream.test/v1/realtime?intent=transcription",
            api_key="sk-test",
        )


class FakeWebSearch:
    def __init__(self):
        self.calls: list[list[str]] = []
        self.error: Exception | None = None

    async def search(self, queries: list[str]) -> list[WebSearchResult]:
        self.calls.append(list(queries))
        if self.error is not None:
            raise self.error
        return [
            WebSearchResult(
                query=query,
                title=f"{query} 的結果",
                url="https://example.com/page",
                text=f"關於 {query} 的內文片段",
            )
            for query in queries
        ]


class FakeWebFetch:
    """Opens every address except those in `failures`, which answer with that reason."""

    def __init__(self):
        self.calls: list[tuple[list[str], str | None]] = []
        self.error: Exception | None = None
        self.failures: dict[str, str] = {}
        self.texts: dict[str, str] = {}

    async def fetch(self, urls: list[str], query: str | None) -> list[WebFetchPage]:
        self.calls.append((list(urls), query))
        if self.error is not None:
            raise self.error
        return [
            WebFetchPage(url=url, error=self.failures[url])
            if url in self.failures
            else WebFetchPage(url=url, text=self.texts.get(url, f"# {url}\n\n頁面內文"))
            for url in urls
        ]
