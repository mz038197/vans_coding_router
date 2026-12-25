"""The model of one session whose sound the router relays, with one slot of its key pool."""

from __future__ import annotations

from collections.abc import Callable

from src.application.running_relayed_sessions import Lease, PoolSlot, RunningRelayedSessions
from src.application.vcr_auto_walk import VcrAutoWalk
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID
from src.domain.voice_conversation import is_openai_model
from src.infrastructure.gateways.realtime_proxy import RealtimeUpstreamTarget, UpstreamUrl
from src.infrastructure.gateways.routing_gateway import RoutingGateway


async def lease_openai_model(
    sessions: RunningRelayedSessions,
    gateway: RoutingGateway,
    user_id: int,
    model_id: str,
    *,
    shelf_model_ids: Callable[[], list[str]],
    upstream_url: UpstreamUrl,
    not_supported: Callable[[], Exception],
) -> Lease:
    """The Model ID that answers, with its slot. A named model takes a slot too.

    `vcr-auto` takes the first free OpenAI model of the shelf. The caller checks first that the person
    can use `model_id`.
    """
    named = [model_id] if model_id != VCR_AUTO_MODEL_ID else shelf_model_ids()
    candidates = [candidate for candidate in named if is_openai_model(candidate)]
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
