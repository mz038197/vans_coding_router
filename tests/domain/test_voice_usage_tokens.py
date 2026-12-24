"""What OpenAI reports about one response of a Voice Conversation, and what it costs (ADR 0118)."""

from __future__ import annotations

import pytest

from src.domain.voice_conversation_usage import ConversationTokens, TokenPrices, VoiceConversationUsage

# The official prices of gpt-realtime-2.1 on 2026-12-24, in US dollars for 1M tokens.
PRICES = TokenPrices(
    audio_input=32.0,
    audio_input_cached=0.4,
    audio_output=64.0,
    text_input=4.0,
    text_input_cached=0.4,
    text_output=24.0,
)


def usage(**changes) -> dict:
    """The example of OpenAI's reference for `response.done`."""
    example = {
        "total_tokens": 253,
        "input_tokens": 132,
        "output_tokens": 121,
        "input_token_details": {
            "text_tokens": 119,
            "audio_tokens": 13,
            "image_tokens": 0,
            "cached_tokens": 64,
            "cached_tokens_details": {"text_tokens": 64, "audio_tokens": 0, "image_tokens": 0},
        },
        "output_token_details": {"text_tokens": 30, "audio_tokens": 91},
    }
    return {**example, **changes}


def done(response_id: str = "r1", reported: object = None) -> dict:
    return {"type": "response.done", "response": {"id": response_id, "status": "completed", "usage": reported}}


def created(response_id: str = "r1") -> dict:
    return {"type": "response.created", "response": {"id": response_id, "status": "in_progress", "usage": None}}


def test_cached_tokens_are_part_of_the_input_and_are_billed_once():
    seen = VoiceConversationUsage()
    assert seen.collect(done(reported=usage())) is True
    assert seen.tokens == ConversationTokens(
        input_audio=13, input_text=119, cached_audio=0, cached_text=64, output_audio=91, output_text=30
    )
    # 13 × 32 + 55 × 4 + 64 × 0.4 + 91 × 64 + 30 × 24 = 7205.6, for 1M tokens.
    assert PRICES.cost_usd(seen.tokens) == pytest.approx(0.0072056)
    assert seen.missing is False


def test_responses_add_up_and_a_repeated_report_counts_once():
    seen = VoiceConversationUsage()
    seen.collect(done("r1", usage()))
    assert seen.collect(done("r1", usage())) is False
    seen.collect(done("r2", usage()))
    assert (seen.tokens.input_total, seen.tokens.output_total) == (264, 242)


def test_several_responses_can_be_open():
    seen = VoiceConversationUsage()
    for event in (created("r1"), created("r2"), created("r3"), done("r2", usage())):
        seen.collect(event)
    assert seen.open_responses == ("r1", "r3")
    seen.collect(created("r2"))
    assert seen.open_responses == ("r1", "r3")


@pytest.mark.parametrize(
    "reported",
    [
        None,
        "many",
        {},
        usage(input_token_details=None),
        usage(output_token_details={"text_tokens": 30}),
        usage(input_token_details={"text_tokens": 119, "audio_tokens": 3, "image_tokens": 10}),
        usage(input_token_details={"text_tokens": 119, "audio_tokens": 13, "cached_tokens": 64}),
        usage(
            input_token_details={
                "text_tokens": 119, "audio_tokens": 13, "cached_tokens": 20, "cached_tokens_details": {"audio_tokens": 20}
            }
        ),
        usage(output_token_details={"text_tokens": -30, "audio_tokens": 151}),
        usage(output_token_details={"text_tokens": True, "audio_tokens": 120}),
    ],
)
def test_a_report_that_does_not_add_up_is_missing_usage_and_not_an_error(reported):
    seen = VoiceConversationUsage()
    assert seen.collect(done(reported=reported)) is True
    assert seen.missing is True


def test_a_report_without_totals_or_cached_tokens_is_complete():
    seen = VoiceConversationUsage()
    seen.collect(
        done(
            reported={
                "input_token_details": {"text_tokens": 1, "audio_tokens": 2},
                "output_token_details": {"text_tokens": 3, "audio_tokens": 4},
            }
        )
    )
    assert (seen.tokens.input_total, seen.tokens.output_total, seen.missing) == (3, 7, False)


@pytest.mark.parametrize("event", [{}, {"type": "response.done"}, {"type": "response.created", "response": "r1"}])
def test_an_event_without_its_response_does_not_raise(event):
    seen = VoiceConversationUsage()
    seen.collect(event)
    assert seen.open_responses == ()
    assert seen.tokens == ConversationTokens()


def test_a_conversation_has_begun_at_the_first_event_that_is_not_an_error():
    seen = VoiceConversationUsage()
    seen.collect({"type": "error", "error": {"code": "credit_balance_exhausted"}})
    assert seen.begun is False
    seen.collect({"type": "session.created"})
    assert seen.begun is True
