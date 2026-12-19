from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

LIVE_CALL_CHECK_INTERVAL_SEC = 5.0


async def run_live_call_watch(live: Any, interval_sec: float = LIVE_CALL_CHECK_INTERVAL_SEC) -> None:
    """Check the Live Calls every 5 seconds until the task is cancelled (ADR 0115)."""
    failing = False
    while True:
        await asyncio.sleep(interval_sec)
        try:
            await live.sweep()
            failing = False
        except Exception:
            # One error for each outage, not one every 5 seconds.
            if not failing:
                logger.exception("Live call check failed")
            failing = True
