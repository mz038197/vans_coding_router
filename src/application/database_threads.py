"""The threads that only the database calls use, so that a slow database does not stop the event loop (ADR 0127)."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import Any

logger = logging.getLogger(__name__)

# More than the connections of the pool: a call then waits at the pool, which has a time limit.
DATABASE_THREADS = 16

_threads = ThreadPoolExecutor(max_workers=DATABASE_THREADS, thread_name_prefix="database")
_running_stores: set[Future[Any]] = set()


async def in_database_thread[**P, T](call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run the call in a database thread, with the context variables of the caller.

    A cancelled caller takes back a call that did not start yet. Use store_in_database_thread
    for a write that must not get lost.
    """
    return await asyncio.wrap_future(_submit(call, *args, **kwargs))


def store_in_database_thread[**P, T](
    call: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> Coroutine[Any, Any, T]:
    """The same, but the call runs to its end also when the caller is cancelled.

    The store starts at once, before the caller awaits the result. A caller can thus do something
    else first, such as give a slot back.
    """
    store = _submit(call, *args, **kwargs)
    _running_stores.add(store)
    store.add_done_callback(_running_stores.discard)
    return _result_of(store)


async def _result_of[T](store: Future[T]) -> T:
    result = asyncio.wrap_future(store)
    try:
        return await asyncio.shield(result)
    except asyncio.CancelledError:
        # Nobody waits for the result now, so an error would leave no sign.
        result.add_done_callback(_log_failure)
        raise


async def wait_for_stores(timeout: float) -> bool:
    """Wait until every store has ended. False: some still run after the timeout, and they go on."""
    ends_at = time.monotonic() + timeout
    while running := list(_running_stores):
        left = ends_at - time.monotonic()
        if left <= 0:
            return False
        await asyncio.to_thread(wait, running, left)
    return True


def _submit(call: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
    context = contextvars.copy_context()
    return _threads.submit(functools.partial(context.run, call, *args, **kwargs))


def _log_failure(store: asyncio.Future[Any]) -> None:
    if (error := store.exception()) is not None:
        logger.error("A database store failed after its caller was cancelled", exc_info=error)
