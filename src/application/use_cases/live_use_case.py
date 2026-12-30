"""Live Calls (ADR 0115): start one, hear that it is alive, count its time, and end it.

The audio and video go straight between the caller and OpenAI. This process sees only the
SDP of the start, so the database row of each call is all that the router knows about it.
"""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Awaitable, Callable

from src.application.database_threads import in_database_thread, store_in_database_thread
from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.vcr_auto_walk import VcrAutoWalk
from src.domain.entities.auth import AuthContext
from src.domain.errors import (
    InvalidLiveRequestError,
    LiveCallEndedError,
    LiveCallNotFoundError,
    LiveDisabledError,
    LiveError,
    LiveNotSupportedError,
    LiveRateLimitedError,
    LiveSiteLimitError,
    LiveUnavailableError,
    LiveUserLimitError,
    LiveUserRequiredError,
    UpstreamServiceError,
)
from src.domain.live_call import (
    HEARTBEAT_INTERVAL_SECONDS,
    HEARTBEAT_TIMEOUT_SECONDS,
    LIVE_SESSIONS_PATH,
    MINIMUM_CALL_SECONDS,
    OPENAI_REASON_CLOSE_REQUESTED,
    REASON_CLIENT_CLOSE,
    REASON_NO_ANSWER,
    REASON_NO_HEARTBEAT,
    REASON_NOT_RECORDED,
    REASON_REPLACED,
    REASON_SHELF,
    REASON_SITE_LIMIT,
    REASON_USER_LIMIT,
    LiveCall,
    LiveSeconds,
    answer_accepts_video,
    month_name,
    month_range,
    offer_has,
)
from src.domain.ports.live_call_repository import LiveCallRepositoryPort
from src.domain.ports.live_gateway import (
    LiveCloseFailedError,
    LiveClosing,
    LiveGatewayPort,
    LiveOffer,
    LiveSession,
    LiveSessionGoneError,
)
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID
from src.infrastructure.config import LiveSettings

logger = logging.getLogger(__name__)

LIVE_STARTS_PER_MINUTE = 5
# How long a request waits for OpenAI to confirm an end. The end goes on in the background after that.
CLOSE_WAIT_SECONDS = 5.0
CLOSE_RETRY_MAX_SECONDS = 60.0
CLOSE_ALARM_AFTER = timedelta(minutes=5)
_LIVE_PROVIDER = "openai"


@dataclass(frozen=True)
class _MonthSeconds:
    """The month's actual seconds, ended and running calls together."""

    by_user: dict[int | None, LiveSeconds]

    def of(self, user_id: int | None) -> LiveSeconds:
        return self.by_user.get(user_id, LiveSeconds())

    def converted_site(self, video_rate: float) -> float:
        return sum(seconds.converted(video_rate) for seconds in self.by_user.values())


