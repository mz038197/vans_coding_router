from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from src.application.database_threads import in_database_thread
from src.domain.ports.realtime_translation_repository import RealtimeTranslationRepositoryPort
from src.domain.ports.voice_conversation_repository import VoiceConversationRepositoryPort

logger = logging.getLogger(__name__)


class RelayedSessionRepositoryPort(VoiceConversationRepositoryPort, RealtimeTranslationRepositoryPort, Protocol):
    pass


async def end_interrupted_sessions(repo: RelayedSessionRepositoryPort) -> None:
    """End the rows that the last run of the router left open. Run it before the router takes a request."""
    await _end("Voice Conversations", lambda at: repo.end_interrupted_voice_conversations(at))
    await _end("Realtime Translations", lambda at: repo.end_interrupted_realtime_translations(at))


async def _end(name: str, end_interrupted: Callable[[datetime], int]) -> None:
    try:
        await in_database_thread(end_interrupted, datetime.now(UTC))
    except Exception:
        # The router starts without it. The next start finds the same rows.
        logger.exception("The interrupted %s were not ended", name)
