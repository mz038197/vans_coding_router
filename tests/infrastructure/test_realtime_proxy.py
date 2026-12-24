import json

from src.infrastructure.gateways.realtime_proxy import (
    http_base_to_realtime_ws_url,
    rewrite_realtime_client_text,
)


def test_http_base_to_realtime_ws_url():
    assert (
        http_base_to_realtime_ws_url("https://api.openai.com/v1")
        == "wss://api.openai.com/v1/realtime?intent=transcription"
    )


def _rewritten_session(session: dict) -> dict:
    raw = json.dumps({"type": "session.update", "session": session})
    return json.loads(rewrite_realtime_client_text(raw, "gpt-live-transcribe"))["session"]


def test_rewrite_pins_the_transcription_model():
    session = _rewritten_session(
        {
            "type": "transcription",
            "audio": {"input": {"transcription": {"model": "openai@another-model", "language": "zh"}}},
        }
    )
    assert session["audio"]["input"]["transcription"] == {"model": "gpt-live-transcribe", "language": "zh"}


def test_rewrite_adds_a_transcription_model_that_the_client_left_out():
    session = _rewritten_session({"type": "transcription", "audio": {"input": {"transcription": {"language": "zh"}}}})
    assert session["audio"]["input"]["transcription"] == {"model": "gpt-live-transcribe", "language": "zh"}


def test_rewrite_drops_session_model_and_adds_the_session_type():
    # OpenAI refuses `session.model`, and refuses an update with no `session.type`.
    session = _rewritten_session(
        {"model": "openai@gpt-live-transcribe", "audio": {"input": {"turn_detection": None}}}
    )
    assert session == {"type": "transcription", "audio": {"input": {"turn_detection": None}}}


def test_rewrite_leaves_non_session_update_untouched():
    raw = '{"type":"input_audio_buffer.append","audio":"abc"}'
    assert rewrite_realtime_client_text(raw, "gpt-live-transcribe") == raw
