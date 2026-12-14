"""What the Sign-in Page does (ADR 0113): it answers only who the person is.

A sign-in makes a Router Sign-in. When the person typed an Invite Code, the sign-in also
takes a seat in that sitting. This module holds the two seat rules that every sign-in
form uses, so no page keeps its own copy:

- **Nickname Redeem**: the Invite Code and a Classroom Nickname name the user.
- **Google redeem**: a Google user takes a seat with the Invite Code.
- **Seat for the current Router Sign-in** (「用其他邀請碼」): a person who is already signed in
  takes a seat with no Google and no nickname. A nickname student does so only in the own
  Class; another Class needs a new nickname, so that student is another user.

Only the Sign-in Page uses them: in Portal mode, and in student mode for an OAuth Client.
The Authorization Page no longer signs a person in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.application.use_cases.portal_use_case import PortalUseCase
from src.domain.entities.auth import SIGN_IN_GOOGLE, SIGN_IN_NICKNAME, RouterSignInContext
from src.infrastructure.repositories.router_repository_base import OTHER_CLASS_INVITE_NOTICE

# Redeem refusals the repository raises in English; the pages show them in Traditional Chinese.
_REDEEM_NOTICES = {
    "invalid invite": "邀請碼無效，請確認後再輸入。",
    "expired invite": "這堂課已結束，邀請碼無法再使用。",
    "classroom nickname is required": "請輸入暱稱。",
    "classroom nickname is too long": "暱稱最多 64 個字。",
}


# On the Sign-in Page the nickname field is on the same page, so the notice points there.
OTHER_CLASS_SIGN_IN_NOTICE = "這個邀請碼屬於其他班級。請在下方輸入暱稱，以那個班級的另一位學生加入。"


def redeem_notice(exc: Exception) -> str:
    message = str(exc)
    return _REDEEM_NOTICES.get(message, message)


@dataclass(frozen=True)
class Seat:
    """A seat that a sign-in took: the user and the sitting."""

    user_id: int
    class_session_id: int


@dataclass(frozen=True)
class SignedIn:
    """The result of a sign-in: the new token for the cookie, its Router Sign-in, and the seat it took."""

    token: str
    router_sign_in: RouterSignInContext
    seat: Seat | None = None


class SignInUseCase:
    def __init__(self, portal: PortalUseCase):
        self.portal = portal

    def nickname_redeem(self, invite_code: str, nickname: str) -> Seat:
        """Nickname Redeem. A refusal raises ValueError with its notice."""
        if not (invite_code or "").strip():
            raise ValueError("請輸入邀請碼。")
        try:
            result = self.portal.redeem_with_nickname(invite_code, nickname)
        except ValueError as exc:
            raise ValueError(redeem_notice(exc)) from None
        return Seat(user_id=self._redeemed_user_id(result), class_session_id=int(result["session"]["id"]))

    def google_redeem(self, user_id: int, invite_code: str) -> Seat:
        """A Google user takes a seat with the Invite Code. A refusal raises ValueError with its notice."""
        if not (invite_code or "").strip():
            raise ValueError("請輸入邀請碼。")
        try:
            result = self.portal.redeem(user_id, invite_code)
        except ValueError as exc:
            raise ValueError(redeem_notice(exc)) from None
        return Seat(user_id=int(user_id), class_session_id=int(result["session"]["id"]))

    def seat_for_current_sign_in(self, router_sign_in: RouterSignInContext, invite_code: str) -> Seat:
        """A seat for the user of the current Router Sign-in, with no new sign-in (ADR 0113).

        A nickname student gets a seat only in the own Class. A refusal raises ValueError with its notice.
        """
        if not (invite_code or "").strip():
            raise ValueError("請輸入邀請碼。")
        user_id = int(router_sign_in.user_id)
        try:
            result = self.portal.redeem(
                user_id, invite_code, own_class_only=router_sign_in.sign_in_method == SIGN_IN_NICKNAME
            )
        except ValueError as exc:
            if str(exc) == OTHER_CLASS_INVITE_NOTICE:
                raise ValueError(OTHER_CLASS_SIGN_IN_NOTICE) from None
            raise ValueError(redeem_notice(exc)) from None
        return Seat(user_id=user_id, class_session_id=int(result["session"]["id"]))

    def sign_in_with_nickname(
        self, invite_code: str, nickname: str, browser_description: str, current_token: str | None
    ) -> SignedIn:
        """Nickname Redeem, then a new Router Sign-in for that user (a new token each time)."""
        seat = self.nickname_redeem(invite_code, nickname)
        token, context = self.portal.sign_in(seat.user_id, browser_description, current_token, SIGN_IN_NICKNAME)
        return SignedIn(token=token, router_sign_in=context, seat=seat)

    def sign_in_with_google(
        self, user_id: int, browser_description: str, current_token: str | None
    ) -> SignedIn:
        """A new Router Sign-in for a Google user (a new token each time)."""
        token, context = self.portal.sign_in(user_id, browser_description, current_token, SIGN_IN_GOOGLE)
        return SignedIn(token=token, router_sign_in=context)

    def _redeemed_user_id(self, result: dict[str, Any]) -> int:
        context = self.portal.repo.verify_api_key_context(result["api_key"])
        if context is None or context.user_id is None:
            raise ValueError("無法領取這堂課的 API Key，請稍後再試。")
        return int(context.user_id)
