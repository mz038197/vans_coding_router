"""The prices of Voice Conversations and Realtime Translations come from the router configuration."""

from pathlib import Path

import pytest

from src.domain.voice_conversation_usage import TokenPrices
from src.infrastructure.config import apply_runtime_settings, load_router_settings

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

ONE_MODEL = """
realtime:
  prices:
    "openai@gpt-realtime-2.1":
      audio_input: 32
      audio_input_cached: 0.4
      audio_output: 64
      text_input: 4
      text_input_cached: 0.4
      text_output: 24
  caption_prices:
    "openai@gpt-transcribe": 0.0045
  translation_prices:
    "openai@gpt-realtime-translate": 0.034
"""


def _config(tmp_path: Path, text: str) -> str:
    path = tmp_path / "router.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_without_the_section_no_model_has_a_price(tmp_path):
    for text in ("{}", "realtime:\n", "realtime:\n  prices:\n  caption_prices:\n  translation_prices:\n"):
        realtime = load_router_settings(_config(tmp_path, text)).realtime
        assert (realtime.prices, realtime.caption_prices, realtime.translation_prices) == ({}, {}, {})


@pytest.mark.parametrize("name", ["router.example.yaml", "router.prod.yaml", "router.stg.example.yaml"])
def test_shipped_configs_have_the_official_prices(name):
    # https://developers.openai.com/api/docs/pricing on 2026-12-24.
    settings = load_router_settings(str(CONFIG_DIR / name))
    # The Portal can store settings in the database. They must not remove the prices.
    for current in (settings, apply_runtime_settings(settings, {"archive_after_days": "3"})):
        assert current.realtime.prices == {
            "openai@gpt-realtime-2.1": TokenPrices(
                audio_input=32.0, audio_input_cached=0.4, audio_output=64.0,
                text_input=4.0, text_input_cached=0.4, text_output=24.0,
            ),
            "openai@gpt-realtime-2.1-mini": TokenPrices(
                audio_input=10.0, audio_input_cached=0.3, audio_output=20.0,
                text_input=0.6, text_input_cached=0.06, text_output=2.4,
            ),
        }
        assert current.realtime.caption_prices == {"openai@gpt-transcribe": 0.0045}
        # The model pages of OpenAI on 2026-12-25.
        assert current.realtime.translation_prices == {
            "openai@gpt-realtime-translate": 0.034,
            "openai@gpt-realtime-whisper": 0.017,
        }


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("audio_input: 32", "audio_input: many", "audio_input"),
        ("audio_input: 32", "audio_input: -1", "audio_input"),
        ("audio_input: 32", "audio_input: .nan", "audio_input"),
        ("audio_input: 32", "audio_input: .inf", "audio_input"),
        ("audio_input: 32", "audio_input: true", "audio_input"),
        ("audio_input: 32", "audio_input:", "audio_input"),
        ("      audio_input: 32\n", "", "audio_input"),
        ("audio_input_cached", "cached_audio_input", "cached_audio_input"),
        ('"openai@gpt-realtime-2.1"', '"gpt-realtime-2.1"', "gpt-realtime-2.1"),
        ("0.0045", "free", "gpt-transcribe"),
        ('"openai@gpt-transcribe"', '"gpt-transcribe"', "gpt-transcribe"),
        ("caption_prices:", "captions_prices:", "captions_prices"),
        ("0.034", "free", "gpt-realtime-translate"),
        ("0.034", "-1", "gpt-realtime-translate"),
        ("0.034", "", "gpt-realtime-translate"),
        ('"openai@gpt-realtime-translate"', '"gpt-realtime-translate"', "gpt-realtime-translate"),
        ("translation_prices:", "translations_prices:", "translations_prices"),
        ("  prices:", "  prices: 3\n  old:", "realtime"),
    ],
)
def test_a_bad_price_stops_the_start_and_names_the_field(tmp_path, old, new, field):
    assert old in ONE_MODEL
    with pytest.raises(ValueError, match=field):
        load_router_settings(_config(tmp_path, ONE_MODEL.replace(old, new, 1)))


def test_a_price_of_zero_is_a_price(tmp_path):
    settings = load_router_settings(_config(tmp_path, ONE_MODEL.replace("0.0045", "0").replace("0.034", "0")))
    assert settings.realtime.caption_prices == {"openai@gpt-transcribe": 0.0}
    assert settings.realtime.translation_prices == {"openai@gpt-realtime-translate": 0.0}
