"""The events that wait for the program of one Voice Conversation (ADR 0118)."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from typing import ClassVar

# In characters. An event is almost only base64, so a character is a byte. The longest answer (2048
# tokens) has about 100 seconds of sound, which is about 7 million characters.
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

    # Of all conversations. It holds only because the router runs as one process.
    waiting_for_all: ClassVar[int] = 0

    def __init__(self, send: Callable[[str], Awaitable[None]], too_slow: Callable[[], None]) -> None:
        self._send = send
        self._too_slow = too_slow
        self._events: deque[str] = deque()
        # With the event that is in `send` now.
        self._size = 0
        self._closed = False
        self._added = asyncio.Event()
        self._empty = asyncio.Event()
        self._empty.set()

    def put(self, text: str) -> None:
        """It never waits. When the program is too far behind, it drops everything and says so."""
        if self._closed:
            return
        if self._size and self._is_too_much(len(text)):
            self.close()
            self._too_slow()
            return
        self._events.append(text)
        self._resize(len(text))
        self._empty.clear()
        self._added.set()

    async def run(self) -> None:
        """Send until the task is cancelled."""
        while True:
            await self._added.wait()
            self._added.clear()
            while self._events:
                text = self._events.popleft()
                await self._send(text)
                if not self._closed:
                    self._resize(-len(text))
                # A send that does not wait would keep the other conversations waiting.
                await asyncio.sleep(0)
            self._empty.set()

    async def all_sent(self) -> None:
        """Also returns when nobody takes the events any more."""
        await self._empty.wait()

    def close(self) -> None:
        """Drop what still waits, and take nothing more."""
        self._closed = True
        self._events.clear()
        self._resize(-self._size)
        self._empty.set()

    def _is_too_much(self, more: int) -> bool:
        size = self._size + more
        return size > MOST_FOR_ONE_PROGRAM or (
            size > ALWAYS_FOR_ONE_PROGRAM and ProgramOutbox.waiting_for_all + more > MOST_FOR_ALL_PROGRAMS
        )

    def _resize(self, change: int) -> None:
        self._size += change
        ProgramOutbox.waiting_for_all += change
