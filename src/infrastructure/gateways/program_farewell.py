"""Tells a program why its connection ends, also when it reads slowly (ADR 0118)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from src.domain.voice_conversation_end import CLOSE_WAIT_SECONDS, REASON_WAIT_SECONDS
from src.infrastructure.gateways.realtime_proxy import stop_tasks

Sleep = Callable[[float], Awaitable[Any]]


async def say_goodbye(ws: WebSocket, tell: Callable[[float], Awaitable[None]], sleep: Sleep) -> None:
    """Run `tell`, which sends the reason and the close, for as long as the program may take for it.

    `tell` gets the time of the event loop at which the wait is over. After that, the router drops the
    connection. When the program leaves first, there is nobody to tell.
    """
    if ws.client_state == WebSocketState.DISCONNECTED:
        await _for_at_most(CLOSE_WAIT_SECONDS, tell(asyncio.get_running_loop().time() + CLOSE_WAIT_SECONDS), sleep)
        return
    if await _for_at_most(
        REASON_WAIT_SECONDS,
        tell(asyncio.get_running_loop().time() + REASON_WAIT_SECONDS),
        sleep,
        or_until=_until_the_program_left(ws),
    ):
        return
    await _for_at_most(CLOSE_WAIT_SECONDS, _drop(ws), sleep)


async def close_socket(ws: WebSocket, code: int, reason: str, answer_by: float | None) -> None:
    """Close the socket. `answer_by`: the program can take until then to read what is on its way.

    `PatientWebSocketProtocol` reads `close_timeout`. Any other web server ignores it.
    """
    message: dict[str, Any] = {"type": "websocket.close", "code": code, "reason": reason}
    if answer_by is not None:
        message["close_timeout"] = max(answer_by - asyncio.get_running_loop().time(), 1)
    await ws.send(message)


async def _for_at_most(
    seconds: float, work: Awaitable[None], sleep: Sleep, *, or_until: Awaitable[None] | None = None
) -> bool:
    """False: the time was over first."""
    working = asyncio.ensure_future(work)
    timeout = asyncio.ensure_future(sleep(seconds))
    others = [timeout] if or_until is None else [timeout, asyncio.ensure_future(or_until)]
    try:
        await asyncio.wait({working, *others}, return_when=asyncio.FIRST_COMPLETED)
        in_time = working.done() or not timeout.done()
    finally:
        await stop_tasks(*others)
        if not working.done():
            await stop_tasks(working)
    if not working.cancelled():
        working.result()
    return in_time


async def _until_the_program_left(ws: WebSocket) -> None:
    """Also throws away what the program still sends. The web server reads no pong and no close behind that."""
    with suppress(RuntimeError):
        while (await ws.receive())["type"] != "websocket.disconnect":
            pass


async def _drop(ws: WebSocket) -> None:
    with suppress(RuntimeError, WebSocketDisconnect):
        await ws.send({"type": "websocket.close", "code": 1011, "close_timeout": 0})
