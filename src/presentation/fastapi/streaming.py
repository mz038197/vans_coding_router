from __future__ import annotations

import json
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing

from starlette.responses import Response, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

# nginx 的慣例：客戶端先關閉連線。只有 log 看得到，客戶端已經離開。
CLIENT_CLOSED_REQUEST = 499


class AclosingStreamingResponse(StreamingResponse):
    """StreamingResponse that always aclose()s the body iterator.

    Starlette's default implementation leaves async generators open when the
    client disconnects mid-stream (cancel during send). Cleanup then depends on
    deferred asyncgen finalization, which can leave UpstreamKeyPool slots held.
    """

    async def stream_response(self, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": self.status_code,
                "headers": self.raw_headers,
            }
        )
        iterator: AsyncIterator[bytes | memoryview | str] = self.body_iterator
        try:
            async for chunk in iterator:
                if not isinstance(chunk, (bytes, memoryview)):
                    chunk = chunk.encode(self.charset)
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            aclose = getattr(iterator, "aclose", None)
            if aclose is not None:
                await aclose()


_EVENTS_BEFORE_OUTPUT = frozenset({
    "response.created",
    "response.queued",
    "response.in_progress",
    # These open an item or a part that has nothing in it yet.
    "response.output_item.added",
    "response.content_part.added",
    "response.reasoning_summary_part.added",
})
# A provider can send comments for a long time to keep a slow call open. The client needs them too.
_MAX_HOLD_SECONDS = 20.0


async def hold_until_output(events: AsyncGenerator[bytes, None]) -> AsyncGenerator[bytes, None]:
    """The same chat or Responses events, but the ones before any output wait for the first output.

    A failure in that time leaves with no bytes sent, so the call can still get an error status.
    """
    held: list[bytes] | None = []
    started_at = time.monotonic()
    async with aclosing(events) as source:
        async for event in source:
            if held is not None:
                held.append(event)
                if _is_before_output(event) and time.monotonic() - started_at < _MAX_HOLD_SECONDS:
                    continue
                for waiting in held:
                    yield waiting
                held = None
                continue
            yield event
    for waiting in held or []:
        yield waiting


def _is_before_output(event: bytes) -> bool:
    """Whether the event is a comment, or only says that a reply starts."""
    data = [line[5:].strip() for line in event.split(b"\n") if line.startswith(b"data:")]
    if not data:
        return True
    try:
        payload = json.loads(b"\n".join(data))
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    if payload.get("type") in _EVENTS_BEFORE_OUTPUT:
        return True
    choices = payload.get("choices")
    return isinstance(choices, list) and bool(choices) and all(_has_only_a_role(choice) for choice in choices)


def _has_only_a_role(choice: object) -> bool:
    if not isinstance(choice, dict) or choice.get("finish_reason"):
        return False
    delta = choice.get("delta")
    return isinstance(delta, dict) and not any(value for key, value in delta.items() if key != "role")


class FirstChunkStreamingResponse(AclosingStreamingResponse):
    """AclosingStreamingResponse that sends its status only after the first non-empty chunk.

    An exception before that chunk leaves this response unsent, so the app's error handlers
    answer it as they answer a call that is not a stream. The status and headers are read
    after the first chunk arrives. A body with no bytes at all is still sent, as an empty one.

    A client that leaves during the wait cancels the body, which frees its upstream slot.
    """

    body_iterator: AsyncGenerator[bytes, None]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False

        async def tracked_send(message: Message) -> None:
            nonlocal started
            await send(message)
            started = True

        # From ASGI 2.4 on, Starlette sees a disconnect only when a send fails, and nothing is
        # sent during the wait. Below 2.4 it listens for the disconnect and cancels the body.
        listening_scope = {**scope, "asgi": {**scope.get("asgi", {}), "spec_version": "2.3"}}
        await super().__call__(listening_scope, receive, tracked_send)
        if not started:
            # BaseHTTPMiddleware raises when the app sends no response, and that reaches the operator.
            await Response(status_code=CLIENT_CLOSED_REQUEST)(scope, receive, send)

    async def stream_response(self, send: Send) -> None:
        async with aclosing(self.body_iterator) as body:
            first = await _first_non_empty(body)
            self.body_iterator = _with_first(first, body)
            await super().stream_response(send)


async def _first_non_empty(body: AsyncGenerator[bytes, None]) -> bytes:
    async for chunk in body:
        if chunk:
            return chunk
    return b""


async def _with_first(first: bytes, rest: AsyncGenerator[bytes, None]) -> AsyncGenerator[bytes, None]:
    if first:
        yield first
    async for chunk in rest:
        yield chunk
