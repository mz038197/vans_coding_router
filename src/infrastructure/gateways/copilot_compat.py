from __future__ import annotations

import json
import time
from contextlib import aclosing
from contextvars import ContextVar
from copy import deepcopy
from typing import Any, AsyncGenerator
from urllib.parse import urlparse

import httpx

from src.domain.errors import UpstreamServiceError

VALID_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
_THINKING_CACHE_TTL_SECONDS = 900.0


def is_ollama_provider(provider_name: str, base_url: str) -> bool:
    if provider_name == "ollama_cloud":
        return True
    host = urlparse(base_url).netloc.lower()
    return host in {"ollama.com", "www.ollama.com"}


def _has_explicit_ollama_tag(name: str) -> bool:
    last_slash = name.rfind("/")
    last_colon = name.rfind(":")
    return last_colon > last_slash


def _ollama_cloud_inference_suffix_present(name: str) -> bool:
    if name.endswith(":cloud"):
        return True
    last_colon = name.rfind(":")
    if last_colon < 0:
        return False
    tag = name[last_colon + 1 :]
    return tag.endswith("-cloud") and "/" not in tag


def to_ollama_cloud_inference_id(registry_id: str) -> str:
    """Registry model name → Ollama cloud inference name (mirror toLegacyCloudPullName)."""
    name = registry_id.strip()
    if not name or _ollama_cloud_inference_suffix_present(name):
        return name
    if _has_explicit_ollama_tag(name):
        return f"{name}-cloud"
    return f"{name}:cloud"


def strip_ollama_cloud_inference_suffix(inference_id: str) -> str:
    """Inference name → registry base (mirror modelref.StripCloudSourceTag)."""
    name = inference_id.strip()
    if not name:
        return name
    if name.endswith(":cloud"):
        return name[: -len(":cloud")]
    last_colon = name.rfind(":")
    if last_colon >= 0:
        tag = name[last_colon + 1 :]
        if tag.endswith("-cloud") and "/" not in tag:
            return name[: last_colon + 1] + tag[: -len("-cloud")]
    return name


def derive_ollama_native_base(openai_base_url: str) -> str | None:
    parsed = urlparse(openai_base_url.rstrip("/"))
    if not parsed.scheme or not parsed.netloc:
        return None
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[: -len("/v1")]
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _summary_has_text(summary: Any) -> bool:
    if isinstance(summary, str) and summary.strip():
        return True
    if not isinstance(summary, list):
        return False
    for part in summary:
        if isinstance(part, str) and part.strip():
            return True
        if isinstance(part, dict):
            text = part.get("text")
            if isinstance(text, str) and text.strip():
                return True
    return False


def _reasoning_text_to_summary(content: Any) -> list[dict[str, str]]:
    if not isinstance(content, list):
        return []
    parts: list[dict[str, str]] = []
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "reasoning_text":
            continue
        text = item.get("text")
        if isinstance(text, str) and text:
            parts.append({"type": "summary_text", "text": text})
    return parts


def _project_reasoning_item(item: dict[str, Any]) -> dict[str, Any]:
    if item.get("type") != "reasoning":
        return item
    if _summary_has_text(item.get("summary")):
        return item
    summary_parts = _reasoning_text_to_summary(item.get("content"))
    if not summary_parts:
        return item
    out = dict(item)
    out["summary"] = summary_parts
    return out


def _project_output_list(output: Any) -> Any:
    if not isinstance(output, list):
        return output
    return [_project_reasoning_item(item) if isinstance(item, dict) else item for item in output]


def project_responses_reasoning(body: dict[str, Any]) -> dict[str, Any]:
    """Fill OpenAI reasoning summaries from raw reasoning_text when summary is empty."""
    out = dict(body)
    if "output" in out:
        out["output"] = _project_output_list(out.get("output"))
    nested = out.get("response")
    if isinstance(nested, dict) and "output" in nested:
        nested_out = dict(nested)
        nested_out["output"] = _project_output_list(nested.get("output"))
        out["response"] = nested_out
    return out


_REASONING_TEXT_EVENT_TYPES = {
    "response.reasoning_text.delta": "response.reasoning_summary_text.delta",
    "response.reasoning_text.done": "response.reasoning_summary_text.done",
}
_REASONING_CONTENT_PART_EVENT_TYPES = {
    "response.content_part.added": "response.reasoning_summary_part.added",
    "response.content_part.done": "response.reasoning_summary_part.done",
}


