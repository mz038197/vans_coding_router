"""What the program may send to OpenAI in a Voice Conversation (ADR 0118).

An allowlist: the router refuses each event, field and type that is not in this file. OpenAI still
checks the values that cost nothing, such as the name of a voice.
"""

from __future__ import annotations

from typing import Any, Collection

from src.domain.client_event_rules import (
    Check,
    CheckedEvent,
    ClientEventRules,
    Refusal,
    anything,
    by_type,
    list_of,
    object_with,
    one_of,
    plain,
    plain_fields,
    plain_or,
    refused,
)
from src.domain.voice_conversation import (
    CAPTION_MODEL,
    MAX_CONVERSATION_TOKENS,
    MAX_OUTPUT_TOKENS,
    opening_session_update,
)


def _at_most(limit: int, value: Any, path: str, *, no_limit: tuple[Any, ...]) -> int:
    """A smaller number stays. A larger one, and a value that means no limit, become the limit."""
    if value in no_limit:
        return limit
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Refusal("這個欄位必須是 0 以上的整數", param=path)
    return min(value, limit)


def _output_limit(value: Any, path: str) -> int:
    return _at_most(MAX_OUTPUT_TOKENS, value, path, no_limit=(None, "inf"))


def _conversation_limit(value: Any, path: str) -> int:
    return _at_most(MAX_CONVERSATION_TOKENS, value, path, no_limit=(None,))


def _truncation(value: Any, path: str) -> Any:
    """`auto` and `disabled` have no limit of 8000, so the router's own setting takes their place."""
    router_setting = opening_session_update()["session"]["truncation"]
    if value in (None, "auto", "disabled"):
        return router_setting
    checked = object_with(
        {
            "type": one_of(("retention_ratio",), "只能用 retention_ratio"),
            "retention_ratio": plain,
            "token_limits": object_with({"post_instructions": _conversation_limit}),
        }
    )(value, path)
    if not checked.get("token_limits"):
        checked["token_limits"] = router_setting["token_limits"]
    return checked


def _captions(value: Any, path: str) -> Any:
    """Null turns the captions off. An object turns them on, always with the model of the router.

    An official example can be for another model. `gpt-transcribe` takes its `language` as `languages`,
    and has no `delay`. OpenAI's `session.updated` shows the program what is in use.
    """
    checked = object_with(
        {
            "model": anything,
            "languages": list_of(plain),
            "keywords": list_of(plain),
            "prompt": plain,
            "language": plain,
            "delay": plain,
        }
    )(value, path)
    if checked is None:
        return None
    languages = checked.get("languages") or [checked.get("language")]
    settings = {
        "languages": [language for language in languages if language],
        "keywords": checked.get("keywords"),
        "prompt": checked.get("prompt"),
    }
    return {"model": CAPTION_MODEL, **{name: entry for name, entry in settings.items() if entry}}


_function_tool = by_type(
    {"function": {**plain_fields("name", "description"), "parameters": anything}},
    "只能用 function 工具",
)
_tool_choice = plain_or(by_type({"function": plain_fields("name")}, "只能指定 function 工具"))
_audio_format = object_with(plain_fields("type", "rate"))
_voice = plain_or(object_with(plain_fields("id")))
_turn_detection = object_with(
    {
        **plain_fields(
            "type",
            "threshold",
            "prefix_padding_ms",
            "silence_duration_ms",
            "eagerness",
            "create_response",
            "interrupt_response",
        ),
        "idle_timeout_ms": refused("不能讓 AI 在沒人說話時自己開口"),
    }
)
# More effort than OpenAI's default can cost more.
_reasoning = object_with({"effort": one_of((None, "minimal", "low"), "只能用 minimal 或 low")})

