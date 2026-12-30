"""Keeps the row of one session whose sound the router relays up to date while the session goes on."""

from __future__ import annotations

import asyncio
import logging
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Generic, TypeVar

from src.application.database_threads import in_database_thread, store_in_database_thread
from src.infrastructure.gateways.realtime_proxy import stop_tasks

logger = logging.getLogger(__name__)

# The waits before the last write is tried again. After them the row stays open, and the next start ends it.
_LAST_WRITE_RETRY_SECONDS = (1, 4)

Row = TypeVar("Row")


class RelayedSessionRecord(ABC, Generic[Row]):
    """Writes in the background: the relay never waits for the database, and a failed write never ends it.

    Each write holds the whole usage up to now, so the next one repairs a write that failed.
    A subclass knows the row and the usage of its feature.
    """

    # Of the feature, for the log of the operator.
    name: str
    # The shortest time between two writes while the session goes on.
    seconds_between_writes: float = 0

    def __init__(self, *, clock: Callable[[], datetime], sleep: Callable[[float], Awaitable[Any]]) -> None:
        self._clock = clock
        self._sleep = sleep
        # None: OpenAI did not take the session. Then it has no row, because it never was.
        self._row: Row | None = None
        self._changed = asyncio.Event()
        self._ending = asyncio.Event()
        self._writer: asyncio.Task[None] | None = None

    @abstractmethod
    def _new_row(self, row_id: str, started_at: datetime) -> Row: ...

    @abstractmethod
    def _with_usage(self, row: Row) -> Row:
        """The row with the whole usage up to now."""

    @abstractmethod
    def _at_end(self, row: Row, ended_at: datetime, reason: str) -> Row:
        """The row with the last usage and the end."""

    @abstractmethod
    def _save(self, row: Row) -> None:
        """Store the usage of a session that goes on. It runs in a thread."""

    @abstractmethod
    def _finish(self, row: Row) -> None:
        """Store the end. It runs in a thread, and a repeated call must change nothing."""

    def begin(self) -> None:
        """OpenAI took the session."""
        self._row = self._new_row(uuid.uuid4().hex, self._clock())
        self._changed.set()  # The first write makes the row.
        self._writer = asyncio.create_task(self._write_changes(self._row))

    def usage_changed(self) -> None:
        self._changed.set()

    async def finish(self, reason: str) -> None:
        """Store the end. It never raises for the database."""
        if self._row is None or self._writer is None:
            return
        ended_at = self._clock()
        self._ending.set()
        self._changed.set()
        await asyncio.wait({self._writer})
        row = self._at_end(self._row, ended_at, reason)
        for wait in (*_LAST_WRITE_RETRY_SECONDS, None):
            try:
                await store_in_database_thread(self._finish, row)
                return
            except Exception:
                logger.exception("The end of a %s was not stored", self.name)
            if wait is not None:
                await self._sleep(wait)

    async def _write_changes(self, row: Row) -> None:
        while True:
            await self._changed.wait()
            if self._ending.is_set():
                return
            self._changed.clear()
            try:
                await in_database_thread(self._save, self._with_usage(row))
            except Exception:
                logger.exception("The usage of a %s was not stored", self.name)
            if self.seconds_between_writes:
                await self._until_next_write()

    async def _until_next_write(self) -> None:
        waits = (
            asyncio.ensure_future(self._sleep(self.seconds_between_writes)),
            asyncio.ensure_future(self._ending.wait()),
        )
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await stop_tasks(*waits)
