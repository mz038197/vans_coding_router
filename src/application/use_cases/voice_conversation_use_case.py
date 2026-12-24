"""Voice Conversations (ADR 0118): who gets one at /v1/realtime, with which model, and its key pool slot."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

from anyio import CancelScope
from fastapi import WebSocket

from src.application.running_voice_conversations import (
    PoolSlot,
    RunningVoiceConversation,
    RunningVoiceConversations,
)
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.vcr_auto_walk import VcrAutoWalk
from src.application.voice_conversation_record import VoiceConversationRecord
from src.application.voice_conversation_watch import VoiceConversationWatch
from src.domain.entities.auth import AuthContext
from src.domain.errors import (
    VoiceConversationNoCaptionsError,
    VoiceConversationNotSupportedError,
    VoiceConversationUserRequiredError,
)
from src.domain.live_call import month_name, month_range
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID
from src.domain.voice_conversation import CAPTION_MODEL_ID, is_openai_model, names_a_conversation_model
from src.domain.voice_conversation_end import (
    VoiceConversationClassEndedError,
    VoiceConversationKeyInvalidError,
    VoiceConversationModelRemovedError,
)
from src.domain.voice_conversation_usage import TokenPrices, end_reason
from src.domain.voice_conversation_words import VoiceConversationWords
from src.infrastructure.gateways.realtime_proxy import RealtimeUpstreamTarget, UpstreamConnect, connect_upstream
from src.infrastructure.gateways.slot_policy import wait_for_pool_slot
from src.infrastructure.gateways.voice_conversation_relay import CloseClient, VoiceConversationRelay

TRANSCRIPTION_INTENT = "transcription"


class VoiceConversationUseCase:
    def __init__(
        self,
        api: ApiUseCase,
        connect: UpstreamConnect,
        *,
        prices: Mapping[str, TokenPrices] | None = None,
        caption_prices: Mapping[str, float] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._api = api
        self._connect = connect
        self._prices = prices or {}
        self._caption_price = (caption_prices or {}).get(CAPTION_MODEL_ID)
        self._clock = clock
        self._sleep = sleep
        self._running = RunningVoiceConversations()

    def is_asked_for(self, model_id: str, intent: str, auth: AuthContext) -> bool:
        """Whether this address gives a conversation. False: captions, with the rules of captions."""
        captions = intent == TRANSCRIPTION_INTENT
        if model_id == VCR_AUTO_MODEL_ID:
            # Only the address decides. The shelf decides later if the conversation is allowed.
            return not captions
        if model_id in self._api.realtime_shelf_model_ids(auth):
            if captions:
                raise VoiceConversationNoCaptionsError()
            return True
        # On neither shelf: the name decides which feature gives the reason of the refusal.
        return (
            not captions
            and names_a_conversation_model(model_id)
            and model_id not in self._api.realtime_transcription_shelf_model_ids(auth)
        )

    async def run(
        self,
        client_ws: WebSocket,
        model_id: str,
        auth: AuthContext,
        close_client: CloseClient,
        *,
        log_failure: Callable[[Exception], None],
        api_key: str,
        client_ip: str | None = None,
    ) -> None:
        """Hold one conversation until it ends. `close_client` gets the reason, also of a refusal.

        `log_failure` gets it too, one time and without a wait for the program. It does not get a normal end.
        """
        number = self._running.next_number()
        try:
            producing_model, (target, slot) = await self._lease(model_id, auth)
        except Exception as exc:
            log_failure(exc)
            await close_client(exc)
            return
        conversation = RunningVoiceConversation(auth.user_id, number, target, slot)
        self._running.add(conversation)
        record: VoiceConversationRecord | None = None
        failure: Exception | None = None
        relay: VoiceConversationRelay | None = None
        try:
            try:
                upstream = await connect_upstream(target, self._connect)
            except Exception as exc:
                log_failure(exc)
                await close_client(exc)
                return
            record = VoiceConversationRecord(
                self._api.api_key_repo,
                auth,
                producing_model,
                self._prices.get(producing_model),
                self._caption_price,
                clock=self._clock,
                sleep=self._sleep,
            )

            def begun() -> None:
                # OpenAI can accept the connection and refuse then, so the connect alone proves nothing.
                record.begin()
                self._running.begin(conversation)

            words = VoiceConversationWords()
            usage = record.usage
            watch = VoiceConversationWatch(
                answering=lambda: bool(usage.open_responses),
                check=lambda: asyncio.to_thread(self._check_again, api_key, auth, producing_model),
                replaced=conversation.replaced,
                sleep=self._sleep,
            )
            relay = VoiceConversationRelay(
                client_ws,
                upstream,
                target.provider_name,
                close_client,
                {model_id, target.upstream_model, f"{target.provider_name}@{target.upstream_model}"},
                words,
                usage=usage,
                begun=begun,
                usage_changed=record.usage_changed,
                watch=watch,
                sleep=self._sleep,
            )
            try:
                await relay.run()
            finally:
                failure = relay.failure
                # No await here, so a cancelled request cannot cut it off.
                if failure is not None:
                    log_failure(failure)
                if usage.begun:
                    self._api.log_voice_conversation(producing_model, words.turns(), client_ip, auth)
        finally:
            # A cancelled request must still store the end. The slot does not wait for the database.
            with CancelScope(shield=True):
                try:
                    await self._running.end(conversation)
                finally:
                    if record is not None:
                        await record.finish(end_reason(failure))
            # The conversation is over. A slow program can still need some time for the reason.
            if relay is not None:
                await relay.program_told()

    def _check_again(self, api_key: str, auth: AuthContext, model_id: str) -> None:
        """Raise when the running conversation is not allowed any more. It reads the database."""
        _context, refusal = self._api.api_key_repo.verify_api_key_with_reason(api_key, record_use=False)
        if refusal in ("expired", "not_started") and auth.session_id is not None:
            raise VoiceConversationClassEndedError()
        if refusal is not None:
            raise VoiceConversationKeyInvalidError()
        if model_id not in self._api.realtime_shelf_model_ids(auth):
            raise VoiceConversationModelRemovedError()

    async def usage(self, auth: AuthContext | None) -> dict[str, Any]:
        """The cost of the holder's conversations in this Taiwan month, over all sittings and keys."""
        if auth is None or auth.user_id is None:
            raise VoiceConversationUserRequiredError("這把金鑰沒有對應的使用者，所以查不到語音對話的用量")
        now = self._clock()
        cost = await asyncio.to_thread(self._api.api_key_repo.voice_conversation_cost, auth.user_id, *month_range(now))
        return {
            "month": month_name(now),
            # null: nothing but unknown costs. With `has_unknown_cost`, the number leaves out a part.
            "estimated_cost_usd": None if cost.usd is None else round(cost.usd, 6),
            "has_unknown_cost": cost.unknown > 0,
            "has_incomplete_usage": cost.incomplete > 0,
        }

    async def _lease(
        self, model_id: str, auth: AuthContext
    ) -> tuple[str, tuple[RealtimeUpstreamTarget, PoolSlot]]:
        """The Model ID that answers, with one slot of its key pool. A named model takes a slot too."""
        if auth.user_id is None:
            raise VoiceConversationUserRequiredError()
        self._api.assert_realtime_allowed(auth, model_id)
        named = [model_id] if model_id != VCR_AUTO_MODEL_ID else self._api.realtime_shelf_model_ids(auth)
        candidates = [candidate for candidate in named if is_openai_model(candidate)]
        if not candidates:
            raise VoiceConversationNotSupportedError()

        async def lease(candidate: str) -> tuple[RealtimeUpstreamTarget, PoolSlot]:
            wait = wait_for_pool_slot.get()
            if wait and (earlier := self._running.latest_of(auth.user_id)):
                # All slots are taken, and this conversation replaces one that has a slot. It shares that
                # slot, so it does not wait for the end of the old one, and a refusal changes nothing there.
                target = self._api.gateway.conversation_target_with_key_of(earlier.target, candidate)
                if target is not None:
                    return target, earlier.slot.share()
            target, release = await self._api.gateway.lease_realtime(candidate, wait=wait, conversation=True)
            return target, PoolSlot(release)

        hit = await VcrAutoWalk().run(candidates, lease)
        return hit.model_id, hit.value
