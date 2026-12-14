"""Standing (ADR 0113): what a user may do now, worked out again at each use.

A Router Sign-in holds no rights. Each use asks this module:

- **admin** and **teacher**: from the role table, for an active user.
- **student of one Class Session**: from the user's seat in that sitting. The seat's
  Classroom API Key must pass the Key Check rule. The check records no use of the key.

Nothing is cached. The ``student`` row of the role table gives no right.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from src.application.use_cases.key_check_use_case import check_students_classroom_key
from src.domain.ports.router_repository import RouterRepositoryPort


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class StudentStanding:
    """One sitting in which the user is a student now."""

    user_id: int
    class_id: int
    class_session_id: int
    display_name: str
    class_name: str
    session_name: str
    expires_at: str | None


class Standings:
    def __init__(self, repo: RouterRepositoryPort, clock: Callable[[], datetime] = _utc_now):
        self.repo = repo
        self.clock = clock

    def is_admin(self, user_id: int) -> bool:
        return self._active(user_id) and "admin" in self.repo.role_table_roles(user_id)

    def is_teacher(self, user_id: int) -> bool:
        """A teacher Standing, which only the ``teacher`` role row gives."""
        return self._active(user_id) and "teacher" in self.repo.role_table_roles(user_id)

    def is_teacher_or_admin(self, user_id: int) -> bool:
        if not self._active(user_id):
            return False
        roles = self.repo.role_table_roles(user_id)
        return "teacher" in roles or "admin" in roles

    def student_standings(self, user_id: int) -> list[StudentStanding]:
        """Every sitting in which the user's seat passes the Key Check rule now."""
        standings = (self.student_standing(user_id, session_id) for session_id in self.repo.seat_session_ids(user_id))
        return [standing for standing in standings if standing is not None]

    def student_standing(self, user_id: int, class_session_id: int) -> StudentStanding | None:
        context, _failure = check_students_classroom_key(
            self.repo, user_id, class_session_id, now=self.clock(), record_use=False
        )
        if context is None:
            return None
        sitting = self.repo.get_class_session(class_session_id) or {}
        klass = self.repo.get_class(int(context.class_id)) or {}
        return StudentStanding(
            user_id=user_id,
            class_id=int(context.class_id),
            class_session_id=class_session_id,
            display_name=str(context.name or ""),
            class_name=str(klass.get("name") or ""),
            session_name=str(sitting.get("name") or ""),
            expires_at=sitting.get("expires_at"),
        )

    def _active(self, user_id: int) -> bool:
        user = self.repo.get_user(user_id)
        return user is not None and user.get("status") == "active"
