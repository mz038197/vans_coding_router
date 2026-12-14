from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class AuthContext:
    user_id: int | None
    email: str | None
    name: str | None
    role: str | None = None
    roles: tuple[str, ...] = ()
    is_admin: bool = False
    api_key_id: int | None = None
    session_id: int | None = None
    class_id: int | None = None
    key_prefix: str | None = None

    @property
    def teacher_name(self) -> str | None:
        return self.name or self.email


# How a person signed in to the router (ADR 0113). A row from before the column counts as Google.
SIGN_IN_GOOGLE = "google"
SIGN_IN_NICKNAME = "nickname"
SIGN_IN_METHODS = frozenset({SIGN_IN_GOOGLE, SIGN_IN_NICKNAME})


@dataclass(frozen=True)
class RouterSignInContext:
    """One Router Sign-in (ADR 0113): one user in one browser. It holds no rights."""

    session_id: int
    user_id: int
    browser_description: str
    created_at: datetime
    last_seen_at: datetime
    absolute_expires_at: datetime
    sign_in_method: str = SIGN_IN_GOOGLE
