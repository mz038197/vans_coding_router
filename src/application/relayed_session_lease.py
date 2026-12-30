"""The model of one session whose sound the router relays, with one slot of its key pool."""

from __future__ import annotations

from collections.abc import Callable

from src.application.running_relayed_sessions import Lease, PoolSlot, RunningRelayedSessions
from src.application.vcr_auto_walk import VcrAutoWalk
from src.domain.voice_conversation import is_openai_model
from src.infrastructure.gateways.realtime_proxy import RealtimeUpstreamTarget, UpstreamUrl
from src.infrastructure.gateways.routing_gateway import RoutingGateway


async def lease_openai_model(
    sessions: RunningRelayedSessions,
    gateway: RoutingGateway,
    user_id: int,
    model_ids: list[str],
    *,
    upstream_url: UpstreamUrl,
    not_supported: Callable[[], Exception],
) -> Lease:
    """The Model ID that answers, with its slot: the first free OpenAI model of `model_ids`.

    A named model is the only one of its list, and it takes a slot too. The caller checks first that the
    person can use these models.
    """
    candidates = [candidate for candidate in model_ids if is_openai_model(candidate)]
    if not candidates:
        raise not_supported()

    async def lease(candidate: str) -> tuple[RealtimeUpstreamTarget, PoolSlot]:
        return await sessions.take_slot(
            user_id,
            target_with_key_of=lambda leased: gateway.realtime_target_with_key_of(leased, candidate, upstream_url),
            lease=lambda wait: gateway.lease_realtime(candidate, wait=wait, upstream_url=upstream_url),
        )

    hit = await VcrAutoWalk().run(candidates, lease)
    return Lease(hit.model_id, *hit.value)
