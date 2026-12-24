"""The relay of one Voice Conversation (ADR 0118), from its first event to its end."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import suppress
from typing import Any, Awaitable, Callable, Collection, Coroutine, Protocol

from anyio import CancelScope
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState
from websockets.exceptions import ConnectionClosed

from src.domain.errors import UpstreamServiceError, UpstreamTransportError
from src.domain.voice_conversation import opening_session_update
from src.domain.voice_conversation_end import CLOSE_WAIT_SECONDS, LAST_SOUND_SECONDS
from src.domain.voice_conversation_settings import ClientEventRefused, check_client_event
from src.domain.voice_conversation_usage import LAST_USAGE_WAIT_SECONDS, VoiceConversationUsage
from src.domain.voice_conversation_words import VoiceConversationWords
from src.infrastructure.gateways.program_farewell import say_goodbye
from src.infrastructure.gateways.program_outbox import ProgramOutbox
from src.infrastructure.gateways.realtime_proxy import (
    UpstreamRealtimeSocket,
    is_provider_key_error,
    json_object,
    provider_closed_error,
    stop_tasks,
)

_SOUND = "response.output_audio.delta"


class CloseClient(Protocol):
    def __call__(self, failure: Exception | None, answer_by: float | None = None) -> Coroutine[Any, Any, None]:
        """Tell the program why the conversation ended, and close its socket. No failure: it ended normally.

        `answer_by`: the time of the event loop until which the program can read what is on its way.
        """


# The connections that take longer to close than the end of their conversation.
_closing: set[asyncio.Task[None]] = set()


def _forget_closed(closing: asyncio.Task[None]) -> None:
    _closing.discard(closing)
    if not closing.cancelled():
        closing.exception()  # Marks it as read. The connection is gone in both cases.


class Watch(Protocol):
    """Decides when the router ends the conversation."""

    def program_sent(self, kind: str) -> None: ...

    def openai_sent(self, kind: object) -> None: ...

    def program_is_too_slow(self) -> None: ...

    async def run(self) -> None:
        """Always ends with the reason."""


class VoiceConversationRelay:
    """Relays the events of both sides until one side ends, and then ends the other side.

    `run` never raises the reason of the end: `failure` has it after that. None: the program left.
    The program gets the reason through `close_client`. `run` does not wait for that: `program_told` does.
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
        begun: Callable[[], None],
        usage_changed: Callable[[], None],
        watch: Watch,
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
        self._usage = usage
        # Called one time, at the first event that shows that OpenAI took the conversation.
        self._begun = begun
        self._usage_changed = usage_changed
        self._watch = watch
        self._sleep = sleep
        # Only the outbox writes to the program, until the end. So a slow program holds up nothing else.
        self._outbox = ProgramOutbox(self._send_to_client, watch.program_is_too_slow)
        # Each `response.create`: the id that OpenAI gets, and the id that the program chose.
        self._request_ids: dict[str, str | None] = {}
        self._upstream_event_seen = asyncio.Event()
        self._telling: asyncio.Task[None] | None = None

    async def run(self) -> None:
        from_client = asyncio.create_task(self._relay_client_events())
        from_upstream = asyncio.create_task(self._relay_upstream_events())
        to_client = asyncio.create_task(self._outbox.run())
        watching = asyncio.create_task(self._watch.run())
        try:
            await self._until_the_end(from_client, from_upstream, to_client, watching)
        except Exception as exc:
            self.failure = exc
        finally:
            # A cancelled request must still end the conversation at OpenAI.
            with CancelScope(shield=True):
                await self._end(self.failure, from_client, from_upstream, to_client, watching)

    async def program_told(self) -> None:
        """Wait until the program has the reason of the end, or until the router gave up."""
        if self._telling is not None:
            await self._telling

    async def _until_the_end(
        self,
        from_client: asyncio.Task[None],
        from_upstream: asyncio.Task[None],
        to_client: asyncio.Task[None],
        watching: asyncio.Task[None],
    ) -> None:
        """Return when the program leaves. Raise the reason in all other cases."""
        await self._first_end(from_client, from_upstream, to_client, watching)
        if from_upstream.done():
            from_upstream.result()
        if from_client.done() and from_client.exception() is None:
            return
        if watching.done():
            watching.result()
        if to_client.done():
            to_client.result()
        from_client.result()

    async def _first_end(self, from_client: asyncio.Task[None], *others: asyncio.Task[None]) -> None:
        await asyncio.wait({from_client, *others}, return_when=asyncio.FIRST_COMPLETED)
        if from_client.done() and isinstance(from_client.exception(), ConnectionClosed):
            # A send met a closed connection. The task that reads OpenAI knows why.
            await asyncio.wait(others, return_when=asyncio.FIRST_COMPLETED)

    async def _end(
        self,
        failure: Exception | None,
        from_client: asyncio.Task[None],
        from_upstream: asyncio.Task[None],
        to_client: asyncio.Task[None],
        watching: asyncio.Task[None],
    ) -> None:
        """The one end of each conversation, whoever ended it. Upstream events still arrive until the last step.

        Each step has a time limit: OpenAI cannot hold it up, and it does not wait for the program at all.
        The program hears the reason at the same time as the router asks for the last usage, because an
        open answer still costs money.
        """
        await stop_tasks(from_client, watching)
        self._outbox.take_no_more()
        self._telling = asyncio.create_task(self._tell_program(failure, to_client))
        try:
            await self._get_last_usage(from_upstream)
        finally:
            try:
                await stop_tasks(from_upstream)
            finally:
                await self._close_upstream()

    async def _tell_program(self, failure: Exception | None, to_client: asyncio.Task[None]) -> None:
        async def tell(answer_by: float) -> None:
            await self._send_last_events(to_client)
            await self._close_client(failure, answer_by)

        if self._client_ws.client_state == WebSocketState.DISCONNECTED:
            self._outbox.close()
        try:
            await say_goodbye(self._client_ws, tell, self._sleep)
        finally:
            # First, because a cancelled request can cut off the await.
            self._outbox.close()
            await stop_tasks(to_client)

    async def _send_last_events(self, to_client: asyncio.Task[None]) -> None:
        """A program that keeps up gets all of them. A slow one gets all but the sound."""
        if to_client.done():
            return  # It failed, so nothing can be sent.
        all_sent = asyncio.create_task(self._outbox.all_sent())
        # A program that keeps up needs no timer.
        await asyncio.sleep(0)
        if not all_sent.done():
            timeout = asyncio.ensure_future(self._sleep(LAST_SOUND_SECONDS))
            try:
                await asyncio.wait({all_sent, timeout, to_client}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                await stop_tasks(all_sent, timeout)
        await stop_tasks(to_client)
        await self._outbox.send_all_but_sound()

    async def _close_upstream(self) -> None:
        """A close that takes long goes on in the background: a cancelled one would leave the connection open."""
        closing = asyncio.create_task(self._upstream.close())
        _closing.add(closing)
        closing.add_done_callback(_forget_closed)
        timeout = asyncio.ensure_future(self._sleep(CLOSE_WAIT_SECONDS))
        try:
            await asyncio.wait({closing, timeout}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await stop_tasks(timeout)
        if closing.done():
            closing.result()

    async def _get_last_usage(self, from_upstream: asyncio.Task[None]) -> None:
        """Cancel the answers that are open or about to start, and wait a short time for their usage and
        for the last captions."""
        if from_upstream.done() or not self._usage.is_awaited:
            return
        cancels = asyncio.create_task(self._cancel_open_responses())
        timeout = asyncio.ensure_future(self._sleep(LAST_USAGE_WAIT_SECONDS))
        try:
            await asyncio.wait({cancels, timeout, from_upstream}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await stop_tasks(cancels, timeout)

    async def _cancel_open_responses(self) -> None:
        """Ends when no answer is open or expected, and no caption is on its way.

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
                self._outbox.put(json.dumps(refused.as_event()))
                continue
            self._watch.program_sent(checked.kind)
            if checked.kind != "response.create":
                await self._upstream.send(checked.text)
                continue
            # Always an id of the router: a program can choose none, or the same one for several events.
            # Then an error of OpenAI would not tell whether it is about this request.
            request_id = f"vcr_{uuid.uuid4().hex}"
            self._request_ids[request_id] = checked.event_id
            self._usage.answer_requested(request_id)
            try:
                await self._upstream.send(checked.with_event_id(request_id).text)
            except ConnectionClosed:
                self._usage.answer_not_requested(request_id)
                raise

    async def _relay_upstream_events(self) -> None:
        """Always ends with the reason why OpenAI ended the conversation."""
        try:
            async for message in self._upstream:
                text = message if isinstance(message, str) else bytes(message).decode("utf-8", errors="replace")
                event = json_object(text)
                if is_provider_key_error(event):
                    # The key is the router's. This failure gives the program a sentence without it.
                    raise UpstreamServiceError(status_code=401, backend=self._provider_name, body=None)
                had_begun = self._usage.begun
                usage_changed = self._usage.collect(event)
                if self._usage.begun and not had_begun:
                    self._begun()
                if usage_changed:
                    self._usage_changed()
                self._watch.openai_sent(event.get("type"))
                self._upstream_event_seen.set()
                self._words.hear(event)
                self._outbox.put(self._with_id_of_program(event, text), is_sound=event.get("type") == _SOUND)
        except ConnectionClosed as exc:
            raise provider_closed_error(self._provider_name, exc) from exc
        raise UpstreamTransportError("OpenAI 結束了這次對話，請重新開始")

    def _with_id_of_program(self, event: dict[str, Any], text: str) -> str:
        """An error about a `response.create` names the id of the router. The program gets its own one, or null."""
        error = event.get("error")
        request_id = error.get("event_id") if event.get("type") == "error" and isinstance(error, dict) else None
        if not isinstance(request_id, str) or request_id not in self._request_ids:
            return text
        return json.dumps({**event, "error": {**error, "event_id": self._request_ids[request_id]}})

    async def _send_to_client(self, text: str) -> None:
        try:
            await self._client_ws.send_text(text)
        except (RuntimeError, WebSocketDisconnect):
            # The program left. The task that reads from it sees that too, and ends the conversation.
            self._outbox.close()
