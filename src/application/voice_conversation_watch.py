"""Watches one Voice Conversation, and tells when the router must end it (ADR 0118)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from src.domain.errors import VoiceConversationError
from src.domain.voice_conversation_end import (
    CHECK_WAIT_SECONDS,
    IDLE_SECONDS,
    LONGEST_SECONDS,
    RECHECK_SECONDS,
    UNANSWERED_CHECKS,
    VoiceConversationCheckFailedError,
    VoiceConversationIdleError,
    VoiceConversationReplacedError,
    VoiceConversationTooLongError,
    VoiceConversationTooSlowError,
    is_activity_from_openai,
    is_activity_of_program,
)
from src.infrastructure.gateways.realtime_proxy import stop_tasks

logger = logging.getLogger(__name__)


class VoiceConversationWatch:
    """It never sends anything itself, so a slow program or a slow OpenAI cannot hold it up."""

    def __init__(
        self,
        *,
        answering: Callable[[], bool],
        check: Callable[[], Awaitable[None]],
        replaced: asyncio.Event,
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        self._answering = answering
        # Raises a VoiceConversationError when the conversation is not allowed any more.
        self._check = check
        self._replaced = replaced
        self._sleep = sleep
        self._active = asyncio.Event()
        self._too_slow = asyncio.Event()

    def program_sent(self, kind: str) -> None:
        if is_activity_of_program(kind):
            self._active.set()

    def openai_sent(self, kind: object) -> None:
        if is_activity_from_openai(kind):
            self._active.set()

    def program_is_too_slow(self) -> None:
        self._too_slow.set()

    async def run(self) -> None:
        """Always ends with the reason why the router ends the conversation."""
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
        raise VoiceConversationReplacedError()

    async def _until_too_slow(self) -> None:
        await self._too_slow.wait()
        raise VoiceConversationTooSlowError()

    async def _until_too_long(self) -> None:
        await self._sleep(LONGEST_SECONDS)
        raise VoiceConversationTooLongError()

    async def _until_idle(self) -> None:
        while True:
            self._active.clear()
            waits = [asyncio.ensure_future(self._active.wait())]
            # The end of an answer is an activity too, so the 3 minutes start there.
            if not self._answering():
                waits.append(asyncio.ensure_future(self._sleep(IDLE_SECONDS)))
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                if not self._active.is_set():
                    waits[-1].result()
                    raise VoiceConversationIdleError()
            finally:
                await stop_tasks(*waits)

    async def _until_refused(self) -> None:
        unanswered = 0
        check: asyncio.Future[None] | None = None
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
                    check = None
                    if failure is None:
                        unanswered = 0
                        continue
                    if isinstance(failure, VoiceConversationError):
                        raise failure
                    logger.error("The check of a running Voice Conversation failed", exc_info=failure)
                # A check that hangs stays: a second one next to it would only take one more thread.
                unanswered += 1
                if unanswered >= UNANSWERED_CHECKS:
                    raise VoiceConversationCheckFailedError()
        finally:
            if check is not None:
                await stop_tasks(check)
