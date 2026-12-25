"""The events that wait for the program of one session whose sound the router relays (ADR 0118)."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from typing import ClassVar

# In characters. An event is almost only base64, so a character is a byte. The longest answer of a Voice
# Conversation (2048 tokens) has about 100 seconds of sound, which is about 7 million characters.
MOST_FOR_ONE_PROGRAM = 8 * 1024 * 1024
# The machine has 1 GB for everything, and a whole class can speak at the same time.
MOST_FOR_ALL_PROGRAMS = 256 * 1024 * 1024
# A program that keeps up never pays for the slow ones.
ALWAYS_FOR_ONE_PROGRAM = 1024 * 1024


class ProgramOutbox:
    """Sends the events one after the other, so that a slow program holds up only this queue.

    OpenAI sends sound faster than real time, and a program often reads it as fast as it plays it. The
    relay must read OpenAI in that time too: for the usage, and for the pings of the connection.
    """

    # Of all sessions of all features. It holds only because the router runs as one process.
    waiting_for_all: ClassVar[int] = 0

    def __init__(self, send: Callable[[str], Awaitable[None]], too_slow: Callable[[], None]) -> None:
        self._send = send
        self._too_slow = too_slow
        # Each event, and whether it is sound.
        self._events: deque[tuple[str, bool]] = deque()
        # It stays here when `run` is cancelled in the middle of a send.
        self._in_send: tuple[str, bool] | None = None
        # With the event that is in `send` now.
        self._size = 0
        self._closed = False
        self._takes_sound = True
        self._added = asyncio.Event()
        self._empty = asyncio.Event()
        self._empty.set()

    @property
    def dropped_sound(self) -> bool:
        """The program was too far behind, and the session must end for that."""
        return not self._takes_sound

    def put(self, text: str, *, is_sound: bool = False) -> None:
        """It never waits. When the program is too far behind, it drops the sound and says so."""
        if self._closed or (is_sound and not self._takes_sound):
            return
        if self._size and self._is_too_much(len(text)):
            self._drop_sound()
            self._too_slow()
            if is_sound or self._is_too_much(len(text)):
                return
        self._events.append((text, is_sound))
        self._resize(len(text))
        self._empty.clear()
        self._added.set()

    async def run(self) -> None:
        """Send until the task is cancelled."""
        while True:
            await self._added.wait()
            self._added.clear()
            await self._send_waiting()

    def take_no_more(self) -> None:
        """What waits stays, and nothing comes after it."""
        self._closed = True

    async def all_sent(self) -> None:
        """Also returns when nobody takes the events any more."""
        await self._empty.wait()

    async def send_all_but_sound(self) -> None:
        """Send the last events, after the task of `run` was cancelled."""
        if self._in_send is not None:
            self._events.appendleft(self._in_send)
            self._in_send = None
        self._drop_sound()
        await self._send_waiting()

    def close(self) -> None:
        """Drop what still waits, and take nothing more."""
        self._closed = True
        self._events.clear()
        self._in_send = None
        self._resize(-self._size)
        self._empty.set()

    async def _send_waiting(self) -> None:
        while self._events:
            self._in_send = event = self._events.popleft()
            await self._send(event[0])
            # `close` during the send already took the size away.
            if self._in_send is not None:
                self._in_send = None
                self._resize(-len(event[0]))
            # A send that does not wait would keep the other sessions waiting.
            await asyncio.sleep(0)
        self._empty.set()

    def _drop_sound(self) -> None:
        self._takes_sound = False
        self._resize(-sum(len(text) for text, is_sound in self._events if is_sound))
        self._events = deque(event for event in self._events if not event[1])

    def _is_too_much(self, more: int) -> bool:
        size = self._size + more
        return size > MOST_FOR_ONE_PROGRAM or (
            size > ALWAYS_FOR_ONE_PROGRAM and ProgramOutbox.waiting_for_all + more > MOST_FOR_ALL_PROGRAMS
        )

    def _resize(self, change: int) -> None:
        self._size += change
        ProgramOutbox.waiting_for_all += change
