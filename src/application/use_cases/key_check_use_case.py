"""Key Check: a Partner Service's question about one key (ADR 0077, 0082, 0083, 0095).

The answer reuses the same key verification `/v1/*` uses, so a key gets the same
verdict on the router and on every Partner Service.

Teacher Classes (ADR 0094) is the same Partner Service's question about one user id:
which Classes that user may manage, answered as the Personal API Key answer names them.

The Student Check and Teacher Classes also take `sid`, the id of the Router Sign-in that
made the ID token (ADR 0114). When that Router Sign-in has ended, or belongs to another
user, the answer is the refusal `signed_out`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from src.application.key_check_timing import current_key_check
from src.domain.class_session_in_progress import (
    class_in_progress,
    class_session_status as status_of_class_session,
    session_start,
)
from src.domain.entities.auth import AuthContext
from src.domain.errors import ApiKeyExpiredError, ApiKeyNotStartedError, AuthenticationError
from src.domain.ports.router_repository import RouterRepositoryPort

# One cause code, one notice. The router owns every notice (ADR 0082); the texts are
# the ones `/v1/*` already shows for the same cause.
REFUSAL_NOTICES: dict[str, str] = {
    "invalid": AuthenticationError().message,
    "disabled": AuthenticationError().message,
    "expired": ApiKeyExpiredError().message,
    "not_started": ApiKeyNotStartedError().message,
}


# A Key Check writes a key's `last_used_at` at most once in this interval (ADR 0077).
LAST_USED_WRITE_INTERVAL = timedelta(seconds=60)


def _utc_now() -> datetime:
    return datetime.now(UTC)


# A Teacher Classes refusal: the user is unknown, disabled, or neither teacher nor admin.
NOT_A_TEACHER_REFUSAL: dict[str, Any] = {
    "accepted": False,
    "reason": "not_a_teacher",
    "message": "此帳號不是教師或管理員",
}


# A Student Check or Teacher Classes refusal: the Router Sign-in that `sid` names has
# ended, or it belongs to another user (ADR 0114).
SIGNED_OUT_REFUSAL: dict[str, Any] = {
    "accepted": False,
    "reason": "signed_out",
    "message": "已登出，請重新登入",
}


def _refusal(failure: str | None) -> dict[str, Any]:
    # `missing` (empty or whitespace key) and any cause without its own code are
    # answered as `invalid` (ADR 0083).
    reason = failure if failure in REFUSAL_NOTICES else "invalid"
    return {"accepted": False, "reason": reason, "message": REFUSAL_NOTICES[reason]}


def check_students_classroom_key(
    repo: RouterRepositoryPort,
    student_id: int,
    class_session_id: int,
    *,
    now: datetime,
    record_use: bool = True,
    last_used_write_interval: timedelta | None = None,
) -> tuple[AuthContext | None, str | None]:
    """The Key Check rule on the student's Classroom API Key for one sitting (ADR 0109).

    The Student Check, the refresh token and the student Standing all ask this, so a
    student gets one verdict everywhere. The answer is the Key Check verdict for that key:
    the context when it passes, else None and the cause. A student who never joined the
    sitting, or ids that do not exist, give no stored key, so the cause is `invalid`.
    """
    api_key = repo.classroom_api_key(student_id, class_session_id)
    context, failure = repo.verify_api_key_with_reason(
        api_key,
        now=now,
        record_use=record_use,
        last_used_write_interval=last_used_write_interval,
    )
    if context is not None and (context.session_id != class_session_id or context.class_id is None):
        return None, "invalid"
    return context, failure


def _display_name(context: AuthContext) -> str:
    # The holder's `users.name`: the Classroom Nickname for a nickname student, the
    # Google name otherwise (ADR 0095). Never the email.
    return context.name or ""


def _classroom_answer(context: AuthContext) -> dict[str, Any]:
    # The accepted answer for a Classroom API Key, for the Key Check and the Student Check.
    return {
        "accepted": True,
        "kind": "classroom",
        "student_id": int(context.user_id),
        "class_id": int(context.class_id),
        "class_session_id": int(context.session_id),
        "display_name": _display_name(context),
    }


_EARLIEST = datetime.min.replace(tzinfo=UTC)


def _start_order(session: Mapping[str, Any]) -> tuple[datetime, int]:
    # By `session_at`, then id. A start that is missing or does not parse goes first.
    return session_start(session) or _EARLIEST, int(session["id"])


def _class_entry(row: Mapping[str, Any]) -> dict[str, Any]:
    # A Class as Partner Services see it: its id and name.
    return {"id": int(row["id"]), "name": str(row["name"])}


class KeyCheckUseCase:
    def __init__(
        self,
        api_key_repo: RouterRepositoryPort,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self.api_key_repo = api_key_repo
        self.clock = clock

    def check(self, api_key: str) -> dict[str, Any]:
        context, failure = self.api_key_repo.verify_api_key_with_reason(
            api_key,
            now=self.clock(),
            last_used_write_interval=LAST_USED_WRITE_INTERVAL,
        )
        if context is None:
            return _refusal(failure)
        timing = current_key_check.get()
        if timing is not None and context.key_prefix and len(context.key_prefix) == 14 and len(api_key.strip()) > 14:
            timing.key_prefix = context.key_prefix
        if context.session_id is None:
            return self._personal_answer(context)
        return _classroom_answer(context)

    def student_check(self, student_id: int, class_session_id: int, sid: int) -> dict[str, Any]:
        """Whether one student is still a student of one sitting (ADR 0109).

        The verdict is the Key Check verdict for that student's Classroom API Key. The
        check does not record a use of the key: the student did not call with it. The
        Router Sign-in ``sid`` must also hold for that student (ADR 0114).
        """
        if not self._router_sign_in_holds(student_id, sid):
            return dict(SIGNED_OUT_REFUSAL)
        context, failure = check_students_classroom_key(
            self.api_key_repo, student_id, class_session_id, now=self.clock(), record_use=False
        )
        if context is None:
            return _refusal(failure)
        return _classroom_answer(context)

    def teacher_classes(self, user_id: int, sid: int) -> dict[str, Any]:
        """The Classes an active teacher or admin may manage (ADR 0094).

        Standing comes from the role table only, as for `is_admin` (ADR 0078). The Router
        Sign-in ``sid`` must also hold for that user (ADR 0114).
        """
        if not self._router_sign_in_holds(user_id, sid):
            return dict(SIGNED_OUT_REFUSAL)
        user = self.api_key_repo.get_user(user_id)
        if user is None or user.get("status") != "active":
            return dict(NOT_A_TEACHER_REFUSAL)
        roles = self.api_key_repo.role_table_roles(user_id)
        if "admin" not in roles and "teacher" not in roles:
            return dict(NOT_A_TEACHER_REFUSAL)
        is_admin = "admin" in roles
        return {
            "accepted": True,
            "user_id": user_id,
            "is_admin": is_admin,
            "classes": self._classes_in_progress(user_id, is_admin),
        }

    def class_session_status(self, class_session_id: int) -> dict[str, Any]:
        """Whether one Class Session is in progress, and its status, by the one rule (ADR 0101, 0102, 0104).

        A Class Session that does not exist gets the same answer as an ended one,
        so the answer does not tell whether the id exists.
        """
        session = self.api_key_repo.get_class_session(class_session_id)
        klass = self.api_key_repo.get_class(int(session["class_id"])) if session is not None else None
        status = "ended" if klass is None else status_of_class_session(klass, session, self.clock())
        if status != "in_progress":
            return {"in_progress": False, "status": status, "class_session_id": class_session_id}
        return {
            "in_progress": True,
            "status": status,
            "class_session_id": class_session_id,
            "class_id": int(klass["id"]),
        }

    def _router_sign_in_holds(self, user_id: int, sid: int) -> bool:
        """The Router Sign-in ``sid`` belongs to ``user_id`` and has not ended (ADR 0114).

        The list holds only the user's Router Sign-ins that are not revoked and not past the
        two-hour limit. A sign-out, a revoke, a switch to another user, a role change and a
        suspension all revoke the row.
        """
        live = self.api_key_repo.list_router_sign_ins(user_id, now=self.clock())
        return any(int(row["id"]) == sid for row in live)

    def _classes_in_progress(self, user_id: int, is_admin: bool) -> list[dict[str, Any]]:
        # Only Classes in progress (ADR 0101, ADR 0103). An admin gets every such Class;
        # anyone else the ones they own. Each lists every Class Session with its status,
        # ordered by `session_at`; all of them come from one query (ADR 0104).
        now = self.clock()
        rows = [row for row in self._manageable_class_rows(user_id, is_admin) if class_in_progress(row, now)]
        sessions_by_class: dict[int, list[Mapping[str, Any]]] = {int(row["id"]): [] for row in rows}
        for session in self.api_key_repo.list_class_sessions_of_classes(list(sessions_by_class)):
            sessions_by_class[int(session["class_id"])].append(session)
        return [
            {
                **_class_entry(row),
                "class_sessions": [
                    {
                        "id": int(session["id"]),
                        "name": str(session.get("name") or ""),
                        "session_at": session.get("session_at"),
                        "status": status_of_class_session(row, session, now),
                    }
                    for session in sorted(sessions_by_class[int(row["id"])], key=_start_order)
                ],
            }
            for row in rows
        ]

    def _managed_classes(self, user_id: int, is_admin: bool) -> list[dict[str, Any]]:
        # An admin may manage every Class, ended ones included; anyone else the
        # Classes they own (ADR 0083). Each Class carries only its id and name.
        return [_class_entry(row) for row in self._manageable_class_rows(user_id, is_admin)]

    def _manageable_class_rows(self, user_id: int, is_admin: bool) -> list[dict[str, Any]]:
        # The Class rows the holder may manage, by id: all for an admin, else the owned ones.
        rows = self.api_key_repo.list_classes(teacher_id=None if is_admin else user_id)
        return sorted(rows, key=lambda item: int(item["id"]))

    def _personal_answer(self, context: AuthContext) -> dict[str, Any]:
        # `is_admin` comes from the role table, never `users.role` (ADR 0078): a user
        # with no role rows is not an admin, whatever `users.role` says.
        user_id = int(context.user_id)
        is_admin = "admin" in self.api_key_repo.role_table_roles(user_id)
        return {
            "accepted": True,
            "kind": "personal",
            "user_id": user_id,
            "display_name": _display_name(context),
            "is_admin": is_admin,
            "classes": self._managed_classes(user_id, is_admin),
        }
