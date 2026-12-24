from __future__ import annotations

from datetime import datetime
from typing import Protocol

from src.domain.voice_conversation_usage import VoiceConversation, VoiceConversationCost


class VoiceConversationRepositoryPort(Protocol):
    def save_voice_conversation(self, conversation: VoiceConversation) -> None:
        ...

    def finish_voice_conversation(self, conversation: VoiceConversation, *, counts_as_request: bool) -> None:
        ...

    def end_interrupted_voice_conversations(self, at: datetime) -> int:
        ...

    def voice_conversation_cost(self, user_id: int, start: datetime, end: datetime) -> VoiceConversationCost:
        ...
