"""The sessions of one feature whose sound the router relays: one for each person, and a new one ends the old one.

Each feature has its own `RunningRelayedSessions`, so its sessions never end those of another feature.
It holds only because the router runs as one process.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from anyio import CancelScope

from src.infrastructure.gateways.realtime_proxy import (
    RealtimeUpstreamTarget,
    UpstreamConnect,
    UpstreamRealtimeSocket,
    connect_upstream,
)
from src.infrastructure.gateways.relayed_session import CloseClient, RelayedSession
from src.infrastructure.gateways.slot_policy import wait_for_pool_slot


class PoolSlot:
    """One slot of a key pool. For a moment, the old and the new session of a person can share it."""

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


@dataclass(frozen=True)
class Lease:
    """The model that answers, and its slot."""

    model_id: str
    target: RealtimeUpstreamTarget
    slot: PoolSlot


@dataclass(eq=False)
class RunningRelayedSession:
    user_id: int
    # The order in which the programs asked, not the order in which OpenAI answered.
    number: int
    lease: Lease
    # OpenAI took it. Before that, it can still refuse, and then nothing changes for the older one.
    begun: bool = False
    replaced: asyncio.Event = field(default_factory=asyncio.Event)
    # None: there is no connection to OpenAI yet.
    relay: RelayedSession | None = None


@dataclass(frozen=True)
class ConnectedSession:
    """What a feature makes of a connection to OpenAI. Both functions get the reason of the end.

    No reason: the program left, its request was cancelled, or OpenAI ended the session as the program asked.
    """

    relay: RelayedSession
    # At once after the end, with no wait. It gives what it started, and `run` waits for that after the slot is free.
    ended: Callable[[Exception | None], Awaitable[None] | None] | None = None
    # After the slot is free. A cancelled request does not stop it.
    store_end: Callable[[Exception | None], Awaitable[None]] | None = None


class RunningRelayedSessions:
    """The sessions that hold a slot: from the lease, until the last events of OpenAI are there."""

    def __init__(self) -> None:
        self._numbers = itertools.count()
        self._by_user: dict[int, list[RunningRelayedSession]] = {}

    async def run(
        self,
        user_id: int | None,
        *,
        lease: Callable[[], Awaitable[Lease]],
        connect: UpstreamConnect,
        connected: Callable[[RunningRelayedSession, UpstreamRealtimeSocket], ConnectedSession],
        close_client: CloseClient,
        log_failure: Callable[[Exception], None],
    ) -> None:
        """Hold one session until it ends. `close_client` gets the reason, also of a refusal.

        `log_failure` gets it too, one time and without a wait for the program. It does not get a normal end.
        `lease` must refuse a person that is None.
        """
        number = next(self._numbers)
        try:
            leased = await lease()
        except Exception as exc:
            log_failure(exc)
            await close_client(exc)
            return
        running = RunningRelayedSession(user_id, number, leased)
        self._by_user.setdefault(user_id, []).append(running)
        session: ConnectedSession | None = None
        failure: Exception | None = None
        started: Awaitable[None] | None = None
        try:
            try:
                upstream = await connect_upstream(leased.target, connect)
            except Exception as exc:
                log_failure(exc)
                await close_client(exc)
                return
            session = connected(running, upstream)
            running.relay = session.relay
            try:
                await session.relay.run()
            finally:
                failure = session.relay.failure
                # No await here, so a cancelled request cannot cut it off.
                if failure is not None:
                    log_failure(failure)
                if session.ended is not None:
                    started = session.ended(failure)
        finally:
            # A cancelled request must still store the end. The slot does not wait for the database.
            with CancelScope(shield=True):
                try:
                    await self._end(running)
                    if started is not None:
                        await started
                finally:
                    if session is not None and session.store_end is not None:
                        await session.store_end(failure)
            # The session is over. A slow program can still need some time for the reason.
            if session is not None:
                await session.relay.program_told()

    async def take_slot(
        self,
        user_id: int,
        *,
        target_with_key_of: Callable[[RealtimeUpstreamTarget], RealtimeUpstreamTarget | None],
        lease: Callable[[bool], Awaitable[tuple[RealtimeUpstreamTarget, Callable[[], Awaitable[None]]]]],
    ) -> tuple[RealtimeUpstreamTarget, PoolSlot]:
        """A slot for a new session of this person. `lease` gets whether it can wait for a free one.

        `target_with_key_of` gives the target on the key of an older session. None: that key does not fit.
        """
        wait = wait_for_pool_slot.get()
        earlier = self._by_user.get(user_id)
        if wait and earlier:
            # All slots are taken, and this session replaces one that has a slot. It shares that slot, so
            # it does not wait for the end of the old one, and a refusal changes nothing there.
            target = target_with_key_of(earlier[-1].lease.target)
            if target is not None:
                return target, earlier[-1].lease.slot.share()
        target, release = await lease(wait)
        return target, PoolSlot(release)

    def begin(self, session: RunningRelayedSession) -> None:
        """OpenAI took the session, so it ends each older one, also one that OpenAI did not take yet.

        A newer one that begins later ends this one. When the newer one began first, this one ends now.
        A session that is ending already replaces nothing: nobody would have a session then.
        """
        if session.relay is not None and session.relay.is_ending:
            return
        session.begun = True
        running = self._by_user[session.user_id]
        newest = max(other.number for other in running if other.begun)
        for other in running:
            if other.number < newest:
                other.replaced.set()

    async def _end(self, session: RunningRelayedSession) -> None:
        running = self._by_user[session.user_id]
        running.remove(session)
        if not running:
            del self._by_user[session.user_id]
        await session.lease.slot.leave()
