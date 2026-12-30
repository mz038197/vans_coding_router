"""Voice Conversations (ADR 0118): who gets one at /v1/realtime, with which model, and its key pool slot."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

from fastapi import WebSocket

from src.application.database_threads import in_database_thread, store_in_database_thread
from src.application.relayed_session_lease import lease_openai_model
from src.application.relayed_session_watch import watch_running_session
from src.application.running_relayed_sessions import (
    ConnectedSession,
    Lease,
    RunningRelayedSession,
    RunningRelayedSessions,
)
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.voice_conversation_record import VoiceConversationRecord
from src.domain.entities.auth import AuthContext
from src.domain.errors import (
    VoiceConversationNoCaptionsError,
    VoiceConversationNotSupportedError,
    VoiceConversationUserRequiredError,
)
from src.domain.live_call import month_name, month_range
from src.domain.relayed_session_end import end_reason
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID
from src.domain.voice_conversation import CAPTION_MODEL_ID
from src.domain.voice_conversation_end import END_REASONS
from src.domain.voice_conversation_usage import TokenPrices
from src.domain.voice_conversation_words import VoiceConversationWords
from src.infrastructure.gateways.realtime_proxy import (
    UpstreamConnect,
    UpstreamRealtimeSocket,
    http_base_to_conversation_ws_url,
)
from src.infrastructure.gateways.relayed_session import CloseClient, RelayedSession
from src.infrastructure.gateways.voice_conversation_events import VoiceConversationEvents
from src.infrastructure.logging.message_preview import VOICE_CONVERSATION_PATH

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
        self._running = RunningRelayedSessions()

    def is_asked_for(self, model_id: str, intent: str, auth: AuthContext) -> bool:
        """Whether this address gives a conversation. False: captions, with the rules of captions.

        Only the address decides (ADR 0119). The shelf of that feature decides later if it is allowed.
        A named model that is only for conversations gets a reason of its own.
        """
        if intent != TRANSCRIPTION_INTENT:
            return True
        if (
            model_id != VCR_AUTO_MODEL_ID
            and model_id in self._api.realtime_shelf_model_ids(auth)
            and model_id not in self._api.realtime_transcription_shelf_model_ids(auth)
        ):
            raise VoiceConversationNoCaptionsError(self._api.classroom_model_choice(auth))
        return False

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

        def connected(running: RunningRelayedSession, upstream: UpstreamRealtimeSocket) -> ConnectedSession:
            producing_model, target = running.lease.model_id, running.lease.target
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
                self._running.begin(running)

            def ended(_failure: Exception | None) -> Awaitable[None] | None:
                if not usage.begun:
                    return None
                return store_in_database_thread(
                    self._api.log_relayed_session, VOICE_CONVERSATION_PATH, producing_model, words.turns(), client_ip, auth
                )

            words = VoiceConversationWords()
            usage = record.usage
            watch = watch_running_session(
                "Voice Conversation",
                END_REASONS,
                running,
                self._api.api_key_repo,
                api_key,
                auth,
                self._api.realtime_shelf_model_ids,
                sleep=self._sleep,
                # The end of an answer is an activity too, so the 3 minutes start there.
                busy=lambda: bool(usage.open_responses),
            )
            events = VoiceConversationEvents(
                {model_id, target.upstream_model, f"{target.provider_name}@{target.upstream_model}"},
                words,
                usage=usage,
                begun=begun,
                usage_changed=record.usage_changed,
                active=watch.active,
            )
            relay = RelayedSession(
                client_ws, upstream, target.provider_name, close_client, events, watch=watch, sleep=self._sleep
            )
            return ConnectedSession(relay, ended, lambda failure: record.finish(end_reason(failure)))

        await self._running.run(
            auth.user_id,
            lease=lambda: self._lease(model_id, auth),
            connect=self._connect,
            connected=connected,
            close_client=close_client,
            log_failure=log_failure,
        )

    async def usage(self, auth: AuthContext | None) -> dict[str, Any]:
        """The cost of the holder's conversations in this Taiwan month, over all sittings and keys."""
        if auth is None or auth.user_id is None:
            raise VoiceConversationUserRequiredError("這把金鑰沒有對應的使用者，所以查不到語音對話的用量")
        now = self._clock()
        cost = await in_database_thread(
            self._api.api_key_repo.voice_conversation_cost, auth.user_id, *month_range(now)
        )
        return {
            "month": month_name(now),
            # null: nothing but unknown costs. With `has_unknown_cost`, the number leaves out a part.
            "estimated_cost_usd": None if cost.usd is None else round(cost.usd, 6),
            "has_unknown_cost": cost.unknown > 0,
            "has_incomplete_usage": cost.incomplete > 0,
        }

    async def _lease(self, model_id: str, auth: AuthContext) -> Lease:
        if auth.user_id is None:
            raise VoiceConversationUserRequiredError()
        model_ids = await in_database_thread(self._allowed_model_ids, auth, model_id)
        return await lease_openai_model(
            self._running,
            self._api.gateway,
            auth.user_id,
            model_ids,
            upstream_url=http_base_to_conversation_ws_url,
            not_supported=VoiceConversationNotSupportedError,
        )

    def _allowed_model_ids(self, auth: AuthContext, model_id: str) -> list[str]:
        """Check the model, and give the models that can answer, in walk order."""
        self._api.assert_realtime_allowed(auth, model_id)
        return [model_id] if model_id != VCR_AUTO_MODEL_ID else self._api.realtime_shelf_model_ids(auth)
