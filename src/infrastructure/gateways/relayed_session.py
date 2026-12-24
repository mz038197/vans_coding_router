"""One session whose sound the router relays (ADR 0118), from its first event to its end.

A Voice Conversation and a Realtime Translation (ADR 0120) are such sessions.
The feature gives its own rules as `SessionEvents`.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, NamedTuple, Protocol

from anyio import CancelScope
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState
from websockets.exceptions import ConnectionClosed

from src.domain.errors import UpstreamServiceError, UpstreamTransportError
from src.domain.relayed_session_end import CLOSE_WAIT_SECONDS, LAST_SOUND_SECONDS
from src.infrastructure.gateways.program_farewell import say_goodbye
from src.infrastructure.gateways.program_outbox import ProgramOutbox
from src.infrastructure.gateways.realtime_proxy import (
    UpstreamRealtimeSocket,
    is_provider_key_error,
    json_object,
    provider_closed_error,
    stop_tasks,
)

class CloseClient(Protocol):
    def __call__(self, failure: Exception | None, answer_by: float | None = None) -> Coroutine[Any, Any, None]:
        """Tell the program why the session ended, and close its socket. No failure: it ended normally.

        `answer_by`: the time of the event loop until which the program can read what is on its way.
        """


# The connections that take longer to close than the end of their session.
_closing: set[asyncio.Task[None]] = set()


def _forget_closed(closing: asyncio.Task[None]) -> None:
    _closing.discard(closing)
    if not closing.cancelled():
        closing.exception()  # Marks it as read. The connection is gone in both cases.


class Watch(Protocol):
    """Decides when the router ends the session."""

    def program_is_too_slow(self) -> None: ...

    async def run(self) -> None:
        """Always ends with the reason."""


class ToProgram(NamedTuple):
    text: str
    # A program that is too slow loses its sound first.
    is_sound: bool
    # OpenAI ended the session as asked, and nothing comes after this event.
    is_last: bool = False


SendToOpenAI = Callable[[str], Awaitable[None]]


class SessionEvents(Protocol):
    """The rules of one feature for the events of both sides. An exception of a method is the reason of the end."""

    # What the program gets when OpenAI closes the connection and gives no reason.
    openai_left: str
    # How long OpenAI can take for its last events at the end.
    last_events_seconds: float

    def opening(self) -> dict[str, Any]:
        """The router's own settings. OpenAI gets them before any event of the program."""

    async def from_program(self, text: str | None, send: SendToOpenAI) -> dict[str, Any] | None:
        """Pass one message of the program on with `send`. Or return the event that refuses it.

        None: the message is not text.
        """

    def from_openai(self, event: dict[str, Any], text: str) -> ToProgram:
        """What the program gets for this event. `text` is the event as OpenAI sent it."""

    def awaits_last_events(self) -> bool:
        """Whether the end must still wait for events of OpenAI."""

    async def finish(self, send: SendToOpenAI) -> None:
        """Ask OpenAI for its last events, and end when they are there. It can be cancelled at any time."""


