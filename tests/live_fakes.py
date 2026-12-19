"""A fake OpenAI GPT-Live: the HTTP start and the sideband WebSocket, with no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

AUDIO_OFFER = "v=0\r\no=- 1 2 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendrecv\r\n"
VIDEO_SECTION = "m=video 9 UDP/TLS/RTP/SAVPF 102\r\na=rtpmap:102 H264/90000\r\na=sendonly\r\n"
VIDEO_OFFER = AUDIO_OFFER + VIDEO_SECTION
AUDIO_ANSWER = AUDIO_OFFER.replace("o=- 1 2", "o=- 8 9")
VIDEO_ANSWER = AUDIO_ANSWER + VIDEO_SECTION.replace("sendonly", "recvonly")

LIVE_KEY_ENV = "OPENAI_LIVE_API_KEY"
# Not a key: the marker that the leak tests look for.
LIVE_KEY = "fake-live-key-marker"


class Clock:
    def __init__(self, now: datetime = datetime(2026, 12, 19, 4, 0, tzinfo=UTC)):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeSideband:
    def __init__(self, openai: FakeOpenAILive, session_id: str):
        self._openai = openai
        self._session_id = session_id
        self._events: list[str] = []

    async def send(self, message: str) -> None:
        self._openai.sent.append((self._session_id, json.loads(message)))
        self._events = list(self._openai.events_before_close)
        if self._openai.confirms_close:
            self._events.append(json.dumps(self._openai.closed_event()))

    async def close(self) -> None:
        self._openai.sidebands_left += 1

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)


class FakeOpenAILive:
    def __init__(self):
        self.starts: list[dict] = []
        self.start_headers: list[httpx.Headers] = []
        self.attached: list[tuple[str, dict[str, str]]] = []
        self.sent: list[tuple[str, dict]] = []
        self.sidebands_left = 0
        self.answer = AUDIO_ANSWER
        self.start_error: tuple[int, dict] | None = None
        self.attach_status: int | None = None
        self.attach_error: Exception | None = None
        self.events_before_close: list[str] = []
        self.confirms_close = True
        self.closed_seconds: int | None = 20
        self.closed_reason = "close_requested"

    def closed_event(self) -> dict:
        event = {"type": "session.closed", "reason": self.closed_reason, "session": {"instructions": "SECRET-SNAPSHOT"}}
        if self.closed_seconds is not None:
            event["usage"] = {"seconds": self.closed_seconds}
        return event

    @property
    def closed_sessions(self) -> list[str]:
        return [session_id for session_id, event in self.sent if event == {"type": "session.close"}]

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "https://api.openai.com/v1/live/sessions"
            self.starts.append(json.loads(request.content))
            self.start_headers.append(request.headers)
            if self.start_error is not None:
                status, body = self.start_error
                return httpx.Response(status, json=body)
            return httpx.Response(
                201,
                json={
                    "session": {"id": f"live_{len(self.starts)}"},
                    "transport": {"type": "webrtc", "sdp": self.answer},
                },
            )

        return httpx.MockTransport(handle)

    async def connect(self, url: str, headers: dict[str, str]) -> FakeSideband:
        self.attached.append((url, headers))
        if self.attach_error is not None:
            raise self.attach_error
        if self.attach_status is not None:
            raise InvalidStatus(Response(self.attach_status, "no", Headers()))
        return FakeSideband(self, url.split("/")[-2])
