"""What each OpenAI model family can do (ADR 0123).

OpenAI's model list gives no kind, so this table is written by hand. Its sources are the endpoint
tables of the model pages (https://developers.openai.com/api/docs/models/<name>.md) and the guides,
read on 2026-12-25. Add a new family here. Until then, its models are not classified: do not guess
from a name.
"""

from __future__ import annotations

import re

from src.domain.decision_model import DECISION_SHELF_KEY
from src.domain.model_shelf import (
    EMBEDDINGS_SHELF_KEY,
    IMAGE_SHELF_KEY,
    LIVE_SHELF_KEY,
    REALTIME_SHELF_KEY,
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    REALTIME_TRANSLATION_SHELF_KEY,
    SPEECH_SHELF_KEY,
    SPEECH_TRANSCRIPTION_SHELF_KEY,
)

# The text shelf has no flag in a model document (ADR 0121).
TEXT_SHELF_KEY = "textShelf"

# (features, family names). A family with no feature is a known kind that no feature uses.
_TABLE: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (TEXT_SHELF_KEY,),
        """
        gpt-6.3-astra gpt-6.2-astra gpt-6.2-sol gpt-6.2-cyber gpt-6.1-sol gpt-6.1-terra
        gpt-6-astra gpt-6-sol gpt-6-cyber
        gpt-5.6-sol gpt-5.6-terra gpt-5.6-luna gpt-5.6-cyber gpt-5.5 gpt-5.5-pro
        gpt-5.4 gpt-5.4-pro gpt-5.4-mini gpt-5.4-nano gpt-5.3-codex gpt-5.3-chat-latest
        gpt-5.2 gpt-5.2-pro gpt-5.2-codex gpt-5.2-chat-latest
        gpt-5.1 gpt-5.1-codex gpt-5.1-codex-max gpt-5.1-codex-mini gpt-5.1-chat-latest
        gpt-5 gpt-5-pro gpt-5-mini gpt-5-nano gpt-5-codex gpt-5-chat-latest gpt-5-search-api
        gpt-daybreak-red-latest gpt-daybreak-blue-latest chat-latest chatgpt-4o-latest
        gpt-oss-120b gpt-oss-20b
        gpt-4.5-preview gpt-4.1 gpt-4.1-mini gpt-4.1-nano
        gpt-4o gpt-4o-mini gpt-4o-search-preview gpt-4o-mini-search-preview
        gpt-4 gpt-4-turbo gpt-4-turbo-preview gpt-4-0125-preview gpt-4-1106-preview gpt-3.5-turbo
        o1 o1-pro o1-mini o1-preview o3 o3-pro o3-mini o3-deep-research o4-mini o4-mini-deep-research
        codex-mini-latest computer-use-preview
        """,
    ),
    # The only model of OpenAI's Decisions API. The router cannot send that call to OpenAI yet.
    ((TEXT_SHELF_KEY, DECISION_SHELF_KEY), "gpt-6-luna"),
    (
        (IMAGE_SHELF_KEY,),
        """
        gpt-image-2.6-sunburst gpt-image-2.6-flare gpt-image-2.5-sunburst gpt-image-2.5-flare
        gpt-image-2 gpt-image-1.5 gpt-image-1 gpt-image-1-mini chatgpt-image-latest dall-e-3 dall-e-2
        """,
    ),
    ((EMBEDDINGS_SHELF_KEY,), "text-embedding-3-large text-embedding-3-small text-embedding-ada-002"),
    ((SPEECH_SHELF_KEY,), "gpt-4o-mini-tts tts-1 tts-1-hd"),
    # The pages of gpt-4o-transcribe and gpt-4o-mini-transcribe say that they have no realtime
    # transcription session, although their tables name the Realtime endpoint.
    (
        (SPEECH_TRANSCRIPTION_SHELF_KEY,),
        "gpt-4o-transcribe gpt-4o-mini-transcribe gpt-4o-transcribe-diarize whisper-1",
    ),
    ((SPEECH_TRANSCRIPTION_SHELF_KEY, REALTIME_TRANSCRIPTION_SHELF_KEY), "gpt-transcribe"),
    ((REALTIME_TRANSCRIPTION_SHELF_KEY,), "gpt-live-transcribe gpt-realtime-whisper"),
    (
        (REALTIME_SHELF_KEY,),
        """
        gpt-realtime-2.1 gpt-realtime-2.1-mini gpt-realtime-2 gpt-realtime-1.5 gpt-realtime
        gpt-realtime-mini gpt-4o-realtime-preview gpt-4o-mini-realtime-preview
        """,
    ),
    ((LIVE_SHELF_KEY,), "gpt-live-1.2 gpt-live-1.1 gpt-live-1"),
    ((REALTIME_TRANSLATION_SHELF_KEY,), "gpt-realtime-translate"),
    # Sound in and out through Chat Completions, moderation, video, and the old completions endpoint.
    (
        (),
        """
        gpt-audio-1.5 gpt-audio gpt-audio-mini gpt-4o-audio-preview gpt-4o-mini-audio-preview
        omni-moderation omni-moderation-latest omni-moderation-csam-latest
        text-moderation-latest text-moderation-stable text-moderation-007
        sora-2 sora-2-pro gpt-3.5-turbo-instruct babbage-002 davinci-002
        """,
    ),
)
_FAMILIES = {name: features for features, names in _TABLE for name in names.split()}

# A snapshot: gpt-5.5-2026-04-23, or the older form gpt-4-0613.
_SNAPSHOT_DATE = re.compile(r"-(?:\d{4}-\d{2}-\d{2}|\d{4})$")


def openai_model_features(upstream_id: str) -> tuple[str, ...] | None:
    """The features of this OpenAI model, or None when the table does not have its family."""
    if upstream_id in _FAMILIES:
        return _FAMILIES[upstream_id]
    return _FAMILIES.get(_SNAPSHOT_DATE.sub("", upstream_id))