class RelayedSession:
    """Relays the events of both sides until one side ends, and then ends the other side.

    `run` never raises the reason of the end: `failure` has it after that. None: the program left,
    or OpenAI ended the session as asked. The program gets the reason through `close_client`.
    `run` does not wait for that: `program_told` does.
    """

    def __init__(
        self,
        client_ws: WebSocket,
        upstream: UpstreamRealtimeSocket,
        provider_name: str,
        close_client: CloseClient,
        events: SessionEvents,
        *,
        watch: Watch,
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        self.failure: Exception | None = None
        self._client_ws = client_ws
        self._upstream = upstream
        self._provider_name = provider_name
        self._close_client = close_client
        self._events = events
        self._watch = watch
        self._sleep = sleep
        # Only the outbox writes to the program, until the end. So a slow program holds up nothing else.
        self._outbox = ProgramOutbox(self._send_to_client, watch.program_is_too_slow)
        self._telling: asyncio.Task[None] | None = None
        self._ended_as_asked = False
        # The first of them that ends, ends the session. The end cancels the others.
        self._holding: tuple[asyncio.Task[None], ...] = ()

    @property
    def is_ending(self) -> bool:
        """The program left, or the router ends the session. Events of OpenAI can still arrive."""
        return any(task.done() or task.cancelling() for task in self._holding)

    async def run(self) -> None:
        from_client = asyncio.create_task(self._relay_client_events())
        from_upstream = asyncio.create_task(self._relay_upstream_events())
        to_client = asyncio.create_task(self._outbox.run())
        watching = asyncio.create_task(self._watch.run())
        self._holding = (from_client, to_client, watching)
        try:
            await self._until_the_end(from_client, from_upstream, to_client, watching)
        except Exception as exc:
            self.failure = exc
        finally:
            # A cancelled request must still end the session at OpenAI.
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
        """Return at a normal end. Raise the reason in all other cases."""
        await self._first_end(from_client, from_upstream, to_client, watching)
        if from_upstream.done():
            from_upstream.result()
            if self._outbox.dropped_sound:
                # The last events were too much for the program. The watch is about to say so.
                await watching
            self._ended_as_asked = True
            return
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
        """The one end of each session, whoever ended it. Upstream events still arrive until the last step.

        Each step has a time limit: OpenAI cannot hold it up, and it does not wait for the program at all.
        The program hears the reason at the same time as the router asks OpenAI for its last events, because
        an open session still costs money.
        """
        await stop_tasks(from_client, watching)
        self._outbox.take_no_more()
        self._telling = asyncio.create_task(self._tell_program(failure, to_client))
        try:
            await self._get_last_events(from_upstream)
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
        """A program that keeps up gets all of them. A slow one gets all but the sound.

        After an end that was asked for, a slow one gets the sound too: it is the last part of what it wants.
        """
        if to_client.done():
            return  # It failed, so nothing can be sent.
        all_sent = asyncio.create_task(self._outbox.all_sent())
        # A program that keeps up needs no timer.
        await asyncio.sleep(0)
        if not all_sent.done():
            waits = [all_sent]
            if not self._ended_as_asked:
                waits.append(asyncio.ensure_future(self._sleep(LAST_SOUND_SECONDS)))
            try:
                await asyncio.wait({*waits, to_client}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                # Also when the 2 minutes are over: nothing else can then be in a send.
                await stop_tasks(*waits, to_client)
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

    async def _get_last_events(self, from_upstream: asyncio.Task[None]) -> None:
        if from_upstream.done() or not self._events.awaits_last_events():
            return
        finishing = asyncio.create_task(self._events.finish(self._upstream.send))
        timeout = asyncio.ensure_future(self._sleep(self._events.last_events_seconds))
        try:
            await asyncio.wait({finishing, timeout, from_upstream}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await stop_tasks(finishing, timeout)

    async def _relay_client_events(self) -> None:
        """Ends when the program leaves."""
        await self._upstream.send(json.dumps(self._events.opening()))
        while True:
            message = await self._client_ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            refusal = await self._events.from_program(message.get("text"), self._upstream.send)
            if refusal is not None:
                self._outbox.put(json.dumps(refusal))

    async def _relay_upstream_events(self) -> None:
        """Ends after the last event of a session that OpenAI ended as asked. Raises the reason of any other end."""
        try:
            async for message in self._upstream:
                text = message if isinstance(message, str) else bytes(message).decode("utf-8", errors="replace")
                event = json_object(text)
                if is_provider_key_error(event):
                    # The key is the router's. This failure gives the program a sentence without it.
                    raise UpstreamServiceError(status_code=401, backend=self._provider_name, body=None)
                to_program = self._events.from_openai(event, text)
                self._outbox.put(to_program.text, is_sound=to_program.is_sound)
                if to_program.is_last:
                    return
        except ConnectionClosed as exc:
            raise provider_closed_error(self._provider_name, exc) from exc
        raise UpstreamTransportError(self._events.openai_left)

    async def _send_to_client(self, text: str) -> None:
        try:
            await self._client_ws.send_text(text)
        except (RuntimeError, WebSocketDisconnect):
            # The program left. The task that reads from it sees that too, and ends the session.
            self._outbox.close()
