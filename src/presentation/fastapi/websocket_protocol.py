"""The WebSocket implementation of uvicorn, with a close that can wait for a slow program (ADR 0118).

Start the server with `--ws src.presentation.fastapi.websocket_protocol:PatientWebSocketProtocol`.
"""

from __future__ import annotations

from typing import Any

from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol


class PatientWebSocketProtocol(WebSocketsSansIOProtocol):
    """Reads `close_timeout` in a `websocket.close` message. Without it, nothing changes.

    uvicorn drops a connection 10 seconds after the close. The network can still hold more sound than a
    program plays in that time, and then the program never gets the reason that comes after the sound.
    """

    async def send(self, message: Any) -> None:
        seconds = message.get("close_timeout") if message["type"] == "websocket.close" else None
        if seconds == 0:
            # A normal close waits until the program has read everything, and this one reads nothing.
            self.transport.abort()
            return
        await super().send(message)
        if seconds is not None and self.close_timer is not None:
            self.close_timer.cancel()
            self.close_timer = self.loop.call_later(seconds, self.transport.abort)
