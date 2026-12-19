"""The rules of a Live Call (ADR 0115): what its SDP says, what it costs, and when its month is."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

# The api_endpoint of the Token Usage record that each started call adds. A Live Call has no
# Prompt Log, because the router does not see the conversation.
LIVE_SESSIONS_PATH = "/v1/live/sessions"

HEARTBEAT_INTERVAL_SECONDS = 15
HEARTBEAT_TIMEOUT_SECONDS = 45
# OpenAI bills this much when it creates a WebRTC session, and counts it in the call's duration.
MINIMUM_CALL_SECONDS = 15

# Taiwan has no daylight saving time, so a fixed offset needs no time zone database.
_TAIWAN = timezone(timedelta(hours=8))

# Why the router ended a call. OpenAI's own reasons (`expired`, `connection_lost`, ...) are stored as they come.
REASON_CLIENT_CLOSE = "client_close"
REASON_REPLACED = "replaced_by_new_call"
REASON_NO_HEARTBEAT = "heartbeat_timeout"
REASON_SHELF = "model_unchecked"
REASON_USER_LIMIT = "user_monthly_limit"
REASON_SITE_LIMIT = "site_monthly_limit"
REASON_NO_ANSWER = "no_sdp_answer"
REASON_NOT_RECORDED = "not_recorded"
OPENAI_REASON_CLOSE_REQUESTED = "close_requested"


def estimated_seconds(started_at: datetime, last_heartbeat_at: datetime) -> int:
    """The seconds to record when OpenAI's own number cannot be read: to the last Heartbeat plus 45."""
    until = last_heartbeat_at + timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS)
    return max(MINIMUM_CALL_SECONDS, math.ceil((until - started_at).total_seconds()))


def running_seconds(started_at: datetime, last_heartbeat_at: datetime, now: datetime) -> int:
    """What a call that has not ended counts for now."""
    running = math.ceil((now - started_at).total_seconds())
    return max(MINIMUM_CALL_SECONDS, min(running, estimated_seconds(started_at, last_heartbeat_at)))


@dataclass(frozen=True)
class LiveCall:
    call_id: str
    user_id: int | None
    class_id: int | None
    session_id: int | None
    model: str
    upstream_session_id: str
    key_env: str
    video: bool
    started_at: datetime
    last_heartbeat_at: datetime
    close_requested_at: datetime | None = None
    ended_at: datetime | None = None
    seconds: int | None = None
    reason: str | None = None
    estimated: bool = False

    @property
    def ended(self) -> bool:
        return self.ended_at is not None

    @property
    def closing(self) -> bool:
        return self.close_requested_at is not None and self.ended_at is None

    def estimated_seconds(self) -> int:
        return estimated_seconds(self.started_at, self.last_heartbeat_at)


@dataclass(frozen=True)
class LiveSeconds:
    """Actual seconds of calls, kept apart because video counts for more."""

    audio: int = 0
    video: int = 0

    def plus(self, seconds: int, *, video: bool) -> LiveSeconds:
        if video:
            return LiveSeconds(self.audio, self.video + seconds)
        return LiveSeconds(self.audio + seconds, self.video)

    @property
    def actual(self) -> int:
        return self.audio + self.video

    def converted(self, video_rate: float) -> float:
        return self.audio + self.video * video_rate


def month_range(moment: datetime) -> tuple[datetime, datetime]:
    """The Taiwan calendar month that holds this moment, as UTC start and end (end excluded)."""
    local = moment.astimezone(_TAIWAN)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start.astimezone(UTC), end.astimezone(UTC)


def month_name(moment: datetime) -> str:
    return moment.astimezone(_TAIWAN).strftime("%Y-%m")


@dataclass(frozen=True)
class _MediaSection:
    kind: str
    refused: bool
    direction: str


def _media_sections(sdp: str) -> list[_MediaSection]:
    sections: list[_MediaSection] = []
    session_direction = "sendrecv"
    kind, port, direction, bundle_only = "", "", "", False

    def finish() -> None:
        if kind:
            # A bundle-only section has port 0 but is not refused (RFC 9143).
            refused = port.split("/")[0] == "0" and not bundle_only
            sections.append(_MediaSection(kind, refused, direction or session_direction))

    for line in sdp.splitlines():
        line = line.strip()
        if line.startswith("m="):
            finish()
            parts = line[2:].split()
            kind = parts[0].lower() if parts else "unknown"
            port = parts[1] if len(parts) > 1 else ""
            direction, bundle_only = "", False
        elif line in ("a=sendrecv", "a=sendonly", "a=recvonly", "a=inactive"):
            if kind:
                direction = line[2:]
            else:
                session_direction = line[2:]
        elif line == "a=bundle-only":
            bundle_only = True
    finish()
    return sections


def offer_has(sdp: str, kind: str) -> bool:
    """Whether the caller's SDP offer has a usable section of this kind (`audio` or `video`)."""
    return any(section.kind == kind and not section.refused for section in _media_sections(sdp))


def answer_accepts_video(sdp: str) -> bool:
    """Whether OpenAI's SDP answer lets the caller send video. An answer that cannot be read counts as yes."""
    sections = _media_sections(sdp)
    if not any(section.kind == "audio" for section in sections):
        return True
    return any(
        section.kind == "video" and not section.refused and section.direction in ("sendrecv", "recvonly")
        for section in sections
    )
