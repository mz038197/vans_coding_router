"""The one 進行中 rule for a Class and its Class Sessions (ADR 0039, 0091, ADR 0101).

A Class is in progress while its status is not `ended`. A Class Session is in progress
while its Class is in progress and `now` lies in its window: at or after `session_at`,
before `expires_at`. 未開始 (before `session_at`) is not in progress.

Every sitting has a `session_at` (ADR 0091), so a row without one is not in progress.
A time that does not parse fails closed: the sitting is not in progress.

The Portal's 進行中 tag (`sessionInProgressAt` in portal.html) answers the same way;
tests/fixtures/class_session_in_progress_cases.json holds the cases both must agree on.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any


def _instant(value: Any) -> datetime | None:
    """None when the value is missing. Raises ValueError when it does not parse."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def class_in_progress(class_status: str | None) -> bool:
    return class_status != "ended"


def class_session_in_progress(
    class_status: str | None,
    session: Mapping[str, Any],
    now: datetime,
) -> bool:
    if not class_in_progress(class_status):
        return False
    try:
        starts = _instant(session.get("session_at"))
        ends = _instant(session.get("expires_at"))
    except ValueError:
        return False
    if starts is None or now < starts:
        return False
    if ends is not None and now >= ends:
        return False
    return True
