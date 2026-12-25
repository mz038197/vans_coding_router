from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol
from urllib.parse import urlencode, urlparse, urlunparse

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState
from websockets.exceptions import ConnectionClosed, ConnectionClosedOK, InvalidHandshake, InvalidStatus

from src.domain.errors import UpstreamServiceError, UpstreamTransportError


@dataclass(frozen=True)
class RealtimeUpstreamTarget:
    provider_name: str
    upstream_model: str
    ws_url: str
    api_key: str


class UpstreamRealtimeSocket(Protocol):
    async def send(self, message: str | bytes) -> None: ...

    def __aiter__(self) -> Any: ...

    async def close(self) -> None: ...


# The address at the provider, from its base URL and its name of the model. It decides the feature.
UpstreamUrl = Callable[[str, str], str]
UpstreamConnect = Callable[[str, dict[str, str]], Awaitable[UpstreamRealtimeSocket]]


def json_object(text: str) -> dict[str, Any]:
    """The JSON object in `text`, or an empty one."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


class RealtimeTranscript:
    """The transcript text of one realtime session, for the Prompt Log: one line for each audio turn."""

    def __init__(self) -> None:
        self._turns: dict[str, str] = {}

    def collect(self, event: dict[str, Any]) -> None:
        turn = str(event.get("item_id") or "")
        if event.get("type") == "conversation.item.input_audio_transcription.delta":
            delta = event.get("delta")
            if isinstance(delta, str):
                self._turns[turn] = self._turns.get(turn, "") + delta
        elif event.get("type") == "conversation.item.input_audio_transcription.completed":
            transcript = event.get("transcript")
            if isinstance(transcript, str) and transcript:
                self._turns[turn] = transcript

    def text(self) -> str:
        return "\n".join(turn.strip() for turn in self._turns.values() if turn.strip())


def http_base_to_realtime_ws_url(base_url: str) -> str:
    """The transcription URL. It has no `model`: `session.update` names the model."""
    return _realtime_ws_url(base_url, {"intent": "transcription"})


def http_base_to_conversation_ws_url(base_url: str, upstream_model: str) -> str:
    """The Voice Conversation URL. OpenAI takes the model only here, and it stays the same to the end."""
    return _realtime_ws_url(base_url, {"model": upstream_model})


def http_base_to_translation_ws_url(base_url: str, upstream_model: str) -> str:
    """The Realtime Translation URL. OpenAI takes the model only here too."""
    return _realtime_ws_url(base_url, {"model": upstream_model}, "/realtime/translations")


def _realtime_ws_url(base_url: str, query: dict[str, str], address: str = "/realtime") -> str:
    parsed = urlparse(base_url.rstrip("/"))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = parsed.path.rstrip("/") + address
    return urlunparse((scheme, parsed.netloc, path, "", urlencode(query), ""))


def _session_update_naming(upstream_model: str) -> str:
    return json.dumps(
        {
            "type": "session.update",
            "session": {
                "type": "transcription",
                "audio": {"input": {"transcription": {"model": upstream_model}}},
            },
        }
    )


def rewrite_realtime_client_text(text: str, upstream_model: str) -> str:
    """Keep each client `session.update` on the model that the router allowed for this session."""
    payload = json_object(text)
    if payload.get("type") != "session.update":
        return text
    session = payload.get("session")
    if not isinstance(session, dict):
        return text
    session.setdefault("type", "transcription")
    session.pop("model", None)
    audio = session.get("audio")
    audio_input = audio.get("input") if isinstance(audio, dict) else None
    transcription = audio_input.get("transcription") if isinstance(audio_input, dict) else None
    if isinstance(transcription, dict):
        transcription["model"] = upstream_model
    return json.dumps(payload, ensure_ascii=False)


class CaptionSender:
    """Sends the caption events in a task of its own, so that a slow program does not hold up the reader of OpenAI.

    Not `ProgramOutbox`: that one ends the conversation or drops events when too much waits, and captions
    have no such rule. Use it as a context manager: the end drops what still waits.
    """

    def __init__(self, client_ws: WebSocket) -> None:
        self._client_ws = client_ws
        # None: no event comes after it.
        self._events: asyncio.Queue[str | bytes | None] = asyncio.Queue()

    async def __aenter__(self) -> CaptionSender:
        # It ends early when the program left.
        self.sending = asyncio.create_task(self._send_events())
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await stop_tasks(self.sending)

    def put(self, event: str | bytes) -> None:
        self._events.put_nowait(event)

    async def send_the_rest(self) -> None:
        """Wait until the program took all events. When it left, drop them."""
        if self._client_ws.client_state == WebSocketState.DISCONNECTED:
            await stop_tasks(self.sending)
            return
        self._events.put_nowait(None)
        await self.sending

    async def _send_events(self) -> None:
        # The program can leave at any time. The task that reads from it sees that too.
        with suppress(RuntimeError, WebSocketDisconnect):
            while (event := await self._events.get()) is not None:
                if isinstance(event, bytes):
                    await self._client_ws.send_bytes(event)
                else:
                    await self._client_ws.send_text(event)


async def proxy_realtime_session(
    client_ws: WebSocket,
    to_client: CaptionSender,
    target: RealtimeUpstreamTarget,
    transcript: RealtimeTranscript,
    *,
    connect: UpstreamConnect,
) -> None:
    """Relay both ways until one side closes. `transcript` keeps its text when this raises.

    Events can still wait in `to_client` after that.

    Raises `UpstreamServiceError` when the provider refuses or ends the session with an error, and
    `UpstreamTransportError` when the router cannot reach it.
    """
    upstream = await connect_upstream(target, connect)
    client_task = asyncio.create_task(
        _pump_client_to_upstream(client_ws, upstream, target.upstream_model)
    )
    upstream_task = asyncio.create_task(_pump_upstream_to_client(to_client, upstream, transcript))
    try:
        await asyncio.wait({client_task, upstream_task, to_client.sending}, return_when=asyncio.FIRST_COMPLETED)
        if client_task.done() and isinstance(client_task.exception(), ConnectionClosed):
            # The provider closed. Pass on the events that it sent before that.
            await upstream_task
        for task in (client_task, upstream_task):
            if task.done():
                task.result()
    except ConnectionClosedOK:
        pass  # A send met a normal close. The reader ends without an error in that case too.
    except ConnectionClosed as exc:
        raise provider_closed_error(target.provider_name, exc) from exc
    finally:
        try:
            await stop_tasks(client_task, upstream_task)
        finally:
            await upstream.close()


async def stop_tasks(*tasks: asyncio.Task[None]) -> None:
    for task in tasks:
        task.cancel()
    # Not `gather`: its CancelledError has no message, so an anyio cancel scope does not catch it.
    await asyncio.wait(tasks)
    for task in tasks:
        if not task.cancelled():
            task.exception()  # Marks it as read. The caller already raised the one that counts.


async def connect_upstream(
    target: RealtimeUpstreamTarget, connect: UpstreamConnect
) -> UpstreamRealtimeSocket:
    try:
        return await connect(target.ws_url, {"Authorization": f"Bearer {target.api_key}"})
    except InvalidStatus as exc:
        raise UpstreamServiceError(
            status_code=exc.response.status_code,
            backend=target.provider_name,
            body=exc.response.body,
        ) from exc
    except (InvalidHandshake, OSError, TimeoutError) as exc:
        raise UpstreamTransportError(
            f"{target.provider_name} unavailable: the realtime connection failed"
        ) from exc


def provider_closed_error(
    provider_name: str, exc: ConnectionClosed
) -> UpstreamServiceError | UpstreamTransportError:
    if exc.rcvd is None:
        return UpstreamTransportError(f"{provider_name} unavailable: the realtime connection was lost")
    reason = exc.rcvd.reason or f"code {exc.rcvd.code}"
    return UpstreamServiceError(
        # OpenAI accepts the socket first, so a bad key arrives as a close and not as HTTP 401.
        status_code=401 if reason.endswith("invalid_api_key") else 502,
        backend=provider_name,
        body=f"{provider_name} closed the realtime connection: {reason}",
    )


async def _pump_client_to_upstream(
    client_ws: WebSocket,
    upstream: UpstreamRealtimeSocket,
    upstream_model: str,
) -> None:
    try:
        await upstream.send(_session_update_naming(upstream_model))
        while True:
            message = await client_ws.receive()
            msg_type = message.get("type")
            if msg_type == "websocket.disconnect":
                break
            if "text" in message and message["text"] is not None:
                await upstream.send(rewrite_realtime_client_text(message["text"], upstream_model))
            elif "bytes" in message and message["bytes"] is not None:
                await upstream.send(message["bytes"])
    except WebSocketDisconnect:
        return


def is_provider_key_error(event: dict[str, Any]) -> bool:
    error = event.get("error")
    return event.get("type") == "error" and isinstance(error, dict) and error.get("code") == "invalid_api_key"


async def _pump_upstream_to_client(
    to_client: CaptionSender,
    upstream: UpstreamRealtimeSocket,
    transcript: RealtimeTranscript,
) -> None:
    async for message in upstream:
        if isinstance(message, (bytes, bytearray)):
            to_client.put(bytes(message))
        else:
            text = str(message)
            event = json_object(text)
            if is_provider_key_error(event):
                # The key is the router's. The close that follows gives the user the right sentence.
                continue
            transcript.collect(event)
            to_client.put(text)
