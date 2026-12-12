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
from src.domain.ports.router_repository import RouterRepositoryPort
from src.infrastructure.repositories.router_repository_helpers import parse_dt

# How the student joined the sitting on the Authorization Page; the Student ID Token names it.
LoginMethod = Literal["nickname", "google"]
LOGIN_NICKNAME: LoginMethod = "nickname"
LOGIN_GOOGLE: LoginMethod = "google"
LOGIN_METHODS: frozenset[str] = frozenset(get_args(LoginMethod))

# The Key Check writes `last_used_at` at most once in this interval (ADR 0077).
_KEY_CHECK_WRITE_INTERVAL = timedelta(seconds=60)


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
        teacher moved the start later) is not offered, but it stays in the cookie. An
        entry that fails for any other reason is not offered and is removed. Each entry
        that stays gets the sitting's current end, so an extended sitting moves the expiry.
        """
        offered: list[SignInChoice] = []
        kept: list[_Entry] = []
        for entry in self._open(sealed):
            choice, failure = self._choice(entry.sign_in)
            if choice is not None:
                offered.append(choice)
            elif failure != "not_started":
                continue
            kept.append(_Entry(entry.sign_in, self._sitting_end(entry.sign_in.session_id) or entry.ends))
        return SignInReview(offered=tuple(offered), cookie=self._seal(kept))

    def remember(self, sealed: str | None, sign_in: ClassroomSignIn) -> SealedSignIns:
        """Add one Classroom Sign-in to the cookie. One entry per sitting: a new redeem for a
        sitting replaces the entry of any student already there, because a confirmation
        button names only the sitting."""
        entries = [e for e in self._open(sealed) if e.sign_in.session_id != sign_in.session_id]
        ends = self._sitting_end(sign_in.session_id)
        if ends is not None:
            entries.append(_Entry(sign_in, ends))
        return self._seal(entries)

    def _choice(self, sign_in: ClassroomSignIn) -> tuple[SignInChoice | None, str | None]:
        """The button for a Classroom Sign-in whose key passes the Key Check and no failure,
        else no button and the Key Check's failure reason."""
        api_key = self.repo.classroom_api_key(sign_in.user_id, sign_in.session_id)
        context, failure = self.repo.verify_api_key_with_reason(
            api_key, now=self.clock(), last_used_write_interval=_KEY_CHECK_WRITE_INTERVAL
        )
        if context is None or context.session_id != sign_in.session_id or context.class_id is None:
            return None, failure or "invalid"
        sitting = self.repo.get_class_session(sign_in.session_id) or {}
        klass = self.repo.get_class(int(context.class_id)) or {}
        user = self.repo.get_user(sign_in.user_id) or {}
        return SignInChoice(
            sign_in=sign_in,
            display_name=str(user.get("name") or ""),
            class_name=str(klass.get("name") or ""),
            session_name=str(sitting.get("name") or ""),
        ), None

    def _sitting_end(self, session_id: int) -> int | None:
        sitting = self.repo.get_class_session(session_id)
        expires_at = parse_dt(sitting["expires_at"]) if sitting else None
        return int(expires_at.timestamp()) if expires_at else None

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
        payload = {
            "v": [
                {"u": e.sign_in.user_id, "k": e.sign_in.session_id, "m": e.sign_in.login_method, "e": e.ends}
                for e in entries
            ],
            "e": ends,
        }
        return SealedSignIns(value=seal(self._key, payload), expires_at=datetime.fromtimestamp(ends, UTC))


def _entry(item: Any) -> _Entry | None:
    if not isinstance(item, dict):
        return None
    u, k, m, e = item.get("u"), item.get("k"), item.get("m"), item.get("e")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (u, k, e)) or m not in LOGIN_METHODS:
        return None
    return _Entry(ClassroomSignIn(user_id=u, session_id=k, login_method=m), e)
