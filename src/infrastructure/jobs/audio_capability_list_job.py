"""Refresh the in-process Audio Capability List."""

from __future__ import annotations

import asyncio

from src.application.audio_capability_list import AUDIO_LIST_REFRESH_INTERVAL_SEC, AudioCapabilityList


async def run_audio_capability_list_refresh(
    capabilities: AudioCapabilityList,
    interval_sec: float = AUDIO_LIST_REFRESH_INTERVAL_SEC,
) -> None:
    """Fill the list after each interval, until the task is cancelled."""
    while True:
        await asyncio.sleep(interval_sec)
        await capabilities.fill()
