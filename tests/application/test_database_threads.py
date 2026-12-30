"""Database calls run in threads of their own, and a store does not get lost (ADR 0127)."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading

import pytest

from src.application.database_threads import (
    DATABASE_THREADS,
    in_database_thread,
    store_in_database_thread,
    wait_for_stores,
)


class Gate:
    """A database call that waits until the test opens the gate."""

    def __init__(self) -> None:
        self.opened = threading.Event()
        self.waiting = threading.Semaphore(0)

    def __call__(self) -> None:
        self.waiting.release()
        assert self.opened.wait(10)


@pytest.fixture
def gate():
    made = Gate()
    yield made
    made.opened.set()


async def _fill_all_threads(gate: Gate) -> list[asyncio.Task]:
    tasks = [asyncio.create_task(in_database_thread(gate)) for _ in range(DATABASE_THREADS)]
    for _ in tasks:
        assert await asyncio.to_thread(gate.waiting.acquire, timeout=10)
    return tasks


@pytest.mark.parametrize("run", [in_database_thread, store_in_database_thread])
def test_a_call_runs_in_another_thread_with_the_context_of_the_caller(run):
    who = contextvars.ContextVar("who")

    def call(first, *, second):
        return first, second, who.get(), threading.current_thread()

    async def scenario():
        who.set("caller")
        return await run(call, 1, second=2)

    first, second, seen, thread = asyncio.run(scenario())
    assert (first, second, seen) == (1, 2, "caller")
    assert thread is not threading.current_thread()


@pytest.mark.parametrize("run", [in_database_thread, store_in_database_thread])
def test_an_error_of_the_call_reaches_the_caller(run):
    def call():
        raise ValueError("no database")

    with pytest.raises(ValueError, match="no database"):
        asyncio.run(run(call))


def test_other_threads_still_work_while_every_database_thread_waits(gate):
    async def scenario():
        tasks = await _fill_all_threads(gate)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 5) == "free"
        gate.opened.set()
        await asyncio.gather(*tasks)

    asyncio.run(scenario())


def test_a_cancelled_store_that_already_runs_goes_on_to_its_end(gate):
    stored = []

    def store():
        gate()
        stored.append("row")

    async def scenario():
        task = asyncio.create_task(store_in_database_thread(store))
        assert await asyncio.to_thread(gate.waiting.acquire, timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.opened.set()
        assert await wait_for_stores(10)

    asyncio.run(scenario())
    assert stored == ["row"]


def test_a_cancelled_store_that_still_waits_for_a_thread_runs_later(gate):
    ran = []

    async def scenario():
        blockers = await _fill_all_threads(gate)
        store = asyncio.create_task(store_in_database_thread(ran.append, "store"))
        read = asyncio.create_task(in_database_thread(ran.append, "read"))
        await asyncio.sleep(0)
        store.cancel()
        read.cancel()
        await asyncio.wait({store, read})
        assert store.cancelled() and read.cancelled()
        gate.opened.set()
        assert await wait_for_stores(10)
        await asyncio.gather(*blockers)

    asyncio.run(scenario())
    assert ran == ["store"]


def test_a_store_that_fails_after_its_caller_left_is_in_the_log(gate, caplog):
    def store():
        gate()
        raise ValueError("no database")

    async def scenario():
        task = asyncio.create_task(store_in_database_thread(store))
        # The caller must wait already. to_thread does not always give the loop a turn: it can be ready at once.
        await asyncio.sleep(0)
        assert await asyncio.to_thread(gate.waiting.acquire, timeout=10)
        task.cancel()
        await asyncio.wait({task})
        gate.opened.set()
        while not caplog.records:
            await asyncio.sleep(0.01)

    with caplog.at_level(logging.ERROR, logger="src"):
        asyncio.run(asyncio.wait_for(scenario(), 10))
    assert [record.getMessage() for record in caplog.records] == ["A database store failed after its caller was cancelled"]


def test_the_wait_for_the_stores_has_a_limit(gate):
    async def scenario():
        task = asyncio.create_task(store_in_database_thread(gate))
        assert await asyncio.to_thread(gate.waiting.acquire, timeout=10)
        assert await asyncio.wait_for(wait_for_stores(0.05), 5) is False
        gate.opened.set()
        await task
        assert await wait_for_stores(10) is True

    asyncio.run(scenario())