_SETTINGS: dict[str, Check] = {
    "instructions": plain,
    "output_modalities": list_of(plain),
    "max_output_tokens": _output_limit,
    "tools": list_of(_function_tool),
    "tool_choice": _tool_choice,
    "parallel_tool_calls": plain,
    "reasoning": _reasoning,
    "prompt": refused("不能用存在 OpenAI 的 prompt，請把內容寫在 instructions"),
    "tracing": refused("不能打開 tracing"),
}
_SESSION: dict[str, Check] = {
    **_SETTINGS,
    "type": one_of(("realtime",), "語音對話只能用 realtime"),
    "truncation": _truncation,
    "include": list_of(plain),
    "audio": object_with(
        {
            "input": object_with(
                {
                    "format": _audio_format,
                    "noise_reduction": object_with(plain_fields("type", "strength")),
                    "transcription": _captions,
                    "turn_detection": _turn_detection,
                }
            ),
            "output": object_with({"format": _audio_format, "voice": _voice, "speed": plain}),
        }
    ),
}


def _no_input(value: Any, path: str) -> Any:
    """OpenAI does not say that the limit of 8000 holds for this input. An empty one costs nothing."""
    if value:
        raise Refusal("不能自己指定一次回答的內容，請用 conversation.item.create 加進對話", param=path)
    return value


_RESPONSE: dict[str, Check] = {
    **_SETTINGS,
    "audio": object_with({"output": object_with({"format": _audio_format, "voice": _voice})}),
    "conversation": plain,
    "input": _no_input,
    "metadata": anything,
}

_ITEM = plain_fields("id", "object", "status")
_content_part = by_type(
    {
        "input_text": plain_fields("text"),
        "input_audio": plain_fields("audio", "transcript"),
        "output_text": plain_fields("text"),
        "output_audio": plain_fields("audio", "transcript"),
    },
    "對話只能放文字和聲音，不能放圖片",
)
_item = by_type(
    {
        "message": {**_ITEM, "role": plain, "content": list_of(_content_part)},
        "function_call": {**_ITEM, **plain_fields("name", "arguments", "call_id")},
        "function_call_output": {**_ITEM, **plain_fields("call_id", "output")},
    },
    "只能加入 message、function_call 或 function_call_output",
)

_EVENTS: dict[str, dict[str, Check]] = {
    "session.update": {"session": object_with(_SESSION)},
    "response.create": {"response": object_with(_RESPONSE)},
    "response.cancel": plain_fields("response_id"),
    "conversation.item.create": {"item": _item, "previous_item_id": plain},
    "conversation.item.retrieve": plain_fields("item_id"),
    "conversation.item.truncate": plain_fields("item_id", "content_index", "audio_end_ms"),
    "conversation.item.delete": plain_fields("item_id"),
    "input_audio_buffer.append": plain_fields("audio"),
    "input_audio_buffer.commit": {},
    "input_audio_buffer.clear": {},
    "output_audio_buffer.clear": {},
}
_RULES = ClientEventRules(
    feature="語音對話",
    goes_on="對話會繼續",
    refused_code="voice_conversation_setting_refused",
    unreadable_code="voice_conversation_message_unreadable",
    sound_event="input_audio_buffer.append",
    events=_EVENTS,
)


def check_client_event(text: str | None, model_names: Collection[str]) -> CheckedEvent:
    """The event to send to OpenAI, with the limits of the router, or ClientEventRefused.

    None is a binary message. `model_names` are the names of the model in use.
    """

    def without_models(event: dict[str, Any]) -> dict[str, Any]:
        for holder in ("session", "response"):
            settings = event.get(holder)
            if isinstance(settings, dict) and "model" in settings:
                event = {**event, holder: _without_model(settings, f"{holder}.model", model_names)}
        return event

    return _RULES.check(text, without_models)


def _without_model(settings: dict[str, Any], path: str, model_names: Collection[str]) -> dict[str, Any]:
    """The name of the model in use changes nothing, so OpenAI does not need it."""
    model = settings["model"]
    if model is not None and (not isinstance(model, str) or model not in model_names):
        raise Refusal("對話開始後不能換模型。要用別的模型，請重新連線", param=path)
    return {name: value for name, value in settings.items() if name != "model"}
