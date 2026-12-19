from __future__ import annotations

from datetime import datetime
from typing import Protocol

from src.domain.entities.auth import AuthContext
from src.domain.live_call import LiveCall, LiveSeconds


class LiveCallRepositoryPort(Protocol):
    def add_live_call(self, call: LiveCall) -> None:
        ...

    def get_live_call(self, call_id: str) -> LiveCall | None:
        ...

    def list_open_live_calls(self) -> list[LiveCall]:
        ...

    def record_live_heartbeat(self, call_id: str, at: datetime) -> bool:
        ...

    def request_live_call_close(self, call_id: str, reason: str, at: datetime) -> None:
        ...

    def finish_live_call(
        self, call_id: str, seconds: int, reason: str | None, *, estimated: bool, at: datetime
    ) -> None:
        ...

    def live_seconds(self, start: datetime, end: datetime, now: datetime) -> dict[int | None, LiveSeconds]:
        ...

    def record_token_usage(self, auth: AuthContext, model: str, api_endpoint: str = "") -> None:
        ...
