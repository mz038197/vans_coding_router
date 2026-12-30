"""Watches one session whose sound the router relays, and tells when the router must end it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from typing import Any

from src.application.database_threads import in_database_thread
from src.application.running_relayed_sessions import RunningRelayedSession
from src.domain.entities.auth import AuthContext
from src.domain.ports.router_repository import RouterRepositoryPort
from src.domain.relayed_session_end import (
    CHECK_WAIT_SECONDS,
    IDLE_SECONDS,
    LONGEST_SECONDS,
    RECHECK_SECONDS,
    UNANSWERED_CHECKS,
    EndReasons,
)
from src.infrastructure.gateways.realtime_proxy import stop_tasks

logger = logging.getLogger(__name__)


def _refusal_now(
    repo: RouterRepositoryPort,
    api_key: str,
    auth: AuthContext,
    model_id: str,
    shelf_model_ids: Callable[[AuthContext], Collection[str]],
    reasons: EndReasons,
) -> Exception | None:
    """Why the running session is not allowed any more. None: it still is. It reads the database."""
    _context, refusal = repo.verify_api_key_with_reason(api_key, record_use=False)
    if refusal in ("expired", "not_started") and auth.session_id is not None:
        return reasons.class_ended()
    if refusal is not None:
        return reasons.key_invalid()
    if model_id not in shelf_model_ids(auth):
        return reasons.model_removed()
    return None


class RelayedSessionWatch:
    """It never sends anything itself, so a slow program or a slow OpenAI cannot hold it up."""

    def __init__(
        self,
        name: str,
        reasons: EndReasons,
        *,
        check: Callable[[], Awaitable[Exception | None]],
        replaced: asyncio.Event,
        sleep: Callable[[float], Awaitable[Any]],
        busy: Callable[[], bool] = lambda: False,
    ) -> None:
        # Of the feature, for the log of the operator.
        self._name = name
        self._reasons = reasons
        # Gives the reason when the session is not allowed any more. When it raises, it has no answer.
        self._check = check
        self._replaced = replaced
        self._sleep = sleep
        # While it is true, the session cannot be idle. Its end must come with an `active`.
        self._busy = busy
        self._active = asyncio.Event()
        self._too_slow = asyncio.Event()

    def active(self) -> None:
        """Somebody uses the session, so the idle time starts again."""
        self._active.set()

    def program_is_too_slow(self) -> None:
        self._too_slow.set()

    async def run(self) -> None:
        """Always ends with the reason why the router ends the session."""
        rules = [
            asyncio.create_task(rule())
            for rule in (
                self._until_replaced,
                self._until_refused,
                self._until_too_long,
                self._until_too_slow,
                self._until_idle,
            )
        ]
        try:
            await asyncio.wait(rules, return_when=asyncio.FIRST_COMPLETED)
            for rule in rules:
                if rule.done():
                    rule.result()
        finally:
            await stop_tasks(*rules)

    async def _until_replaced(self) -> None:
        await self._replaced.wait()
        raise self._reasons.replaced()

    async def _until_too_long(self) -> None:
        await self._sleep(LONGEST_SECONDS)
        raise self._reasons.too_long()

    async def _until_too_slow(self) -> None:
        await self._too_slow.wait()
        raise self._reasons.too_slow()

    async def _until_idle(self) -> None:
        while True:
            self._active.clear()
            waits = [asyncio.ensure_future(self._active.wait())]
            if not self._busy():
                waits.append(asyncio.ensure_future(self._sleep(IDLE_SECONDS)))
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                if not self._active.is_set():
                    waits[-1].result()
                    raise self._reasons.idle()
            finally:
                await stop_tasks(*waits)

    async def _until_refused(self) -> None:
        unanswered = 0
        check: asyncio.Future[Exception | None] | None = None
        try:
            while True:
                if check is None:
                    await self._sleep(RECHECK_SECONDS)
                    check = asyncio.ensure_future(self._check())
                timeout = asyncio.ensure_future(self._sleep(CHECK_WAIT_SECONDS))
                try:
                    await asyncio.wait({check, timeout}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    await stop_tasks(timeout)
                if check.done():
                    failure = check.exception()
                    refusal = None if failure is not None else check.result()
                    check = None
                    if refusal is not None:
                        raise refusal
                    if failure is None:
                        unanswered = 0
                        continue
                    logger.error("The check of a running %s failed", self._name, exc_info=failure)
                # A check that hangs stays: a second one next to it would only take one more thread.
                unanswered += 1
                if unanswered >= UNANSWERED_CHECKS:
                    raise self._reasons.check_failed()
        finally:
            if check is not None:
                await stop_tasks(check)


def watch_running_session(
    name: str,
    reasons: EndReasons,
    running: RunningRelayedSession,
    repo: RouterRepositoryPort,
    api_key: str,
    auth: AuthContext,
    shelf_model_ids: Callable[[AuthContext], Collection[str]],
    *,
    sleep: Callable[[float], Awaitable[Any]],
    busy: Callable[[], bool] = lambda: False,
) -> RelayedSessionWatch:
    """The watch with the check of the key, the sitting and the model that answers."""
    return RelayedSessionWatch(
        name,
        reasons,
        check=lambda: in_database_thread(
            _refusal_now, repo, api_key, auth, running.lease.model_id, shelf_model_ids, reasons
        ),
        replaced=running.replaced,
        sleep=sleep,
        busy=busy,
    )
