"""What each model in the Upstream Model Catalog can do (ADR 0123)."""

import pytest

from src.application.upstream_model_classification import classify_model, provider_features

TEXT = "textShelf"
IMAGE = "imageShelf"
EMBEDDINGS = "embeddingsShelf"
SPEECH = "speechShelf"
FILES = "speechTranscriptionShelf"
CAPTIONS = "realtimeTranscriptionShelf"
REALTIME = "realtimeShelf"
LIVE = "liveShelf"
DECISION = "decisionShelf"
TRANSLATION = "realtimeTranslationShelf"

# Model IDs and snapshots that OpenAI's model pages name (https://developers.openai.com/api/docs/models/all,
# 2026-12-25), with the features that the endpoint table of each page gives.
OPENAI_MODELS = {
    (TEXT,): """
        gpt-6.3-astra gpt-6.2-sol gpt-6.2-cyber gpt-6.1-terra gpt-6-luna gpt-6-sol gpt-5.6-terra
        gpt-5.5 gpt-5.5-2026-04-23 gpt-5.5-pro-2026-04-23 gpt-5.4-2026-03-05 gpt-5.4-nano-2026-03-17
        gpt-5.3-codex gpt-5.2-pro-2025-12-11 gpt-5.1-2025-11-13 gpt-5-search-api chat-latest
        gpt-4.1-mini-2025-04-14 gpt-4o-2024-11-20 gpt-4o-mini-2024-07-18 gpt-4-0613 gpt-4-turbo-2024-04-09
        gpt-3.5-turbo-0125 o1-2024-12-17 o3-2025-04-16 o4-mini-2025-04-16 gpt-oss-120b
    """,
    (EMBEDDINGS,): "text-embedding-3-large text-embedding-3-small text-embedding-ada-002",
    (SPEECH,): "tts-1 tts-1-hd gpt-4o-mini-tts gpt-4o-mini-tts-2025-12-15",
    (FILES,): """
        whisper-1 gpt-4o-transcribe gpt-4o-mini-transcribe gpt-4o-mini-transcribe-2025-12-15
        gpt-4o-transcribe-diarize
    """,
    (FILES, CAPTIONS): "gpt-transcribe",
    (CAPTIONS,): "gpt-live-transcribe gpt-realtime-whisper",
    (REALTIME,): """
        gpt-realtime-2.1 gpt-realtime-2.1-mini gpt-realtime-2 gpt-realtime-1.5 gpt-realtime
        gpt-realtime-2025-08-28 gpt-realtime-mini-2025-12-15
    """,
    (LIVE,): "gpt-live-1 gpt-live-1.1 gpt-live-1.2",
    (TRANSLATION,): "gpt-realtime-translate",
    # A known kind that no feature uses. The router cannot send an image call to OpenAI.
    (): """
        gpt-image-2 gpt-image-2-2026-04-21 gpt-image-2.5-flare-2026-09-08 gpt-image-2.6-sunburst
        chatgpt-image-latest dall-e-3 omni-moderation-latest omni-moderation-2024-09-26
        text-moderation-007 gpt-audio-1.5 gpt-audio-2025-08-28 gpt-audio-mini sora-2-pro
        babbage-002 davinci-002 gpt-3.5-turbo-instruct
    """,
}
OPENAI_CASES = [(name, set(features)) for features, names in OPENAI_MODELS.items() for name in names.split()]


@pytest.mark.parametrize(("name", "features"), OPENAI_CASES)
def test_an_openai_model_gets_the_features_of_its_name_family(name, features):
    assert classify_model("openai", None, name, {"id": name}).features == features


# Every Model ID in OpenAI's model list on 2026-12-25 (95 models), with the features that each one must have.
# None: not classified. The -healthcare models have no page in OpenAI's model documentation.
OPENAI_LIST = {
    (CAPTIONS,): """
        gpt-live-transcribe gpt-realtime-whisper
    """,
    (EMBEDDINGS,): """
        text-embedding-3-large text-embedding-3-small text-embedding-ada-002
    """,
    (FILES,): """
        gpt-4o-mini-transcribe gpt-4o-mini-transcribe-2025-03-20 gpt-4o-mini-transcribe-2025-12-15
        gpt-4o-transcribe gpt-4o-transcribe-diarize whisper-1
    """,
    (FILES, CAPTIONS): """
        gpt-transcribe
    """,
    (LIVE,): """
        gpt-live-1 gpt-live-1.1 gpt-live-1.2
    """,
    (REALTIME,): """
        gpt-realtime gpt-realtime-1.5 gpt-realtime-2 gpt-realtime-2.1 gpt-realtime-2.1-mini
        gpt-realtime-2025-08-28 gpt-realtime-mini gpt-realtime-mini-2025-12-15
    """,
    (SPEECH,): """
        gpt-4o-mini-tts gpt-4o-mini-tts-2025-03-20 gpt-4o-mini-tts-2025-12-15 tts-1 tts-1-1106
        tts-1-hd tts-1-hd-1106
    """,
    (TEXT,): """
        chat-latest gpt-4.1 gpt-4.1-2025-04-14 gpt-4.1-mini gpt-4.1-mini-2025-04-14 gpt-4o
        gpt-4o-2024-08-06 gpt-4o-2024-11-20 gpt-4o-mini gpt-4o-mini-2024-07-18 gpt-5-search-api
        gpt-5-search-api-2025-10-14 gpt-5.1 gpt-5.1-2025-11-13 gpt-5.2 gpt-5.2-2025-12-11
        gpt-5.2-pro gpt-5.2-pro-2025-12-11 gpt-5.3-codex gpt-5.4 gpt-5.4-2026-03-05 gpt-5.4-mini
        gpt-5.4-mini-2026-03-17 gpt-5.4-nano gpt-5.4-nano-2026-03-17 gpt-5.4-pro
        gpt-5.4-pro-2026-03-05 gpt-5.5 gpt-5.5-2026-04-23 gpt-5.5-pro gpt-5.5-pro-2026-04-23
        gpt-5.6-luna gpt-5.6-sol gpt-5.6-terra gpt-6-astra gpt-6-luna gpt-6-sol gpt-6.1-sol
        gpt-6.1-terra gpt-6.2-astra gpt-6.2-sol gpt-6.3-astra
    """,
    (TRANSLATION,): """
        gpt-realtime-translate
    """,
    (): """
        gpt-audio gpt-audio-1.5 gpt-audio-2025-08-28 gpt-audio-mini gpt-audio-mini-2025-12-15
        gpt-image-2 gpt-image-2-2026-04-21 gpt-image-2.5-flare gpt-image-2.5-flare-2026-09-08
        gpt-image-2.5-sunburst gpt-image-2.5-sunburst-2026-09-08 gpt-image-2.6-flare
        gpt-image-2.6-sunburst omni-moderation-2024-09-26 omni-moderation-latest
    """,
    None: """
        gpt-6-astra-healthcare gpt-6-luna-healthcare gpt-6.1-sol-healthcare gpt-6.1-terra-healthcare
        gpt-6.2-astra-healthcare gpt-6.2-sol-healthcare gpt-6.3-astra-healthcare
    """,
}
OPENAI_LIST_CASES = [(name, features) for features, names in OPENAI_LIST.items() for name in names.split()]


