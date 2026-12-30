"""Realtime Translations (ADR 0120): who gets one at /v1/realtime/translations, and with which model."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket

from src.application.database_threads import in_database_thread, store_in_database_thread
from src.application.realtime_translation_record import RealtimeTranslationRecord
from src.application.relayed_session_lease import lease_openai_model
from src.application.relayed_session_watch import watch_running_session
from src.application.running_relayed_sessions import (
    ConnectedSession,
    Lease,
    RunningRelayedSession,
    RunningRelayedSessions,
)
from src.application.use_cases.api_use_case import ApiUseCase
from src.domain.entities.auth import AuthContext
from src.domain.errors import RealtimeTranslationNotSupportedError, RealtimeTranslationUserRequiredError
from src.domain.realtime_translation import ORIGINAL_WORDS_MODEL_ID
from src.domain.realtime_translation_end import END_REASONS
from src.domain.realtime_translation_usage import TranslationPrices
from src.domain.realtime_translation_words import RealtimeTranslationWords
from src.domain.relayed_session_end import end_reason
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID
from src.infrastructure.gateways.realtime_proxy import (
    UpstreamConnect,
    UpstreamRealtimeSocket,
    http_base_to_translation_ws_url,
)
from src.infrastructure.gateways.realtime_translation_events import RealtimeTranslationEvents
from src.infrastructure.gateways.relayed_session import CloseClient, RelayedSession
from src.infrastructure.logging.message_preview import REALTIME_TRANSLATION_PATH


class RealtimeTranslationUseCase:
    def __init__(
        self,
        api: ApiUseCase,
        connect: UpstreamConnect,
        *,
        prices: Mapping[str, float] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._api = api
        self._connect = connect
        # US dollars for one minute of sound, by Model ID. The original words have a model of their own.
        self._prices = prices or {}
        self._clock = clock
        self._sleep = sleep
        self._running = RunningRelayedSessions()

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
        """Hold one translation until it ends. `close_client` gets the reason, also of a refusal.

        `log_failure` gets it too, one time and without a wait for the program. It does not get a normal end.
        """

        def connected(running: RunningRelayedSession, upstream: UpstreamRealtimeSocket) -> ConnectedSession:
            producing_model = running.lease.model_id
            record = RealtimeTranslationRecord(
                self._api.api_key_repo,
                auth,
                producing_model,
                TranslationPrices(
                    translation=self._prices.get(producing_model),
                    original_words=self._prices.get(ORIGINAL_WORDS_MODEL_ID),
                ),
                clock=self._clock,
                sleep=self._sleep,
            )
            words = RealtimeTranslationWords()
            watch = watch_running_session(
                "Realtime Translation",
                END_REASONS,
                running,
                self._api.api_key_repo,
                api_key,
                auth,
                self._api.realtime_translation_shelf_model_ids,
                sleep=self._sleep,
            )

            def begun() -> None:
                # OpenAI can accept the connection and refuse then, so the connect alone proves nothing.
                record.begin()
                self._running.begin(running)

            def ended(_failure: Exception | None) -> Awaitable[None] | None:
                if not words.begun:
                    return None
                return store_in_database_thread(
                    self._api.log_relayed_session, REALTIME_TRANSLATION_PATH, producing_model, words.messages(), client_ip, auth
                )

            relay = RelayedSession(
                client_ws,
                upstream,
                running.lease.target.provider_name,
                close_client,
                RealtimeTranslationEvents(
                    words,
                    begun=begun,
                    sound_bytes=lambda: record.sound_bytes,
                    sound_sent=record.sound_sent,
                    active=watch.active,
                ),
                watch=watch,
                sleep=self._sleep,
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

    async def _lease(self, model_id: str, auth: AuthContext) -> Lease:
        if auth.user_id is None:
            raise RealtimeTranslationUserRequiredError()
        model_ids = await in_database_thread(self._allowed_model_ids, auth, model_id)
        return await lease_openai_model(
            self._running,
            self._api.gateway,
            auth.user_id,
            model_ids,
            upstream_url=http_base_to_translation_ws_url,
            not_supported=RealtimeTranslationNotSupportedError,
        )

    def _allowed_model_ids(self, auth: AuthContext, model_id: str) -> list[str]:
        """Check the model, and give the models that can answer, in walk order."""
        self._api.assert_realtime_translation_allowed(auth, model_id)
        return [model_id] if model_id != VCR_AUTO_MODEL_ID else self._api.realtime_translation_shelf_model_ids(auth)