class LiveUseCase:
    def __init__(
        self,
        api_use_case: ApiUseCase,
        live_repo: LiveCallRepositoryPort,
        settings: LiveSettings,
        gateway: LiveGatewayPort | None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        start_limiter: PerMinuteRateLimiter | None = None,
        close_wait_seconds: float = CLOSE_WAIT_SECONDS,
    ):
        self._api = api_use_case
        self._repo = live_repo
        self._settings = settings
        self._gateway = gateway
        self._clock = clock
        self._sleep = sleep
        self._starts = start_limiter or PerMinuteRateLimiter(LIVE_STARTS_PER_MINUTE)
        self._close_wait_seconds = close_wait_seconds
        # Heartbeats could not arrive while the router was down, so the 45 seconds restart with it.
        self._watching_since = clock()
        # False lets an idle router leave the database asleep. Calls from before a restart may exist.
        self._open_calls_may_exist = True
        self._user_locks: dict[int, asyncio.Lock] = {}
        # Converted seconds that starts in progress will use at least.
        self._starting_seconds = 0.0
        self._ending: dict[str, asyncio.Task[None]] = {}

    async def start(self, auth: AuthContext | None, offer: LiveOffer) -> dict[str, Any]:
        user_id = self._user_id(auth)
        first = await in_database_thread(self._first_model, auth, offer.model)
        gateway = self._ready_gateway()
        # Checked here, so that a refusal does not end the call that the person has now.
        _upstream_model(first)
        if not offer_has(offer.sdp, "audio"):
            raise InvalidLiveRequestError("sdp 必須有聲音", param="sdp")
        if not self._starts.allow(str(user_id)):
            raise LiveRateLimitedError()
        # Shielded: a caller that hangs up here must not leave a session that nobody recorded.
        return await asyncio.shield(asyncio.create_task(self._start(auth, user_id, offer, gateway)))

    def _first_model(self, auth: AuthContext, model_id: str) -> str:
        """Check the model of a start, and give the model that the router tries first."""
        self._api.assert_live_allowed(auth, model_id)
        return self._api.live_shelf_model_ids(auth)[0] if model_id == VCR_AUTO_MODEL_ID else model_id

    async def _start(
        self, auth: AuthContext, user_id: int, offer: LiveOffer, gateway: LiveGatewayPort
    ) -> dict[str, Any]:
        async with self._user_locks.setdefault(user_id, asyncio.Lock()):
            offers_video = offer_has(offer.sdp, "video")
            needed = MINIMUM_CALL_SECONDS * (self._settings.video_minute_rate if offers_video else 1)
            await self._assert_time_left(user_id, needed)
            for call in await in_database_thread(self._repo.list_open_live_calls):
                if call.user_id == user_id:
                    await self._end_and_wait(call, REASON_REPLACED)
            await self._assert_time_left(user_id, needed)
            # Held until the row is there, so that starts at the same moment see each other.
            self._starting_seconds += needed
            try:
                call, session = await self._open_and_record(auth, user_id, offer, gateway)
            finally:
                self._starting_seconds -= needed
            if not session.sdp:
                await self._end_and_wait(call, REASON_NO_ANSWER)
                raise UpstreamServiceError(
                    status_code=502, backend=_LIVE_PROVIDER, body={"error": {"message": "OpenAI 的回應沒有 SDP answer"}}
                )
            return {
                "call_id": call.call_id,
                "model": call.model,
                "sdp": session.sdp,
                "can_send_video": call.video,
                "heartbeat_interval_seconds": HEARTBEAT_INTERVAL_SECONDS,
                "remaining_seconds": self._remaining_seconds(call, await self._month_seconds(call.started_at)),
            }

    async def _open_and_record(
        self, auth: AuthContext, user_id: int, offer: LiveOffer, gateway: LiveGatewayPort
    ) -> tuple[LiveCall, LiveSession]:
        model, session = await self._open(auth, offer, gateway, user_id)
        now = self._clock()
        call = LiveCall(
            call_id=f"call_{secrets.token_urlsafe(18)}",
            user_id=user_id,
            class_id=auth.class_id,
            session_id=auth.session_id,
            model=model,
            upstream_session_id=session.session_id,
            key_env=gateway.key_env,
            # An answer cannot add video that the offer does not have.
            video=offer_has(offer.sdp, "video") and answer_accepts_video(session.sdp),
            started_at=now,
            last_heartbeat_at=now,
        )
        try:
            await store_in_database_thread(self._repo.add_live_call, call)
            # After the row is there: a check before that clears the flag again.
            self._open_calls_may_exist = True
            if session.sdp:
                await store_in_database_thread(self._repo.record_token_usage, auth, model, LIVE_SESSIONS_PATH)
        except Exception:
            await self._end_and_wait(call, REASON_NOT_RECORDED)
            raise
        return call, session

    async def _open(
        self, auth: AuthContext, offer: LiveOffer, gateway: LiveGatewayPort, user_id: int
    ) -> tuple[str, LiveSession]:
        async def open_session(model_id: str) -> LiveSession:
            return await gateway.start(_upstream_model(model_id), offer, user_id)

        if offer.model != VCR_AUTO_MODEL_ID:
            return offer.model, await open_session(offer.model)
        model_ids = await in_database_thread(self._api.live_shelf_model_ids, auth)
        hit = await VcrAutoWalk().run(model_ids, open_session)
        return hit.model_id, hit.value

    async def heartbeat(self, auth: AuthContext | None, call_id: str) -> dict[str, Any]:
        """One Heartbeat. The middleware has checked the key already."""
        call = await self._own_call(auth, call_id)
        if call.session_id != auth.session_id:
            raise LiveCallNotFoundError()
        if call.ended or call.closing:
            raise LiveCallEndedError()
        if call.model not in await in_database_thread(self._api.live_shelf_model_ids, auth):
            await self._end(call, REASON_SHELF)
            raise LiveDisabledError()
        now = self._clock()
        self._open_calls_may_exist = True
        if not await in_database_thread(self._repo.record_live_heartbeat, call_id, now):
            raise LiveCallEndedError()
        call = replace(call, last_heartbeat_at=now)
        month = await self._month_seconds(call.started_at)
        limit = self._limit_reached(call, month)
        if limit is not None:
            reason, refusal = limit
            await self._end(call, reason)
            raise refusal
        return {
            "call_id": call_id,
            "can_send_video": call.video,
            "heartbeat_interval_seconds": HEARTBEAT_INTERVAL_SECONDS,
            "remaining_seconds": self._remaining_seconds(call, month),
        }

    async def close(self, auth: AuthContext | None, call_id: str) -> dict[str, Any]:
        """End a call. A repeated request gets the same reply."""
        call = await self._own_call(auth, call_id)
        if not call.ended:
            await self._end_and_wait(call, REASON_CLIENT_CLOSE)
        return {"call_id": call_id, "status": "closed"}

    async def usage(self, auth: AuthContext | None) -> dict[str, Any]:
        user_id = self._user_id(auth)
        now = self._clock()
        seconds = (await self._month_seconds(now)).of(user_id)
        return {
            "month": month_name(now),
            "actual_seconds": seconds.actual,
            "converted_minutes": round(seconds.converted(self._settings.video_minute_rate) / 60, 2),
            "monthly_limit_minutes": self._settings.monthly_minutes_per_user,
        }

    async def sweep(self) -> None:
        """One round of the 5-second check: end calls with no Heartbeat, and calls with no minutes left."""
        if not self._open_calls_may_exist:
            return
        # Cleared before the query, so a call that starts during the query sets it again.
        self._open_calls_may_exist = False
        try:
            calls = await in_database_thread(self._repo.list_open_live_calls)
        except Exception:
            self._open_calls_may_exist = True
            raise
        if not calls:
            return
        self._open_calls_may_exist = True
        now = self._clock()
        months: dict[datetime, _MonthSeconds] = {}
        for call in calls:
            if call.closing:
                self._keep_ending(call)
                continue
            last_sign = max(call.last_heartbeat_at, self._watching_since)
            if now - last_sign >= timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS):
                await self._end(call, REASON_NO_HEARTBEAT)
                continue
            month_start = month_range(call.started_at)[0]
            if month_start not in months:
                months[month_start] = await self._month_seconds(call.started_at)
            limit = self._limit_reached(call, months[month_start])
            if limit is not None:
                await self._end(call, limit[0])

    async def shutdown(self) -> None:
        """Stop the attempts in this process. The rows keep them for the next start."""
        tasks = list(self._ending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _user_id(self, auth: AuthContext | None) -> int:
        if auth is None or auth.user_id is None:
            raise LiveUserRequiredError()
        return auth.user_id

    def _ready_gateway(self) -> LiveGatewayPort:
        if (
            self._gateway is None
            or self._settings.monthly_minutes_per_user is None
            or self._settings.monthly_minutes_site is None
            or not self._gateway.is_configured()
        ):
            raise LiveUnavailableError()
        return self._gateway

    async def _own_call(self, auth: AuthContext | None, call_id: str) -> LiveCall:
        user_id = self._user_id(auth)
        call = await in_database_thread(self._repo.get_live_call, call_id)
        if call is None or call.user_id != user_id:
            raise LiveCallNotFoundError()
        return call

    async def _month_seconds(self, moment: datetime) -> _MonthSeconds:
        start, end = month_range(moment)
        return _MonthSeconds(await in_database_thread(self._repo.live_seconds, start, end, self._clock()))

    def _left(self, user_id: int | None, month: _MonthSeconds) -> tuple[float, float]:
        """Converted seconds left this month: for this user, and for the whole site."""
        rate = self._settings.video_minute_rate
        per_user = self._settings.monthly_minutes_per_user or 0
        site = self._settings.monthly_minutes_site or 0
        site_left = site * 60 - month.converted_site(rate)
        # A call whose user was deleted has no personal limit.
        user_left = site_left if user_id is None else per_user * 60 - month.of(user_id).converted(rate)
        return user_left, site_left

    def _left_for(self, call: LiveCall, month: _MonthSeconds) -> tuple[float, float]:
        """What is left for a running call. The month counts its first 15 seconds at once, but it can still use them."""
        elapsed = (self._clock() - call.started_at).total_seconds()
        unused = max(0.0, MINIMUM_CALL_SECONDS - elapsed) * (self._settings.video_minute_rate if call.video else 1)
        user_left, site_left = self._left(call.user_id, month)
        return user_left + unused, site_left + unused

    def _remaining_seconds(self, call: LiveCall, month: _MonthSeconds) -> int:
        rate = self._settings.video_minute_rate if call.video else 1
        # Rounded first: 420 / 1.4 must give 300, not 299.
        return max(0, math.floor(round(min(self._left_for(call, month)) / rate, 6)))

    def _limit_reached(self, call: LiveCall, month: _MonthSeconds) -> tuple[str, LiveError] | None:
        user_left, site_left = self._left_for(call, month)
        if call.user_id is not None and user_left <= 0:
            return REASON_USER_LIMIT, LiveUserLimitError()
        if site_left <= 0:
            return REASON_SITE_LIMIT, LiveSiteLimitError()
        return None

    async def _assert_time_left(self, user_id: int, needed: float) -> None:
        user_left, site_left = self._left(user_id, await self._month_seconds(self._clock()))
        if user_left < needed:
            raise LiveUserLimitError()
        if site_left - self._starting_seconds < needed:
            raise LiveSiteLimitError()

    async def _end(self, call: LiveCall, reason: str) -> asyncio.Task[None]:
        """The one way that the router ends a call: mark the row, then tell OpenAI until it confirms."""
        self._open_calls_may_exist = True
        try:
            await store_in_database_thread(self._repo.request_live_call_close, call.call_id, reason, self._clock())
        finally:
            # Without the mark, the running session still has to end.
            task = self._keep_ending(call)
        return task

    async def _end_and_wait(self, call: LiveCall, reason: str) -> None:
        try:
            task = await self._end(call, reason)
        except Exception as exc:
            if reason != REASON_NOT_RECORDED:
                raise
            logger.error("Live call %s could not be recorded: %s", call.call_id, type(exc).__name__)
            return
        await asyncio.wait({task}, timeout=self._close_wait_seconds)

    def _keep_ending(self, call: LiveCall) -> asyncio.Task[None]:
        task = self._ending.get(call.call_id)
        if task is None:
            task = asyncio.create_task(self._end_until_confirmed(call))
            self._ending[call.call_id] = task
            task.add_done_callback(lambda _: self._ending.pop(call.call_id, None))
        return task

    async def _end_until_confirmed(self, call: LiveCall) -> None:
        # From the row when it has one, so that a restart does not start the 5 minutes again.
        failing_since = call.close_requested_at or self._clock()
        alarmed = False
        delay = 1.0
        closing: LiveClosing | None = None
        while True:
            try:
                if closing is None:
                    closing = await self._close_upstream(call)
                await self._record_end(call, closing)
                return
            except Exception as exc:
                # LiveCloseFailedError says why in safe words; for anything else, only the type.
                why = str(exc) if isinstance(exc, LiveCloseFailedError) else type(exc).__name__
                logger.warning("Live call %s did not end yet: %s", call.call_id, why)
                if not alarmed and self._clock() - failing_since >= CLOSE_ALARM_AFTER:
                    alarmed = True
                    logger.error(
                        "Live call %s could not be ended for 5 minutes and may still cost money: %s",
                        call.call_id,
                        why,
                    )
            await self._sleep(delay)
            delay = min(delay * 2, CLOSE_RETRY_MAX_SECONDS)

    async def _close_upstream(self, call: LiveCall) -> LiveClosing:
        if self._gateway is None:
            raise LiveCloseFailedError("the openai provider is not configured")
        try:
            return await self._gateway.close(call.upstream_session_id, call.key_env, call.user_id)
        except LiveSessionGoneError:
            return LiveClosing(seconds=None, reason=None)

    async def _record_end(self, call: LiveCall, closing: LiveClosing) -> None:
        # Read again: the last Heartbeat can be newer than the row that started this end.
        latest = await in_database_thread(self._repo.get_live_call, call.call_id) or call
        estimated = closing.seconds is None
        await store_in_database_thread(
            self._repo.finish_live_call,
            call.call_id,
            latest.estimated_seconds() if estimated else closing.seconds,
            None if closing.reason == OPENAI_REASON_CLOSE_REQUESTED else closing.reason,
            estimated=estimated,
            at=self._clock(),
        )


def _upstream_model(model_id: str) -> str:
    provider, _, upstream = model_id.partition("@")
    if provider != _LIVE_PROVIDER or not upstream:
        raise LiveNotSupportedError()
    return upstream
