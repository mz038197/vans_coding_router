from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from src.domain.ports.voice_conversation_repository import VoiceConversationRepositoryPort

logger = logging.getLogger(__name__)


async def end_interrupted_voice_conversations(repo: VoiceConversationRepositoryPort) -> None:
    """End the rows that the last run of the router left open. Run it before the router takes a request."""
    try:
        await asyncio.to_thread(repo.end_interrupted_voice_conversations, datetime.now(UTC))
    except Exception:
        # The router starts without it. The next start finds the same rows.
        logger.exception("The interrupted Voice Conversations were not ended")
