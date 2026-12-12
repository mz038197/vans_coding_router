"""Classroom Sign-in (ADR 0108): the sittings a browser joined on the Authorization Page.

One signed cookie holds a list. Each entry names the student and the Class Session by
integer id, the join method, and the sitting's end when the entry was written. It never
carries a key, an email, an Invite Code or a nickname. Nothing is stored in the database.

`ClassroomSignIns.review` is the one place that reads, checks and rewrites the list;
`ClassroomSignIns.remember` adds one entry after a redeem on the Authorization Page.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args

from src.application.use_cases.oauth_seals import derive_key, open_seal, seal
from src.domain.class_session_in_progress import class_in_progress
from src.domain.ports.router_repository import RouterRepositoryPort
from src.infrastructure.repositories.router_repository_helpers import parse_dt

# How the student joined the sitting on the Authorization Page; the Student ID Token names it.
LoginMethod = Literal["nickname", "google"]
LOGIN_NICKNAME: LoginMethod = "nickname"
LOGIN_GOOGLE: LoginMethod = "google"
LOGIN_METHODS: frozenset[str] = frozenset(get_args(LoginMethod))

# The Key Check writes `last_used_at` at most once in this interval (ADR 0077).
_KEY_CHECK_WRITE_INTERVAL = timedelta(seconds=60)

# The Key Check's reason for a key whose sitting has not started yet.
KEY_NOT_STARTED = "not_started"


@dataclass(frozen=True)
class ClassroomSignIn:
    """One remembered sitting: this student, in this Class Session, joined this way."""

    user_id: int
    session_id: int
    login_method: LoginMethod


@dataclass(frozen=True)
class SignInChoice:
    """One button on the confirmation page."""

    sign_in: ClassroomSignIn
    display_name: str
    class_name: str
    session_name: str


@dataclass(frozen=True)
class SealedSignIns:
    """The cookie to write: its value and its browser expiry. An empty list has no value."""

    value: str | None
    expires_at: datetime | None


@dataclass(frozen=True)
class SignInReview:
    """What a browser's Classroom Sign-ins give now, and the cookie to write back."""

    offered: tuple[SignInChoice, ...]
    cookie: SealedSignIns

    def find(self, session_id: int) -> ClassroomSignIn | None:
        """The offered Classroom Sign-in for this Class Session, or None."""
        return next((c.sign_in for c in self.offered if c.sign_in.session_id == session_id), None)


@dataclass(frozen=True)
class _Entry:
    sign_in: ClassroomSignIn
    ends: int  # the sitting's end, as a Unix time, when the entry was written


class ClassroomSignIns:
    def __init__(self, repo: RouterRepositoryPort, session_secret: str, clock: Callable[[], datetime]):
        self.repo = repo
        self.clock = clock
        self._key = derive_key(session_secret, b"vcr-oauth-classroom-sign-in")

    def review(self, sealed: str | None) -> SignInReview:
        """Check each Classroom Sign-in in the cookie and rewrite the cookie.

        An entry that passes is offered. An entry whose sitting has not started (the
        teacher moved the start later) is not offered, but it stays in the cookie while
        its Class is in progress. An entry that fails for any other reason is not offered
        and is removed. Each entry that stays gets the sitting's current end, so an
        extended sitting moves the expiry.
        """
        now = self.clock()
        offered: list[SignInChoice] = []
        kept: list[_Entry] = []
        for entry in self._open(sealed):
            sign_in = entry.sign_in
            sitting = self.repo.get_class_session(sign_in.session_id)
            if sitting is None:
                continue
            api_key = self.repo.classroom_api_key(sign_in.user_id, sign_in.session_id)
            context, failure = self.repo.verify_api_key_with_reason(
                api_key, now=now, last_used_write_interval=_KEY_CHECK_WRITE_INTERVAL
            )
            if context is not None and context.session_id == sign_in.session_id and context.class_id is not None:
                offered.append(self._choice(sign_in, sitting, int(context.class_id)))
            elif failure != KEY_NOT_STARTED or not self._class_in_progress(sitting, now):
                continue
            kept.append(_Entry(sign_in, _sitting_end(sitting) or entry.ends))
        return SignInReview(offered=tuple(offered), cookie=self._seal(kept))

    def remember(self, sealed: str | None, sign_in: ClassroomSignIn) -> SealedSignIns:
        """Add one Classroom Sign-in to the cookie. One entry per sitting: a new redeem for a
        sitting replaces the entry of any student already there, because a confirmation
        button names only the sitting."""
        entries = [e for e in self._open(sealed) if e.sign_in.session_id != sign_in.session_id]
        sitting = self.repo.get_class_session(sign_in.session_id)
        ends = _sitting_end(sitting) if sitting else None
        if ends is not None:
            entries.append(_Entry(sign_in, ends))
        return self._seal(entries)

    def _choice(self, sign_in: ClassroomSignIn, sitting: dict[str, Any], class_id: int) -> SignInChoice:
        """The button for a Classroom Sign-in whose key passed the Key Check."""
        klass = self.repo.get_class(class_id) or {}
        user = self.repo.get_user(sign_in.user_id) or {}
        return SignInChoice(
            sign_in=sign_in,
            display_name=str(user.get("name") or ""),
            class_name=str(klass.get("name") or ""),
            session_name=str(sitting.get("name") or ""),
        )

    def _class_in_progress(self, sitting: dict[str, Any], now: datetime) -> bool:
        """The Key Check answers `not_started` before it looks at the Class, so look here."""
        class_id = sitting.get("class_id")
        klass = self.repo.get_class(int(class_id)) if class_id is not None else None
        return klass is not None and class_in_progress(klass, now)

    def _open(self, sealed: str | None) -> list[_Entry]:
        payload = open_seal(self._key, sealed or "")
        if payload is None or not isinstance(payload.get("v"), list):
            return []
        now = self.clock().timestamp()
        entries: list[_Entry] = []
        for item in payload["v"]:
            entry = _entry(item)
            if entry is not None and now < entry.ends:
                entries.append(entry)
        return entries

    def _seal(self, entries: list[_Entry]) -> SealedSignIns:
        if not entries:
            return SealedSignIns(value=None, expires_at=None)
        ends = max(e.ends for e in entries)
        # Entry keys: "u" user id, "s" Class Session id, "m" login method, "e" sitting end.
        payload = {
            "v": [
                {"u": e.sign_in.user_id, "s": e.sign_in.session_id, "m": e.sign_in.login_method, "e": e.ends}
                for e in entries
            ],
            "e": ends,
        }
        return SealedSignIns(value=seal(self._key, payload), expires_at=datetime.fromtimestamp(ends, UTC))


def _entry(item: Any) -> _Entry | None:
    if not isinstance(item, dict):
        return None
    u, s, m, e = item.get("u"), item.get("s"), item.get("m"), item.get("e")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (u, s, e)) or m not in LOGIN_METHODS:
        return None
    return _Entry(ClassroomSignIn(user_id=u, session_id=s, login_method=m), e)


def _sitting_end(sitting: dict[str, Any]) -> int | None:
    """The sitting's end as a Unix time, or None."""
    expires_at = parse_dt(sitting["expires_at"])
    return int(expires_at.timestamp()) if expires_at else None
