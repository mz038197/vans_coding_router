from __future__ import annotations

from datetime import datetime
from typing import Any

from src.domain.voice_conversation_usage import VoiceConversation, VoiceConversationCost
from src.infrastructure.logging.message_preview import VOICE_CONVERSATION_PATH
from src.infrastructure.repositories.relayed_session_table import RelayedSessionTable, RelayedSessionTableMixin
from src.infrastructure.repositories.router_repository_helpers import dt

_TABLE = RelayedSessionTable(
    name="voice_conversations",
    id_column="conversation_id",
    usage_columns=(
        "input_audio_tokens",
        "input_text_tokens",
        "cached_audio_tokens",
        "cached_text_tokens",
        "output_audio_tokens",
        "output_text_tokens",
        "caption_seconds",
        "conversation_cost_usd",
        "caption_cost_usd",
        "incomplete",
    ),
    api_endpoint=VOICE_CONVERSATION_PATH,
    prompt_tokens="input_audio_tokens + input_text_tokens",
    completion_tokens="output_audio_tokens + output_text_tokens",
    when_interrupted="incomplete = TRUE",
)

# The amount of a conversation is its two costs together. When one of them is unknown, the other one still counts.
_COST_SUMS = (
    "COUNT(*) AS conversations, "
    "SUM(COALESCE(conversation_cost_usd, 0) + COALESCE(caption_cost_usd, 0)) AS known_usd, "
    "SUM(CASE WHEN conversation_cost_usd IS NULL OR caption_cost_usd IS NULL THEN 1 ELSE 0 END) AS unknown_count, "
    "SUM(CASE WHEN incomplete THEN 1 ELSE 0 END) AS incomplete_count"
)


class VoiceConversationRepositoryMixin(RelayedSessionTableMixin):
    """The `voice_conversations` table (ADR 0118). It holds nothing that anybody said.

    A cost of NULL is unknown. The cached tokens are a part of the input tokens.
    """

    def save_voice_conversation(self, conversation: VoiceConversation) -> None:
        """Store the whole usage up to now. The first write makes the row, and an ended row does not change."""
        with self._connect() as conn:
            self._save_voice_conversation(conn, conversation)

    def finish_voice_conversation(self, conversation: VoiceConversation, *, counts_as_request: bool) -> None:
        """Store the last usage and the end, with the one Token Usage record of the conversation.

        A second call changes nothing, so a caller can repeat a write that failed.
        """
        with self._connect() as conn:
            self._save_voice_conversation(conn, conversation)
            self._end_session_row(
                conn,
                _TABLE,
                conversation.conversation_id,
                conversation.ended_at,
                conversation.end_reason,
                counts_as_request=counts_as_request,
            )

    def end_interrupted_voice_conversations(self, at: datetime) -> int:
        """End the rows that a stopped router left open. Only for the start of the router."""
        return self._end_interrupted_session_rows(_TABLE, at)

    def voice_conversation_cost(self, user_id: int, start: datetime, end: datetime) -> VoiceConversationCost:
        """The cost of the person's conversations that started in this range."""
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    f"SELECT {_COST_SUMS} FROM voice_conversations WHERE user_id = ? AND started_at >= ? AND started_at < ?"
                ),
                (user_id, dt(start), dt(end)),
            ).fetchone()
        return VoiceConversationCost(
            conversations=int(row["conversations"]),
            known_usd=float(row["known_usd"] or 0),
            unknown=int(row["unknown_count"] or 0),
            incomplete=int(row["incomplete_count"] or 0),
        )

    def _class_voice_conversations(self, conn: Any, class_id: int) -> dict[int, dict[int | None, dict[str, Any]]]:
        """The cost of each person of a Class in each sitting: {user_id: {session_id: cost}}.

        A row that lost its person belongs to no student, so it is not here.
        """
        rows = conn.execute(
            self._sql(
                f"SELECT user_id, session_id, {_COST_SUMS}, "
                "SUM(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END) AS running_count "
                "FROM voice_conversations WHERE class_id = ? AND user_id IS NOT NULL GROUP BY user_id, session_id"
            ),
            (class_id,),
        ).fetchall()
        costs: dict[int, dict[int | None, dict[str, Any]]] = {}
        for row in rows:
            costs.setdefault(row["user_id"], {})[row["session_id"]] = {
                "conversations": int(row["conversations"]),
                "known_usd": float(row["known_usd"]),
                "unknown": int(row["unknown_count"]),
                "incomplete": int(row["incomplete_count"]),
                "running": int(row["running_count"]),
            }
        return costs

    def _save_voice_conversation(self, conn: Any, conversation: VoiceConversation) -> None:
        tokens = conversation.tokens
        self._save_session_row(
            conn,
            _TABLE,
            conversation.conversation_id,
            conversation,
            (
                tokens.input_audio,
                tokens.input_text,
                tokens.cached_audio,
                tokens.cached_text,
                tokens.output_audio,
                tokens.output_text,
                conversation.caption_seconds,
                conversation.conversation_cost_usd,
                conversation.caption_cost_usd,
                self._bool_storage_value(conversation.incomplete),
            ),
        )
