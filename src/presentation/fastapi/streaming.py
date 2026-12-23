from __future__ import annotations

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
