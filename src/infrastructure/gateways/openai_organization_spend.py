"""Organization Monthly Spend: what one OpenAI organization has spent this month (VC-271).

Only an Admin key can read it. The key goes to OpenAI and nowhere else: a log line here has the
path and the kind of failure, never an error text, because an error text can repeat the key.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import httpx

from src.domain.extra_usage import (
    organization_costs_from_page,
    organization_monthly_spend,
    organization_spend_limit_from_payload,
)

logger = logging.getLogger(__name__)

_COSTS_PATH = "/organization/costs"
_SPEND_LIMIT_PATH = "/organization/spend_limit"
_REQUEST_TIMEOUT = httpx.Timeout(10.0)
# The costs are per day, so a fresh number every few minutes is enough.
_GOOD_READ_TTL_SEC = 300.0
_FAILED_READ_TTL_SEC = 60.0
# The Portal panel waits this long for the first read of a month, and never for a later one.
FIRST_READ_WAIT_SEC = 2.0
_DAYS_PER_PAGE = 31
_MAX_PAGES = 5


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class OpenAIOrganizationSpend:
    def __init__(self, base_url: str, admin_key: str, client: Callable[[], Awaitable[httpx.AsyncClient]]):
        self._base_url = base_url.rstrip("/")
        self._admin_key = admin_key
        self._client = client
        self._month: datetime | None = None
        self._spend: dict[str, Any] | None = None
        self._read_again_at = 0.0
        self._reading: asyncio.Task[None] | None = None

    async def current(self) -> dict[str, Any] | None:
        """The spend of this month, or None while it is unknown. A slow read goes on behind the panel."""
        month = utc_now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if self._month == month and time.monotonic() < self._read_again_at:
            return self._spend
        if self._reading is None or self._reading.done():
            self._reading = asyncio.create_task(self._read(month))
        if self._month != month:
            await asyncio.wait({self._reading}, timeout=FIRST_READ_WAIT_SEC)
        return self._spend if self._month == month else None

    async def stop(self) -> None:
        if self._reading is not None:
            self._reading.cancel()
            await asyncio.gather(self._reading, return_exceptions=True)
            self._reading = None

    async def _read(self, month: datetime) -> None:
        used, limit = await asyncio.gather(self._costs_since(month), self._spend_limit())
        self._spend = None if used is None else organization_monthly_spend(used, limit)
        self._month = month
        self._read_again_at = time.monotonic() + (_FAILED_READ_TTL_SEC if used is None else _GOOD_READ_TTL_SEC)

    async def _costs_since(self, month: datetime) -> float | None:
        """The sum of every page. None when a page is missing, because a part of the sum is a wrong number."""
        params: dict[str, Any] = {"start_time": int(month.timestamp()), "limit": _DAYS_PER_PAGE}
        total = 0.0
        for _ in range(_MAX_PAGES):
            page = organization_costs_from_page(await self._get(_COSTS_PATH, params))
            if page is None:
                return None
            cost, next_page = page
            total += cost
            if next_page is None:
                return total
            params = {**params, "page": next_page}
        logger.info("openai_organization_document_unavailable path=%s reason=too_many_pages", _COSTS_PATH)
        return None

    async def _spend_limit(self) -> float | None:
        return organization_spend_limit_from_payload(await self._get(_SPEND_LIMIT_PATH))

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            client = await self._client()
            response = await client.get(
                self._base_url + path,
                params=params,
                headers={"Authorization": f"Bearer {self._admin_key}", "Accept": "application/json"},
                timeout=_REQUEST_TIMEOUT,
            )
            if response.status_code == 200:
                return response.json()
            reason = f"status_{response.status_code}"
        except Exception as exc:
            reason = type(exc).__name__
        logger.info("openai_organization_document_unavailable path=%s reason=%s", path, reason)
        return None
