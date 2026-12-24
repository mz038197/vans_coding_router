"""One Voice Conversation for each person (ADR 0118): a new one ends the old one.

It holds only because the router runs as one process.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from src.infrastructure.gateways.realtime_proxy import RealtimeUpstreamTarget


class PoolSlot:
    """One slot of a key pool. For a moment, the old and the new conversation of a person can share it."""

    def __init__(self, release: Callable[[], Awaitable[None]]) -> None:
        self._release = release
        self._holders = 1

    def share(self) -> PoolSlot:
        self._holders += 1
        return self

    async def leave(self) -> None:
        self._holders -= 1
        if self._holders == 0:
            await self._release()


@dataclass(eq=False)
class RunningVoiceConversation:
    user_id: int
    # The order in which the programs asked, not the order in which OpenAI answered.
    number: int
    target: RealtimeUpstreamTarget
    slot: PoolSlot
    # OpenAI took it. Before that, it can still refuse, and then nothing changes for the older one.
    begun: bool = False
    replaced: asyncio.Event = field(default_factory=asyncio.Event)


class RunningVoiceConversations:
    """The conversations that hold a slot: from the lease, until the last usage is there."""

    def __init__(self) -> None:
        self._numbers = itertools.count()
        self._by_user: dict[int, list[RunningVoiceConversation]] = {}

    def next_number(self) -> int:
        return next(self._numbers)

    def latest_of(self, user_id: int) -> RunningVoiceConversation | None:
        running = self._by_user.get(user_id)
        return running[-1] if running else None

    def add(self, conversation: RunningVoiceConversation) -> None:
        self._by_user.setdefault(conversation.user_id, []).append(conversation)

    def begin(self, conversation: RunningVoiceConversation) -> None:
        """OpenAI took the conversation, so it ends each older one, also one that OpenAI did not take yet.

        A newer one that begins later ends this one. When the newer one began first, this one ends now.
        """
        conversation.begun = True
        running = self._by_user[conversation.user_id]
        newest = max(other.number for other in running if other.begun)
        for other in running:
            if other.number < newest:
                other.replaced.set()

    async def end(self, conversation: RunningVoiceConversation) -> None:
        running = self._by_user[conversation.user_id]
        running.remove(conversation)
        if not running:
            del self._by_user[conversation.user_id]
        await conversation.slot.leave()
