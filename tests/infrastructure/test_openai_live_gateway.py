import asyncio
import json

import httpx
import pytest

from live_fakes import AUDIO_OFFER, LIVE_KEY, LIVE_KEY_ENV, VIDEO_OFFER, FakeOpenAILive
from src.domain.errors import UpstreamServiceError, UpstreamTransportError
from src.domain.extra_usage import is_openai_credit_exhaustion
from src.domain.ports.live_gateway import LiveCloseFailedError, LiveClosing, LiveOffer, LiveSessionGoneError
from src.infrastructure.config import ProviderSettings
from src.infrastructure.gateways.openai_live import OpenAILiveGateway


@pytest.fixture
def openai(monkeypatch) -> FakeOpenAILive:
    monkeypatch.setenv(LIVE_KEY_ENV, f" {LIVE_KEY}\n")
    return FakeOpenAILive()


def _gateway(openai: FakeOpenAILive, **options) -> OpenAILiveGateway:
    provider = ProviderSettings(
        name="openai", type="openai_compatible", base_url="https://api.openai.com/v1", live_api_key_env=LIVE_KEY_ENV
    )
    values = {"transport": openai.transport(), "connect": openai.connect, "identifier_secret": "s"}
    return OpenAILiveGateway(provider, **{**values, **options})


def test_a_start_sends_the_offer_unchanged_with_the_fixed_settings(openai):
    history = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}]
    offer = LiveOffer(model="x", sdp=VIDEO_OFFER, instructions="be kind", voice="marin", history=history)

    session = asyncio.run(_gateway(openai).start("gpt-live-1.2", offer, 7))

    assert (session.session_id, session.sdp) == ("live_1", openai.answer)
    assert openai.starts == [
        {
            "session": {
                "model": "gpt-live-1.2",
                "delegation": {"type": "client"},
                "store": False,
                "client": {
                    "data_channel": {
                        "allowed_client_events": [
                            "session.instructions.append",
                            "session.thinking.append",
                            "session.commentary.append",
                            "session.input_audio.mute",
                            "session.input_audio.unmute",
                            "session.close",
                        ]
                    }
                },
                "instructions": "be kind",
                "audio": {"output": {"voice": "marin"}},
                "input": history,
            },
            "transport": {"type": "webrtc", "sdp": VIDEO_OFFER},
        }
    ]
    assert openai.start_headers[0]["Authorization"] == f"Bearer {LIVE_KEY}"


def test_the_safety_identifier_is_a_stable_hash_for_each_user(openai):
    gateway = _gateway(openai)
    for user_id in (7, 7, 8):
        asyncio.run(gateway.start("gpt-live-1.2", LiveOffer(model="x", sdp=AUDIO_OFFER), user_id))

    first, again, other = [headers["OpenAI-Safety-Identifier"] for headers in openai.start_headers]
    assert first == again != other
    assert len(first) == 64


def test_a_refused_start_keeps_the_code_but_not_openais_message(openai):
    openai.start_error = (
        429,
        {"error": {"message": "echo of SECRET", "type": "insufficient_quota", "code": "insufficient_quota"}},
    )
    with pytest.raises(UpstreamServiceError) as caught:
        asyncio.run(_gateway(openai).start("gpt-live-1.2", LiveOffer(model="x", sdp=AUDIO_OFFER), 7))

    body = caught.value.details["body"]
    assert "SECRET" not in json.dumps(body)
    assert is_openai_credit_exhaustion(429, body)


def test_a_failed_connection_is_tried_once_and_hides_its_cause(openai):
    tries = []

    def broken(request: httpx.Request) -> httpx.Response:
        tries.append(request)
        raise httpx.ConnectError(f"boom {LIVE_KEY}")

    with pytest.raises(UpstreamTransportError) as caught:
        asyncio.run(
            _gateway(openai, transport=httpx.MockTransport(broken)).start(
                "gpt-live-1.2", LiveOffer(model="x", sdp=AUDIO_OFFER), 7
            )
        )
    assert len(tries) == 1
    assert LIVE_KEY not in str(caught.value)
    assert caught.value.__suppress_context__


def test_a_close_drops_audio_and_video_and_reads_the_official_seconds(openai, caplog):
    caplog.set_level("DEBUG")
    openai.events_before_close = [
        json.dumps({"type": "session.output_audio.delta", "delta": "AUDIO-BYTES"}),
        json.dumps({"type": "session.delegation.video.delta", "delta": "VIDEO-BYTES session.closed"}),
        "not json session.closed",
    ]
    openai.closed_seconds = 321

    closing = asyncio.run(_gateway(openai).close("live_1", LIVE_KEY_ENV, 7))

    assert closing == LiveClosing(seconds=321, reason="close_requested")
    assert openai.closed_sessions == ["live_1"]
    url, headers = openai.attached[0]
    assert url == "wss://api.openai.com/v1/live/sessions/live_1/attach"
    assert headers["Authorization"] == f"Bearer {LIVE_KEY}"
    assert openai.sidebands_left == 1
    for secret in ("AUDIO-BYTES", "VIDEO-BYTES", "SECRET-SNAPSHOT", LIVE_KEY):
        assert secret not in caplog.text


def test_a_closed_event_without_usage_has_no_seconds(openai):
    openai.closed_seconds = None
    closing = asyncio.run(_gateway(openai).close("live_1", LIVE_KEY_ENV, None))
    assert closing.seconds is None


@pytest.mark.parametrize("status", [404, 410])
def test_a_session_that_openai_no_longer_has_is_gone(openai, status):
    openai.attach_status = status
    with pytest.raises(LiveSessionGoneError):
        asyncio.run(_gateway(openai).close("live_1", LIVE_KEY_ENV, 7))


def test_other_close_failures_say_why_without_secrets(openai):
    openai.attach_status = 503
    with pytest.raises(LiveCloseFailedError, match="^HTTP 503$"):
        asyncio.run(_gateway(openai).close("live_1", LIVE_KEY_ENV, 7))

    openai.attach_status, openai.attach_error = None, ValueError(f"bad header {LIVE_KEY}")
    with pytest.raises(LiveCloseFailedError, match="^ValueError$"):
        asyncio.run(_gateway(openai).close("live_1", LIVE_KEY_ENV, 7))

    openai.attach_error, openai.confirms_close = None, False
    with pytest.raises(LiveCloseFailedError, match="before session.closed"):
        asyncio.run(_gateway(openai).close("live_1", LIVE_KEY_ENV, 7))


def test_a_close_needs_the_key_that_started_the_call(openai, monkeypatch):
    monkeypatch.delenv(LIVE_KEY_ENV)
    with pytest.raises(LiveCloseFailedError, match=LIVE_KEY_ENV):
        asyncio.run(_gateway(openai).close("live_1", LIVE_KEY_ENV, 7))
    assert openai.attached == []
