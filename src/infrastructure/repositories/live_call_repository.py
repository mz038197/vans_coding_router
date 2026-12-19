from __future__ import annotations

from datetime import datetime
from typing import Any

from src.domain.live_call import LiveCall, LiveSeconds, running_seconds
from src.infrastructure.repositories.router_repository_helpers import dt, parse_dt

_COLUMNS = (
    "call_id, user_id, class_id, session_id, model, upstream_session_id, key_env, video, "
    "started_at, last_heartbeat_at, close_requested_at, ended_at, seconds, reason, estimated"
)


def _live_call(row: Any) -> LiveCall:
    return LiveCall(
        call_id=row["call_id"],
        user_id=row["user_id"],
        class_id=row["class_id"],
        session_id=row["session_id"],
        model=row["model"],
        upstream_session_id=row["upstream_session_id"],
        key_env=row["key_env"],
        video=bool(row["video"]),
        started_at=parse_dt(row["started_at"]),
        last_heartbeat_at=parse_dt(row["last_heartbeat_at"]),
        close_requested_at=parse_dt(row["close_requested_at"]),
        ended_at=parse_dt(row["ended_at"]),
        seconds=row["seconds"],
        reason=row["reason"],
        estimated=bool(row["estimated"]),
    )


class LiveCallRepositoryMixin:
    """The `live_calls` table (ADR 0115). It holds no SDP, audio, video, transcript or instructions."""

    def add_live_call(self, call: LiveCall) -> None:
        with self._connect() as conn:
            conn.execute(
                self._sql(f"INSERT INTO live_calls({_COLUMNS}) VALUES ({', '.join('?' * 15)})"),
                (
                    call.call_id,
                    call.user_id,
                    call.class_id,
                    call.session_id,
                    call.model,
                    call.upstream_session_id,
                    call.key_env,
                    self._bool_storage_value(call.video),
                    dt(call.started_at),
                    dt(call.last_heartbeat_at),
                    dt(call.close_requested_at),
                    dt(call.ended_at),
                    call.seconds,
                    call.reason,
                    self._bool_storage_value(call.estimated),
                ),
            )

    def get_live_call(self, call_id: str) -> LiveCall | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql(f"SELECT {_COLUMNS} FROM live_calls WHERE call_id = ?"), (call_id,)
            ).fetchone()
        return _live_call(row) if row else None

    def list_open_live_calls(self) -> list[LiveCall]:
        """Every call that has not ended, also one that the router is closing."""
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(f"SELECT {_COLUMNS} FROM live_calls WHERE ended_at IS NULL ORDER BY id")
            ).fetchall()
        return [_live_call(row) for row in rows]

    def record_live_heartbeat(self, call_id: str, at: datetime) -> bool:
        """Store one Heartbeat. False when the call is closing or has ended."""
        with self._connect() as conn:
            cur = conn.execute(
                self._sql(
                    "UPDATE live_calls SET last_heartbeat_at = ? "
                    "WHERE call_id = ? AND close_requested_at IS NULL AND ended_at IS NULL"
                ),
                (dt(at), call_id),
            )
            return bool(cur.rowcount)

    def request_live_call_close(self, call_id: str, reason: str, at: datetime) -> None:
        """Mark a call as closing. The first reason stays."""
        with self._connect() as conn:
            conn.execute(
                self._sql(
                    "UPDATE live_calls SET close_requested_at = ?, reason = ? "
                    "WHERE call_id = ? AND close_requested_at IS NULL AND ended_at IS NULL"
                ),
                (dt(at), reason, call_id),
            )

    def finish_live_call(
        self, call_id: str, seconds: int, reason: str | None, *, estimated: bool, at: datetime
    ) -> None:
        """Record the end of a call once. `reason` None keeps the reason of the close request."""
        with self._connect() as conn:
            conn.execute(
                self._sql(
                    "UPDATE live_calls SET ended_at = ?, seconds = ?, reason = COALESCE(?, reason), estimated = ? "
                    "WHERE call_id = ? AND ended_at IS NULL"
                ),
                (dt(at), seconds, reason, self._bool_storage_value(estimated), call_id),
            )

    def live_seconds(self, start: datetime, end: datetime, now: datetime) -> dict[int | None, LiveSeconds]:
        """Seconds of the calls that started in this range, for each user. None holds the deleted users.

        One statement, so a call that ends at this moment counts once, as running or as ended.
        """
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    "SELECT user_id, video, SUM(seconds) AS seconds, "
                    "NULL AS started_at, NULL AS last_heartbeat_at FROM live_calls "
                    "WHERE ended_at IS NOT NULL AND started_at >= ? AND started_at < ? GROUP BY user_id, video "
                    "UNION ALL "
                    "SELECT user_id, video, NULL, started_at, last_heartbeat_at FROM live_calls "
                    "WHERE ended_at IS NULL AND started_at >= ? AND started_at < ?"
                ),
                (dt(start), dt(end), dt(start), dt(end)),
            ).fetchall()
        totals: dict[int | None, LiveSeconds] = {}
        for row in rows:
            if row["started_at"] is None:
                seconds = int(row["seconds"] or 0)
            else:
                seconds = running_seconds(parse_dt(row["started_at"]), parse_dt(row["last_heartbeat_at"]), now)
            so_far = totals.get(row["user_id"], LiveSeconds())
            totals[row["user_id"]] = so_far.plus(seconds, video=bool(row["video"]))
        return totals