def _encode_responses_sse(payload: dict[str, Any], *, with_event_line: bool) -> bytes:
    data = _encode_sse_data(payload)
    if not with_event_line:
        return data
    event_type = payload.get("type", "message")
    return f"event: {event_type}\n".encode("utf-8") + data


def _item_id_from_payload(payload: dict[str, Any]) -> str | None:
    item_id = payload.get("item_id")
    if isinstance(item_id, str) and item_id:
        return item_id
    item = payload.get("item")
    if isinstance(item, dict):
        nested_id = item.get("id")
        if isinstance(nested_id, str) and nested_id:
            return nested_id
    return None


def _should_skip_reasoning_projection(skip_ids: set[str], payload: dict[str, Any]) -> bool:
    event_type = payload.get("type")
    if isinstance(event_type, str) and event_type.startswith("response.reasoning_summary"):
        item_id = _item_id_from_payload(payload)
        if item_id:
            skip_ids.add(item_id)
        return True
    item = payload.get("item")
    if isinstance(item, dict) and item.get("type") == "reasoning" and _summary_has_text(item.get("summary")):
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            skip_ids.add(item_id)
    item_id = _item_id_from_payload(payload)
    return bool(item_id and item_id in skip_ids)


def _rewrite_index_to_summary(payload: dict[str, Any], mapped_type: str) -> dict[str, Any]:
    out = dict(payload)
    out["type"] = mapped_type
    if "content_index" in out:
        out["summary_index"] = out.pop("content_index")
    return out


def _rewrite_reasoning_text_event(payload: dict[str, Any]) -> dict[str, Any]:
    event_type = payload.get("type")
    mapped = _REASONING_TEXT_EVENT_TYPES.get(event_type) if isinstance(event_type, str) else None
    if not mapped:
        return payload
    return _rewrite_index_to_summary(payload, mapped)


def _is_raw_reasoning_text_event(payload: dict[str, Any]) -> bool:
    event_type = payload.get("type")
    if event_type in _REASONING_TEXT_EVENT_TYPES:
        return True
    if event_type in _REASONING_CONTENT_PART_EVENT_TYPES:
        part = payload.get("part")
        return isinstance(part, dict) and part.get("type") == "reasoning_text"
    return False


def _rewrite_reasoning_content_part(payload: dict[str, Any]) -> dict[str, Any]:
    event_type = payload.get("type")
    mapped = _REASONING_CONTENT_PART_EVENT_TYPES.get(event_type) if isinstance(event_type, str) else None
    if not mapped:
        return payload
    part = payload.get("part")
    if not isinstance(part, dict) or part.get("type") != "reasoning_text":
        return payload
    out = _rewrite_index_to_summary(payload, mapped)
    rewritten_part = dict(part)
    rewritten_part["type"] = "summary_text"
    out["part"] = rewritten_part
    return out


