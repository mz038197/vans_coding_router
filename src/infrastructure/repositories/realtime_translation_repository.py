from __future__ import annotations

from datetime import datetime
from typing import Any

from src.domain.realtime_translation_usage import RealtimeTranslation
from src.infrastructure.logging.message_preview import REALTIME_TRANSLATION_PATH
from src.infrastructure.repositories.relayed_session_table import RelayedSessionTable, RelayedSessionTableMixin

# OpenAI reports no tokens, so the Token Usage record has none.
_TABLE = RelayedSessionTable(
    name="realtime_translations",
    id_column="translation_id",
    usage_columns=("sound_seconds", "cost_usd"),
    api_endpoint=REALTIME_TRANSLATION_PATH,
)


class RealtimeTranslationRepositoryMixin(RelayedSessionTableMixin):
    """The `realtime_translations` table (ADR 0120). It holds nothing that anybody said.

    A cost of NULL is unknown.
    """

    def save_realtime_translation(self, translation: RealtimeTranslation) -> None:
        """Store the whole usage up to now. The first write makes the row, and an ended row does not change."""
        with self._connect() as conn:
            self._save_realtime_translation(conn, translation)

    def finish_realtime_translation(self, translation: RealtimeTranslation) -> None:
        """Store the last usage and the end, with the one Token Usage record of the translation.

        A second call changes nothing, so a caller can repeat a write that failed.
        """
        with self._connect() as conn:
            self._save_realtime_translation(conn, translation)
            self._end_session_row(
                conn, _TABLE, translation.translation_id, translation.ended_at, translation.end_reason
            )

    def end_interrupted_realtime_translations(self, at: datetime) -> int:
        """End the rows that a stopped router left open. Only for the start of the router."""
        return self._end_interrupted_session_rows(_TABLE, at)

    def _class_realtime_translations(self, conn: Any, class_id: int) -> dict[int, dict[int | None, dict[str, Any]]]:
        """The usage of each person of a Class in each sitting: {user_id: {session_id: usage}}."""
        return self._class_session_usage(
            conn,
            _TABLE,
            class_id,
            "COUNT(*) AS translations, "
            "SUM(sound_seconds) AS sound_seconds, "
            "SUM(COALESCE(cost_usd, 0)) AS known_usd, "
            "SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS unknown_count",
            lambda row: {
                "translations": int(row["translations"]),
                "sound_seconds": float(row["sound_seconds"]),
                "known_usd": float(row["known_usd"]),
                "unknown": int(row["unknown_count"]),
            },
        )

    def _save_realtime_translation(self, conn: Any, translation: RealtimeTranslation) -> None:
        self._save_session_row(
            conn, _TABLE, translation.translation_id, translation, (translation.sound_seconds, translation.cost_usd)
        )
