"""Time a Key Check through the last ASGI send, including early refusals."""

import asyncio
import logging
from time import perf_counter

from fastapi import FastAPI
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.application.key_check_timing import KeyCheckTiming, current_key_check

logger = logging.getLogger(__name__)


class RouterApp(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Starlette sends unhandled errors outside every layer installed with add_middleware.
        return KeyCheckTimingMiddleware(super().build_middleware_stack())


class KeyCheckTimingMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != "/internal/key-check":
            await self.app(scope, receive, send)
            return

        start = perf_counter()
        timing = KeyCheckTiming()
        token = current_key_check.set(timing)
        status = None
        finished = None
        outcome = "interrupted"
        disconnected = False

        async def timed_receive() -> Message:
            nonlocal disconnected
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected = True
            return message

        async def timed_send(message: Message) -> None:
            nonlocal status, finished, outcome, disconnected
            try:
                await send(message)
            except OSError:
                disconnected = True
                raise
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                finished = perf_counter()
                outcome = "complete"

        try:
            await self.app(scope, timed_receive, timed_send)
        except (asyncio.CancelledError, ClientDisconnect):
            outcome = "interrupted"
            raise
        except Exception:
            outcome = "error"
            raise
        finally:
            end = finished if finished is not None else perf_counter()
            current_key_check.reset(token)
            logger.info(
                "Key Check timing status=%s outcome=%s total_ms=%.3f acquire_ms=%.3f query_ms=%.3f key_prefix=%s",
                status or "-", "interrupted" if disconnected else outcome, (end - start) * 1000,
                timing.acquire.milliseconds(end), timing.query.milliseconds(end),
                timing.key_prefix or "-",
            )