def test_the_openai_list_of_the_day_is_complete():
    assert len({name for name, _ in OPENAI_LIST_CASES}) == len(OPENAI_LIST_CASES) == 95


@pytest.mark.parametrize(("name", "features"), OPENAI_LIST_CASES)
def test_each_model_of_the_openai_list_has_its_expected_result(name, features):
    found = classify_model("openai", None, name, {"id": name}).features

    assert found == (None if features is None else set(features))


@pytest.mark.parametrize(
    "name",
    ["gpt-7-sol", "gpt-6.4-astra", "gpt-5.5-ultra", "gpt-live-2-transcribe", "gpt-transcribe-2", "whisper-2", "gpt"],
)
def test_an_openai_name_that_is_not_in_the_table_is_not_classified(name):
    assert classify_model("openai", None, name, {"id": name}).features is None


@pytest.mark.parametrize(
    ("capabilities", "features", "types"),
    [
        (["completion", "thinking", "tools", "vision"], {TEXT}, {"thinking", "tools", "vision"}),
        (["completion"], {TEXT}, set()),
        (["decision", "vision"], {DECISION}, {"vision"}),
        (["completion", "decision"], {TEXT, DECISION}, set()),
        (["embedding"], set(), set()),
        (["something-new"], None, set()),
        ([], None, set()),
        (None, None, set()),
        ("completion", None, set()),
    ],
)
def test_an_ollama_cloud_model_gets_its_features_from_capabilities(capabilities, features, types):
    found = classify_model("ollama_cloud", None, "some:model", {"capabilities": capabilities})

    assert (found.features, found.types) == (features, types)


@pytest.mark.parametrize(
    ("capabilities", "types"),
    [
        ({"image_input": {"supported": True}, "thinking": {"supported": True}}, {"vision", "thinking"}),
        ({"image_input": {"supported": True}, "thinking": {"supported": False}}, {"vision"}),
        ({"server_tools": {"supported": True}}, set()),
        (None, set()),
    ],
)
def test_an_anthropic_model_is_chat_only_with_the_types_that_its_list_gives(capabilities, types):
    found = classify_model("anthropic", None, "claude", {"capabilities": capabilities})

    assert (found.features, found.types) == ({TEXT}, types)


@pytest.mark.parametrize(
    ("kind", "feature", "types"),
    [
        ("text", TEXT, {"vision", "thinking", "tools"}),
        ("image", IMAGE, {"image_edit"}),
        ("decisions", DECISION, set()),
        ("embeddings", EMBEDDINGS, set()),
        ("speech", SPEECH, set()),
        ("speech_transcription", FILES, set()),
    ],
)
def test_an_openrouter_model_gets_the_feature_of_its_list(kind, feature, types):
    entry = {
        "architecture": {"input_modalities": ["text", "image"]},
        "supported_parameters": ["reasoning", "tools", "temperature"],
    }

    found = classify_model("openrouter", kind, "a/b", entry)

    assert (found.features, found.types) == ({feature}, types)
    assert classify_model("openrouter", kind, "a/b", {}).types == set()


def test_a_provider_has_only_the_features_that_the_router_can_send():
    assert provider_features("openrouter") == [TEXT, IMAGE, EMBEDDINGS, SPEECH, FILES, DECISION]
    assert provider_features("openai") == [TEXT, EMBEDDINGS, SPEECH, FILES, CAPTIONS, REALTIME, LIVE, TRANSLATION]
    assert provider_features("ollama_cloud") == [TEXT, DECISION]
    assert provider_features("anthropic") == [TEXT]
    assert provider_features("another") == [TEXT]
