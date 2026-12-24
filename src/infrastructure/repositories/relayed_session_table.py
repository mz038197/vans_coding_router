"""What the tables of the sessions whose sound the router relays have in common.

Each session is one row. The row holds nothing that anybody said.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from src.domain.relayed_session_end import REASON_ROUTER_RESTARTED
from src.infrastructure.repositories.router_repository_helpers import dt


class RelayedSessionRow(Protocol):
    @property
    def user_id(self) -> int | None: ...
    @property
    def class_id(self) -> int | None: ...
    @property
    def session_id(self) -> int | None: ...
    @property
    def model(self) -> str: ...
    @property
    def started_at(self) -> datetime: ...
    @property
    def ended_at(self) -> datetime | None: ...
    @property
    def end_reason(self) -> str | None: ...


@dataclass(frozen=True)
class RelayedSessionTable:
    name: str
    # The column with the id that the router gives to a session.
    id_column: str
    usage_columns: tuple[str, ...]
    # Of the Token Usage record, with the tokens as SQL.
    api_endpoint: str
    prompt_tokens: str = "0"
    completion_tokens: str = "0"
    # What else changes, as SQL, in a row that a stopped router left open.
    when_interrupted: str = ""

    @property
    def save_sql(self) -> str:
        columns = (self.id_column, "user_id", "class_id", "session_id", "model", "started_at", *self.usage_columns)
        # A later write changes only the usage: an admin can have taken the person out of the row.
        return (
            f"INSERT INTO {self.name}({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
            f"ON CONFLICT({self.id_column}) DO UPDATE SET "
            f"{', '.join(f'{name} = excluded.{name}' for name in self.usage_columns)} "
            f"WHERE {self.name}.ended_at IS NULL"
        )


class RelayedSessionTableMixin:
    """Writes the rows of a `RelayedSessionTable`."""

    def _save_session_row(
        self, conn: Any, table: RelayedSessionTable, row_id: str, row: RelayedSessionRow, usage: Sequence[Any]
    ) -> None:
        """Store the whole usage up to now. The first write makes the row, and an ended row does not change."""
        conn.execute(
            self._sql(table.save_sql),
            (row_id, row.user_id, row.class_id, row.session_id, row.model, dt(row.started_at), *usage),
        )

    def _end_session_row(
        self,
        conn: Any,
        table: RelayedSessionTable,
        row_id: str,
        at: datetime | None,
        reason: str | None,
        *,
        counts_as_request: bool = True,
        also: str = "",
    ) -> None:
        """End the row, with the one Token Usage record of the session. An ended row does not change."""
        ended = conn.execute(
            self._sql(
                f"UPDATE {table.name} SET ended_at = ?, end_reason = ?{f', {also}' if also else ''} "
                f"WHERE {table.id_column} = ? AND ended_at IS NULL"
            ),
            (dt(at), reason, row_id),
        )
        if not ended.rowcount or not counts_as_request:
            return
        conn.execute(
            self._sql(
                f"{self.TOKEN_USAGE_INSERT} "
                f"SELECT user_id, class_id, session_id, model, ?, {table.prompt_tokens}, {table.completion_tokens}, "
                f"{table.prompt_tokens} + {table.completion_tokens}, ? "
                f"FROM {table.name} WHERE {table.id_column} = ? AND user_id IS NOT NULL"
            ),
            (table.api_endpoint, dt(at), row_id),
        )

    def _end_interrupted_session_rows(self, table: RelayedSessionTable, at: datetime) -> int:
        """End the rows that a stopped router left open. Only for the start of the router."""
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(f"SELECT {table.id_column} FROM {table.name} WHERE ended_at IS NULL ORDER BY id")
            ).fetchall()
            for row in rows:
                self._end_session_row(
                    conn, table, row[table.id_column], at, REASON_ROUTER_RESTARTED, also=table.when_interrupted
                )
            return len(rows)