def _project_payload_items(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    item = out.get("item")
    if isinstance(item, dict):
        out["item"] = _project_reasoning_item(item)
    nested = out.get("response")
    if isinstance(nested, dict):
        out["response"] = project_responses_reasoning(nested)
    if "output" in out:
        out["output"] = _project_output_list(out.get("output"))
    return out


async def project_responses_reasoning_sse(
    chunks: AsyncGenerator[bytes, None], *, backend: str = ""
) -> AsyncGenerator[bytes, None]:
    """Rewrite Responses reasoning_text events into OpenAI reasoning_summary events.

    A failure event raises when the program gets errors: some client libraries do not see that event.
    """
    buffer = b""
    skip_ids: set[str] = set()
    async with aclosing(chunks) as source:
        async for chunk in source:
            buffer += chunk
            while b"\n\n" in buffer:
                event, buffer = buffer.split(b"\n\n", 1)
                if not event.strip():
                    continue
                lines = event.split(b"\n")
                has_event_line = any(line.startswith(b"event:") for line in lines)
                data_lines = [line[5:].strip() for line in lines if line.startswith(b"data:")]
                if not data_lines:
                    yield event + b"\n\n"
                    continue
                raw_data = b"\n".join(data_lines).decode("utf-8", errors="replace").strip()
                if raw_data == "[DONE]":
                    yield event + b"\n\n"
                    continue
                try:
                    payload = json.loads(raw_data)
                except json.JSONDecodeError:
                    yield event + b"\n\n"
                    continue
                if not isinstance(payload, dict):
                    yield event + b"\n\n"
                    continue
                if not errors_as_replies.get() and (error := _responses_error(payload)) is not None:
                    raise _inline_error(error, backend)
                skip = _should_skip_reasoning_projection(skip_ids, payload)
                if skip and _is_raw_reasoning_text_event(payload):
                    continue
                if not skip:
                    payload = _rewrite_reasoning_text_event(payload)
                    payload = _rewrite_reasoning_content_part(payload)
                payload = _project_payload_items(payload)
                yield _encode_responses_sse(payload, with_event_line=has_event_line)

    if buffer.strip():
        yield buffer


def sanitize_responses_request(body: dict[str, Any], supports_thinking: bool) -> dict[str, Any]:
    """Strip reasoning when the upstream model cannot think."""
    out = deepcopy(body)

    reasoning = out.get("reasoning")
    if not isinstance(reasoning, dict):
        if not supports_thinking:
            out.pop("reasoning", None)
        return out

    if not supports_thinking:
        out.pop("reasoning", None)
        return out

    effort = reasoning.get("effort")
    if effort is not None and effort not in VALID_REASONING_EFFORTS:
        out.pop("reasoning", None)

    return out


def _non_empty_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _normalize_message_content(message: dict[str, Any]) -> str:
    raw = message.get("content")
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    return str(raw)


def normalize_chat_completions_response(body: dict[str, Any]) -> dict[str, Any]:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return body

    out = dict(body)
    normalized_choices: list[Any] = []
    for choice in choices:
        if not isinstance(choice, dict):
            normalized_choices.append(choice)
            continue
        choice_out = dict(choice)
        message = choice_out.get("message")
        if isinstance(message, dict):
            message_out = dict(message)
            if message_out.get("tool_calls"):
                raw = message_out.get("content")
                if raw is None:
                    message_out["content"] = ""
            else:
                message_out["content"] = _normalize_message_content(message_out)
            choice_out["message"] = message_out
        normalized_choices.append(choice_out)
    out["choices"] = normalized_choices
    return out


def _is_empty_choices_chunk(payload: dict[str, Any]) -> bool:
    if payload.get("object") != "chat.completion.chunk":
        return False
    choices = payload.get("choices")
    return isinstance(choices, list) and len(choices) == 0


def _usage_only_chunk_to_finish(payload: dict[str, Any], first_payload: dict[str, Any] | None) -> dict[str, Any] | None:
    usage = payload.get("usage")
    if not isinstance(usage, dict) or not usage:
        return None
    base = first_payload or payload
    return {
        "id": payload.get("id") or base.get("id", "chatcmpl-router"),
        "object": "chat.completion.chunk",
        "created": payload.get("created") or base.get("created", int(time.time())),
        "model": payload.get("model") or base.get("model", ""),
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": usage,
    }


def _chunk_has_meaningful_delta(payload: dict[str, Any]) -> bool:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    first = choices[0]
    if not isinstance(first, dict):
        return False
    delta = first.get("delta")
    if not isinstance(delta, dict):
        return False
    if delta.get("role"):
        return True
    content = delta.get("content")
    if isinstance(content, str) and content:
        return True
    for key in ("reasoning_content", "reasoning", "thinking"):
        if _non_empty_str(delta.get(key)) is not None:
            return True
    if delta.get("tool_calls"):
        return True
    return False


def _make_assistant_role_chunk(payload: dict[str, Any]) -> bytes:
    chunk = {
        "id": payload.get("id", "chatcmpl-router"),
        "object": "chat.completion.chunk",
        "created": payload.get("created", int(time.time())),
        "model": payload.get("model", ""),
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
    }
    return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")


def _encode_sse_data(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def encode_chat_stream_error(message: str, *, model: str = "") -> bytes:
    """Emit chat.completion.chunk SSE so VS Code Copilot BYOK does not report 'no choices'."""
    created = int(time.time())
    request_id = "chatcmpl-router-error"
    base = {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
    }
    role_chunk = {
        **base,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
    }
    content_chunk = {
        **base,
        "choices": [{"index": 0, "delta": {"content": message}, "finish_reason": None}],
    }
    finish_chunk = {
        **base,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    parts = (
        f"data: {json.dumps(role_chunk, ensure_ascii=False)}\n\n",
        f"data: {json.dumps(content_chunk, ensure_ascii=False)}\n\n",
        f"data: {json.dumps(finish_chunk, ensure_ascii=False)}\n\n",
        "data: [DONE]\n\n",
    )
    return "".join(parts).encode("utf-8")


def _error_message_from_payload(payload: dict[str, Any]) -> str | None:
    error_obj = payload.get("error")
    if isinstance(error_obj, str) and error_obj.strip():
        return error_obj.strip()
    if isinstance(error_obj, dict):
        message = error_obj.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return None


# Whether a failed stream ends as a reply that gives the reason. The route sets it for each call.
errors_as_replies: ContextVar[bool] = ContextVar("errors_as_replies", default=True)


# The codes of the Responses API for a problem in the request. The others are problems of the provider.
_REQUEST_ERROR_CODES = frozenset({
    "invalid_prompt",
    "invalid_image",
    "invalid_image_format",
    "invalid_base64_image",
    "invalid_image_url",
    "invalid_image_mode",
    "image_too_large",
    "image_too_small",
    "image_parse_error",
    "image_content_policy_violation",
    "image_file_too_large",
    "unsupported_image_media_type",
    "empty_image_file",
    "failed_to_download_image",
    "image_file_not_found",
})


def _inline_error(error: Any, backend: str) -> UpstreamServiceError:
    """The error that a provider sends inside a stream, after an HTTP 200 answer."""
    details = error if isinstance(error, dict) else {}
    code = details.get("code")
    if isinstance(code, int) and 400 <= code <= 599:
        status_code = code
    elif details.get("type") == "invalid_request_error" or str(code) in _REQUEST_ERROR_CODES:
        status_code = 400
    else:
        status_code = 502
    return UpstreamServiceError(status_code=status_code, backend=backend, body={"error": error})


def _responses_error(payload: dict[str, Any]) -> Any:
    """The error in a Responses stream event, or None when the event is not a failure."""
    kind = payload.get("type")
    if kind == "response.failed":
        response = payload.get("response")
        error = response.get("error") if isinstance(response, dict) else None
        return error or {"message": "Upstream provider error"}
    if kind == "error":
        # The Responses API has the fields in the event itself. Its `type` is not the type of the error.
        return payload.get("error") or {key: value for key, value in payload.items() if key != "type"}
    return payload.get("error") if kind is None else None


def is_copilot(user_agent: str | None) -> bool:
    """Whether VS Code Copilot Chat sent the call. It shows no text for some streams that end in an error."""
    return (user_agent or "").startswith("GitHubCopilotChat/")


def encode_responses_stream_error(message: str, *, model: str = "") -> bytes:
    """Emit a completed Responses SSE so Copilot surfaces the text instead of 'no choices'.

    A bare ``data: {"error": ...}`` event is often swallowed by VS Code BYOK (Responses
    path) and collapses into ``Response contained no choices``. Emitting a short
    completed response with the message as assistant ``output_text`` keeps the stream
    terminal and readable.
    """
    created = int(time.time())
    response_id = "resp_router_error"
    item_id = "msg_router_error"
    completed_item = {
        "id": item_id,
        "type": "message",
        "status": "completed",
        "role": "assistant",
        "content": [{"type": "output_text", "text": message}],
    }
    response_in_progress = {
        "id": response_id,
        "object": "response",
        "created_at": created,
        "model": model,
        "status": "in_progress",
        "error": None,
        "output": [],
    }
    response_completed = {
        **response_in_progress,
        "status": "completed",
        "output": [completed_item],
    }
    events: list[dict[str, Any]] = [
        {"type": "response.created", "sequence_number": 0, "response": response_in_progress},
        {
            "type": "response.output_item.added",
            "sequence_number": 1,
            "output_index": 0,
            "item": {
                "id": item_id,
                "type": "message",
                "status": "in_progress",
                "role": "assistant",
                "content": [],
            },
        },
        {
            "type": "response.content_part.added",
            "sequence_number": 2,
            "item_id": item_id,
            "output_index": 0,
            "content_index": 0,
            "part": {"type": "output_text", "text": ""},
        },
        {
            "type": "response.output_text.delta",
            "sequence_number": 3,
            "item_id": item_id,
            "output_index": 0,
            "content_index": 0,
            "delta": message,
        },
        {
            "type": "response.output_text.done",
            "sequence_number": 4,
            "item_id": item_id,
            "output_index": 0,
            "content_index": 0,
            "text": message,
        },
        {
            "type": "response.content_part.done",
            "sequence_number": 5,
            "item_id": item_id,
            "output_index": 0,
            "content_index": 0,
            "part": {"type": "output_text", "text": message},
        },
        {
            "type": "response.output_item.done",
            "sequence_number": 6,
            "output_index": 0,
            "item": completed_item,
        },
        {"type": "response.completed", "sequence_number": 7, "response": response_completed},
    ]
    parts = [
        f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events
    ]
    return "".join(parts).encode("utf-8")


async def normalize_chat_completions_sse(
    chunks: AsyncGenerator[bytes, None], *, backend: str = ""
) -> AsyncGenerator[bytes, None]:
    buffer = b""
    saw_meaningful_choice = False
    emitted_choice_chunk = False
    pending_role_chunk: bytes | None = None
    first_payload: dict[str, Any] | None = None

    async with aclosing(chunks) as source:
        async for chunk in source:
            buffer += chunk
            while b"\n\n" in buffer:
                event, buffer = buffer.split(b"\n\n", 1)
                if not event.strip():
                    continue

                data_lines = [line[5:].strip() for line in event.split(b"\n") if line.startswith(b"data:")]
                if not data_lines:
                    yield event + b"\n\n"
                    continue

                raw_data = b"\n".join(data_lines).decode("utf-8", errors="replace").strip()
                if raw_data == "[DONE]":
                    if pending_role_chunk is not None:
                        yield pending_role_chunk
                        pending_role_chunk = None
                        emitted_choice_chunk = True
                    if not emitted_choice_chunk:
                        yield _make_assistant_role_chunk(first_payload or {})
                        finish = {
                            "id": (first_payload or {}).get("id", "chatcmpl-router"),
                            "object": "chat.completion.chunk",
                            "created": (first_payload or {}).get("created", int(time.time())),
                            "model": (first_payload or {}).get("model", ""),
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        }
                        yield _encode_sse_data(finish)
                    yield b"data: [DONE]\n\n"
                    continue

                try:
                    payload = json.loads(raw_data)
                except json.JSONDecodeError:
                    yield event + b"\n\n"
                    continue

                if not isinstance(payload, dict):
                    yield event + b"\n\n"
                    continue

                if payload.get("error") is not None:
                    if not errors_as_replies.get():
                        raise _inline_error(payload["error"], backend)
                    error_message = _error_message_from_payload(payload) or "Upstream provider error"
                    model = str(payload.get("model") or (first_payload or {}).get("model") or "")
                    yield encode_chat_stream_error(error_message, model=model)
                    return

                if _is_empty_choices_chunk(payload):
                    usage_chunk = _usage_only_chunk_to_finish(payload, first_payload)
                    if usage_chunk is not None:
                        emitted_choice_chunk = True
                        yield _encode_sse_data(usage_chunk)
                    continue

                if first_payload is None:
                    first_payload = payload

                if _chunk_has_meaningful_delta(payload):
                    delta = payload["choices"][0]["delta"]
                    if not saw_meaningful_choice and not delta.get("role"):
                        pending_role_chunk = _make_assistant_role_chunk(first_payload or payload)
                    saw_meaningful_choice = True
                    if pending_role_chunk is not None:
                        yield pending_role_chunk
                        pending_role_chunk = None

                emitted_choice_chunk = True
                yield _encode_sse_data(payload)

    if buffer.strip():
        yield buffer


class OllamaThinkingCache:
    def __init__(self, ttl_seconds: float = _THINKING_CACHE_TTL_SECONDS):
        self._ttl_seconds = ttl_seconds
        self._cache: dict[tuple[str, str], tuple[bool, float]] = {}

    async def supports_thinking(
        self,
        client: httpx.AsyncClient,
        native_base: str,
        model: str,
        headers: dict[str, str],
    ) -> bool:
        cache_key = (native_base, model)
        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached is not None and cached[1] > now:
            return cached[0]

        supports = False
        try:
            response = await client.post(
                f"{native_base.rstrip('/')}/api/show",
                headers=headers,
                json={"model": model},
            )
            if response.status_code == 200:
                data = response.json()
                capabilities = data.get("capabilities")
                if isinstance(capabilities, list):
                    supports = "thinking" in capabilities
        except Exception:
            supports = False

        self._cache[cache_key] = (supports, now + self._ttl_seconds)
        return supports
