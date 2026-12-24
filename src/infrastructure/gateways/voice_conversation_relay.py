"""The relay of one Voice Conversation (ADR 0118), from its first event to its end."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any, Awaitable, Callable, Collection

from anyio import CancelScope
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import ConnectionClosed

from src.domain.errors import UpstreamServiceError, UpstreamTransportError
from src.domain.voice_conversation import opening_session_update
from src.domain.voice_conversation_settings import ClientEventRefused, check_client_event
from src.domain.voice_conversation_usage import LAST_USAGE_WAIT_SECONDS, VoiceConversationUsage
from src.domain.voice_conversation_words import VoiceConversationWords
from src.infrastructure.gateways.realtime_proxy import (
    UpstreamRealtimeSocket,
    is_provider_key_error,
    json_object,
    provider_closed_error,
    stop_tasks,
)

# Tells the program why the conversation ended, and closes its socket. None: it ended normally.
CloseClient = Callable[[Exception | None], Awaitable[None]]


class VoiceConversationRelay:
    """Relays the events of both sides until one side ends, and then ends the other side.

    `run` never raises the reason of the end: the program gets it through `close_client`, and `failure`
    has it after that. None: the program left.
    """

    def __init__(
        self,
        client_ws: WebSocket,
        upstream: UpstreamRealtimeSocket,
        provider_name: str,
        close_client: CloseClient,
        model_names: Collection[str],
        words: VoiceConversationWords,
        *,
        usage: VoiceConversationUsage,
        usage_changed: Callable[[], None],
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        self.failure: Exception | None = None
        self._client_ws = client_ws
        self._upstream = upstream
        self._provider_name = provider_name
        self._close_client = close_client
        self._words = words
        # The names that the program can use for the model of this conversation.
        self._model_names = model_names
        self._client_listens = True
        self._usage = usage
        self._usage_changed = usage_changed
        self._sleep = sleep
        self._upstream_event_seen = asyncio.Event()

    async def run(self) -> None:
        from_client = asyncio.create_task(self._relay_client_events())
        from_upstream = asyncio.create_task(self._relay_upstream_events())
        try:
            await self._until_one_side_ends(from_client, from_upstream)
        except Exception as exc:
            self.failure = exc
        finally:
            # A cancelled request must still end the conversation at OpenAI.
            with CancelScope(shield=True):
                await self._end(self.failure, from_client, from_upstream)

    async def _until_one_side_ends(
        self, from_client: asyncio.Task[None], from_upstream: asyncio.Task[None]
    ) -> None:
        """Return when the program leaves. Raise the reason in all other cases."""
        await asyncio.wait({from_client, from_upstream}, return_when=asyncio.FIRST_COMPLETED)
        if from_client.done() and isinstance(from_client.exception(), ConnectionClosed):
            # A send met a closed connection. The other task still passes on the last events, and knows why.
            await asyncio.wait({from_upstream})
        for task in (from_upstream, from_client):
            if task.done():
                task.result()

    async def _end(
        self,
        failure: Exception | None,
        from_client: asyncio.Task[None],
        from_upstream: asyncio.Task[None],
    ) -> None:
        """The one end of each conversation, whoever ended it. Upstream events still arrive until the last step."""
        try:
            await stop_tasks(from_client)
            self._client_listens = False
            await self._close_client(failure)
        finally:
            try:
                await self._get_last_usage(from_upstream)
            finally:
                try:
                    await stop_tasks(from_upstream)
                finally:
                    await self._upstream.close()

    async def _get_last_usage(self, from_upstream: asyncio.Task[None]) -> None:
        """Cancel the answers that are open, and wait a short time for their usage and for the last captions."""
        if from_upstream.done() or not self._usage.is_awaited:
            return
        cancels = asyncio.create_task(self._cancel_open_responses())
        timeout = asyncio.ensure_future(self._sleep(LAST_USAGE_WAIT_SECONDS))
        try:
            await asyncio.wait({cancels, timeout, from_upstream}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await stop_tasks(cancels, timeout)

    async def _cancel_open_responses(self) -> None:
        """Ends when no answer is open and no caption is on its way.

        Each cancel has an id: without one it stops only the default answer.
        """
        cancelled: set[str] = set()
        while self._usage.is_awaited:
            self._upstream_event_seen.clear()
            for response_id in self._usage.open_responses:
                if response_id in cancelled:
                    continue
                cancelled.add(response_id)
                # A closed connection can still hold events that OpenAI sent before the close.
                with suppress(ConnectionClosed):
                    await self._upstream.send(json.dumps({"type": "response.cancel", "response_id": response_id}))
            await self._upstream_event_seen.wait()

    async def _relay_client_events(self) -> None:
        """Ends when the program leaves."""
        await self._upstream.send(json.dumps(opening_session_update()))
        while True:
            message = await self._client_ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            try:
                checked = check_client_event(message.get("text"), self._model_names)
            except ClientEventRefused as refused:
                await self._send_to_client(json.dumps(refused.as_event()))
                continue
            await self._upstream.send(checked)

    async def _relay_upstream_events(self) -> None:
        """Always ends with the reason why OpenAI ended the conversation."""
        try:
            async for message in self._upstream:
                text = message if isinstance(message, str) else bytes(message).decode("utf-8", errors="replace")
                event = json_object(text)
                if is_provider_key_error(event):
                    # The key is the router's. This failure gives the program a sentence without it.
                    raise UpstreamServiceError(status_code=401, backend=self._provider_name, body=None)
                if self._usage.collect(event):
                    self._usage_changed()
                self._upstream_event_seen.set()
                self._words.hear(event)
                await self._send_to_client(text)
        except ConnectionClosed as exc:
            raise provider_closed_error(self._provider_name, exc) from exc
        raise UpstreamTransportError("OpenAI 結束了這次對話，請重新開始")

    async def _send_to_client(self, text: str) -> None:
        if not self._client_listens:
            return
        try:
            await self._client_ws.send_text(text)
        except (RuntimeError, WebSocketDisconnect):
            # The program left. The other task sees that too, and ends the conversation.
            self._client_listens = False
