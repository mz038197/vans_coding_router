"""The one 進行中 rule for a Class and its Class Sessions (ADR 0039, 0091, ADR 0101, ADR 0103).

A Class is in progress while its status is not `ended` and its `ends_at`, if it has one,
has not passed: at `ends_at` the Class has ended. The Key Check decides the Class part of
a Classroom API Key with this same rule. A Class Session is in progress
while its Class is in progress and `now` lies in its window: at or after `session_at`,
before `expires_at`. 未開始 (before `session_at`) is not in progress.

Every sitting has a `session_at` (ADR 0091), so a row without one is not in progress.
A time that does not parse fails closed: the sitting is not in progress.

`class_session_status` gives the three-way status Teacher Classes lists (ADR 0104), the
same as the Portal tag (`sessionStatusAt` in portal.html).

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


def _end_has_come(value: Any, now: datetime) -> bool:
    """A missing end never comes. An end that does not parse has come: it fails closed."""
    try:
        end = _instant(value)
    except ValueError:
        return True
    return end is not None and now >= end


def session_start(session: Mapping[str, Any]) -> datetime | None:
    """The sitting's `session_at`, or None when it is missing or does not parse."""
    try:
        return _instant(session.get("session_at"))
    except ValueError:
        return None


def class_in_progress(klass: Mapping[str, Any], now: datetime) -> bool:
    """`klass` carries the Class `status` and `ends_at`."""
    return klass.get("status") != "ended" and not _end_has_come(klass.get("ends_at"), now)


def class_session_in_progress(
    klass: Mapping[str, Any],
    session: Mapping[str, Any],
    now: datetime,
) -> bool:
    if not class_in_progress(klass, now):
        return False
    starts = session_start(session)
    if starts is None or now < starts:
        return False
    return not _end_has_come(session.get("expires_at"), now)


def class_session_status(
    klass: Mapping[str, Any],
    session: Mapping[str, Any],
    now: datetime,
) -> str:
    """`in_progress`, `upcoming` (未開始), or `ended` (ADR 0104).

    The same rule as the Portal tag (`sessionStatusAt` in portal.html): `in_progress` by the
    In Progress rule; else `upcoming` while the Class is in progress and the sitting's
    `session_at` parses and is still ahead; else `ended`.
    """
    if class_session_in_progress(klass, session, now):
        return "in_progress"
    if not class_in_progress(klass, now):
        return "ended"
    starts = session_start(session)
    return "upcoming" if starts is not None and now < starts else "ended"
