from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class LiveOffer:
    """What a caller sends to start a Live Call. The router forwards it and never stores it."""

    model: str
    # repr=False: these must not reach a log line.
    sdp: str = field(repr=False)
    instructions: str | None = field(default=None, repr=False)
    voice: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list, repr=False)


@dataclass(frozen=True)
class LiveSession:
    session_id: str
    sdp: str = field(repr=False)


@dataclass(frozen=True)
class LiveClosing:
    """OpenAI's own final word on a session. `seconds` is None when it did not say."""

    seconds: int | None
    reason: str | None


class LiveSessionGoneError(Exception):
    """OpenAI no longer has the session, so it has ended and its seconds cannot be read."""


class LiveCloseFailedError(Exception):
    """The session may still run. The message holds no key, no audio and no conversation."""


class LiveGatewayPort(Protocol):
    key_env: str

    def is_configured(self) -> bool:
        ...

    async def start(self, upstream_model: str, offer: LiveOffer, user_id: int) -> LiveSession:
        ...

    async def close(self, session_id: str, key_env: str, user_id: int | None) -> LiveClosing:
        """Raises LiveSessionGoneError or LiveCloseFailedError."""
        ...
