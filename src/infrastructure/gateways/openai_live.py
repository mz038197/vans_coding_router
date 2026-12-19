"""OpenAI GPT-Live: start a WebRTC session, and end one over its sideband WebSocket (ADR 0115)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx
import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from src.domain.errors import UpstreamServiceError, UpstreamTransportError
from src.domain.ports.live_gateway import (
    LiveCloseFailedError,
    LiveClosing,
    LiveOffer,
    LiveSession,
    LiveSessionGoneError,
)
from src.infrastructure.config import ProviderSettings

START_TIMEOUT_SECONDS = 30.0
CLOSE_TIMEOUT_SECONDS = 15.0
# A sideband message can hold an image, which is larger than the 1 MiB default.
_MAX_MESSAGE_BYTES = 32 * 1024 * 1024

# All that the caller's data channel may send. `session.update` stays out.
ALLOWED_CLIENT_EVENTS = [
    "session.instructions.append",
    "session.thinking.append",
    "session.commentary.append",
    "session.input_audio.mute",
    "session.input_audio.unmute",
    "session.close",
]

Connect = Callable[[str, dict[str, str]], Awaitable[Any]]


async def _connect(url: str, headers: dict[str, str]) -> Any:
    return await websockets.connect(
        url, additional_headers=headers, max_size=_MAX_MESSAGE_BYTES, close_timeout=2
    )


class OpenAILiveGateway:
    def __init__(
        self,
        provider: ProviderSettings,
        *,
        identifier_secret: str,
        transport: httpx.AsyncBaseTransport | None = None,
        connect: Connect = _connect,
        close_timeout: float = CLOSE_TIMEOUT_SECONDS,
    ):
        self.key_env = provider.live_api_key_env
        self._base_url = provider.base_url.rstrip("/")
        self._identifier_secret = identifier_secret.encode("utf-8")
        self._transport = transport
        self._connect = connect
        self._close_timeout = close_timeout

    def is_configured(self) -> bool:
        return bool(_key(self.key_env))

    async def start(self, upstream_model: str, offer: LiveOffer, user_id: int) -> LiveSession:
        session: dict[str, Any] = {
            "model": upstream_model,
            "delegation": {"type": "client"},
            "store": False,
            "client": {"data_channel": {"allowed_client_events": ALLOWED_CLIENT_EVENTS}},
        }
        if offer.instructions is not None:
            session["instructions"] = offer.instructions
        if offer.voice is not None:
            session["audio"] = {"output": {"voice": offer.voice}}
        if offer.history:
            session["input"] = offer.history
        try:
            # One try only: a retry could start, and bill, a second session.
            async with httpx.AsyncClient(transport=self._transport, timeout=START_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    f"{self._base_url}/live/sessions",
                    headers=self._headers(_key(self.key_env), user_id),
                    json={"session": session, "transport": {"type": "webrtc", "sdp": offer.sdp}},
                )
        except httpx.HTTPError:
            raise UpstreamTransportError("暫時連不到 OpenAI，請稍後再試") from None
        body = _json_object(response.content)
        if response.status_code >= 400:
            raise UpstreamServiceError(
                status_code=response.status_code, backend="openai", body=_safe_error(body, response.status_code)
            )
        session_id = _text(body.get("session"), "id")
        answer = _text(body.get("transport"), "sdp")
        if not session_id:
            raise UpstreamServiceError(status_code=502, backend="openai", body=_error("OpenAI 的回應沒有通話編號"))
        return LiveSession(session_id=session_id, sdp=answer)

    async def close(self, session_id: str, key_env: str, user_id: int | None) -> LiveClosing:
        key = _key(key_env)
        if not key:
            raise LiveCloseFailedError(f"{key_env} is not set")
        base = self._base_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        url = f"{base}/live/sessions/{quote(session_id, safe='')}/attach"
        try:
            async with asyncio.timeout(self._close_timeout):
                return await self._close_over_sideband(url, self._headers(key, user_id))
        except (LiveSessionGoneError, LiveCloseFailedError):
            raise
        except InvalidStatus as exc:
            status = exc.response.status_code
            if status in (404, 410):
                raise LiveSessionGoneError() from None
            raise LiveCloseFailedError(f"HTTP {status}") from None
        except Exception as exc:
            # Only the type: the text of a lower-level error is not checked for secrets.
            raise LiveCloseFailedError(type(exc).__name__) from None

    def _headers(self, key: str, user_id: int | None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {key}"}
        if user_id is not None:
            # Keyed, because a plain hash of a small number is easy to turn back into the number.
            name = f"live-user:{user_id}".encode("utf-8")
            headers["OpenAI-Safety-Identifier"] = hmac.new(self._identifier_secret, name, hashlib.sha256).hexdigest()
        return headers

    async def _close_over_sideband(self, url: str, headers: dict[str, str]) -> LiveClosing:
        sideband = await self._connect(url, headers)
        try:
            try:
                await sideband.send(json.dumps({"type": "session.close"}))
            except ConnectionClosed:
                pass  # The session ended first; its last events may still be readable below.
            async for message in sideband:
                # Everything else, such as copies of the audio and images, is dropped unread.
                if not isinstance(message, str) or "session.closed" not in message:
                    continue
                event = _json_object(message)
                if event.get("type") != "session.closed":
                    continue
                usage = event.get("usage")
                seconds = usage.get("seconds") if isinstance(usage, dict) else None
                if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0:
                    seconds = None
                return LiveClosing(
                    seconds=None if seconds is None else int(seconds), reason=_text(event, "reason")[:64] or None
                )
        finally:
            await sideband.close()
        raise LiveCloseFailedError("the sideband ended before session.closed")


def _key(env_name: str) -> str:
    return (os.getenv(env_name) or "").strip() if env_name else ""


def _json_object(raw: str | bytes) -> dict[str, Any]:
    try:
        body = json.loads(raw)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _text(holder: Any, name: str) -> str:
    value = holder.get(name) if isinstance(holder, dict) else None
    return value if isinstance(value, str) else ""


def _error(message: str, **fields: str) -> dict[str, Any]:
    return {"error": {"message": message, **fields}}


def _safe_error(body: dict[str, Any], status_code: int) -> dict[str, Any]:
    """OpenAI's error without its message, which can repeat the request. Type and code still say why."""
    error = body.get("error")
    fields = {name: text[:100] for name in ("type", "code", "param") if (text := _text(error, name))}
    detail = fields.get("code") or fields.get("type") or f"HTTP {status_code}"
    where = f"，欄位 {fields['param']}" if "param" in fields else ""
    return _error(f"OpenAI 沒有接受這個通話：{detail}{where}", **fields)
