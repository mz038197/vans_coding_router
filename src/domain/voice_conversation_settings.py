"""What the program may send to OpenAI in a Voice Conversation (ADR 0118).

An allowlist: the router refuses each event, field and type that is not in this file. OpenAI still
checks the values that cost nothing, such as the name of a voice.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Collection, NamedTuple

from src.domain.voice_conversation import (
    CAPTION_MODEL,
    MAX_CONVERSATION_TOKENS,
    MAX_OUTPUT_TOKENS,
    opening_session_update,
)

SETTING_REFUSED = "voice_conversation_setting_refused"
MESSAGE_UNREADABLE = "voice_conversation_message_unreadable"

# A name from the program goes into the error. It can have any length.
_LONGEST_PARAM = 200


class ClientEventRefused(Exception):
    """OpenAI does not get this event. The conversation goes on."""

    def __init__(self, reason: str, *, param: str | None = None, code: str = SETTING_REFUSED) -> None:
        super().__init__(reason)
        self._reason = reason
        self._param = param[:_LONGEST_PARAM] if param else None
        self._code = code
        self.client_event_id: str | None = None

    def as_event(self) -> dict[str, Any]:
        """The `error` event of OpenAI Realtime. The inner `event_id` is the one of the refused event."""
        subject = f"{self._param}：" if self._param else ""
        return {
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "code": self._code,
                "message": f"{subject}{self._reason}。這個事件沒有送出，對話會繼續",
                "param": self._param,
                "event_id": self.client_event_id,
            },
        }


class CheckedEvent(NamedTuple):
    kind: str
    event_id: str | None
    # What OpenAI gets.
    text: str

    def with_event_id(self, event_id: str) -> CheckedEvent:
        return self._replace(event_id=event_id, text=_as_text({**json.loads(self.text), "event_id": event_id}))


def _as_text(event: dict[str, Any]) -> str:
    return json.dumps(event, separators=(",", ":"), allow_nan=False)


def check_client_event(text: str | None, model_names: Collection[str]) -> CheckedEvent:
    """The event to send to OpenAI, with the limits of the router. None is a binary message.

    `model_names` are the names of the model in use. The result is written again from the checked
    values, so OpenAI cannot read the text in another way than the router did.
    """
    event = _read(text)
    event_id = event.get("event_id")
    event_id = event_id if isinstance(event_id, str) else None
    try:
        checked = _checked_event(event, model_names)
        return CheckedEvent(checked["type"], event_id, _as_text(checked))
    except ClientEventRefused as refused:
        refused.client_event_id = event_id
        raise
    except (ValueError, RecursionError) as exc:
        # A number that is too large for JSON, or too many levels.
        raise _unreadable("訊息不是正確的 JSON") from exc


def _unreadable(reason: str) -> ClientEventRefused:
    return ClientEventRefused(reason, code=MESSAGE_UNREADABLE)


def _read(text: str | None) -> dict[str, Any]:
    if text is None:
        raise _unreadable("不能送二進位訊息，請把事件寫成 JSON 文字，聲音用 base64 放在 input_audio_buffer.append")
    try:
        event = json.loads(text, parse_constant=_refuse_constant)
    except (ValueError, RecursionError) as exc:
        raise _unreadable("訊息不是正確的 JSON") from exc
    if not isinstance(event, dict):
        raise _unreadable("訊息必須是一個 JSON 物件")
    return event


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


# A check gets a value and its path. It returns the value for OpenAI, or raises ClientEventRefused.
_Check = Callable[[Any, str], Any]


def _anything(value: Any, _path: str) -> Any:
    return value


def _plain(value: Any, path: str) -> Any:
    """A text, a number, true, false or null: nothing can hide in it."""
    if isinstance(value, (dict, list)):
        raise ClientEventRefused("這個欄位不能放物件或陣列", param=path)
    return value


def _refused(reason: str) -> _Check:
    """Only null is allowed: it sets nothing."""

    def check(value: Any, path: str) -> None:
        if value is not None:
            raise ClientEventRefused(reason, param=path)

    return check


def _one_of(allowed: tuple[Any, ...], reason: str) -> _Check:
    def check(value: Any, path: str) -> Any:
        if value not in allowed:
            raise ClientEventRefused(reason, param=path)
        return value

    return check


def _object(fields: dict[str, _Check]) -> _Check:
    def check(value: Any, path: str) -> Any:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ClientEventRefused("這個欄位必須是物件", param=path)
        return _checked_fields(value, fields, path)

    return check


def _list(item: _Check) -> _Check:
    def check(value: Any, path: str) -> Any:
        if value is None:
            return None
        if not isinstance(value, list):
            raise ClientEventRefused("這個欄位必須是陣列", param=path)
        return [item(entry, f"{path}[{index}]") for index, entry in enumerate(value)]

    return check


def _plain_or(other: _Check) -> _Check:
    def check(value: Any, path: str) -> Any:
        return other(value, path) if isinstance(value, dict) else _plain(value, path)

    return check


def _by_type(kinds: dict[str, dict[str, _Check]], reason: str) -> _Check:
    """An object whose `type` decides its fields. A missing type is refused too."""

    def check(value: Any, path: str) -> Any:
        kind = value.get("type") if isinstance(value, dict) else None
        if not isinstance(kind, str) or kind not in kinds:
            raise ClientEventRefused(reason, param=f"{path}.type" if path else "type")
        return _checked_fields(value, {"type": _plain, **kinds[kind]}, path)

    return check


def _checked_fields(value: dict[str, Any], fields: dict[str, _Check], path: str) -> dict[str, Any]:
    checked = {}
    for name, entry in value.items():
        entry_path = f"{path}.{name}" if path else name
        if name not in fields:
            raise ClientEventRefused("語音對話不能用這個欄位", param=entry_path)
        checked[name] = fields[name](entry, entry_path)
    return checked


def _plain_fields(*names: str) -> dict[str, _Check]:
    return dict.fromkeys(names, _plain)


def _at_most(limit: int, value: Any, path: str, *, no_limit: tuple[Any, ...]) -> int:
    """A smaller number stays. A larger one, and a value that means no limit, become the limit."""
    if value in no_limit:
        return limit
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ClientEventRefused("這個欄位必須是 0 以上的整數", param=path)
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
    checked = _object(
        {
            "type": _one_of(("retention_ratio",), "只能用 retention_ratio"),
            "retention_ratio": _plain,
            "token_limits": _object({"post_instructions": _conversation_limit}),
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
    checked = _object(
        {
            "model": _anything,
            "languages": _list(_plain),
            "keywords": _list(_plain),
            "prompt": _plain,
            "language": _plain,
            "delay": _plain,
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


_function_tool = _by_type(
    {"function": {**_plain_fields("name", "description"), "parameters": _anything}},
    "只能用 function 工具",
)
_tool_choice = _plain_or(_by_type({"function": _plain_fields("name")}, "只能指定 function 工具"))
_audio_format = _object(_plain_fields("type", "rate"))
_voice = _plain_or(_object(_plain_fields("id")))
_turn_detection = _object(
    {
        **_plain_fields(
            "type",
            "threshold",
            "prefix_padding_ms",
            "silence_duration_ms",
            "eagerness",
            "create_response",
            "interrupt_response",
        ),
        "idle_timeout_ms": _refused("不能讓 AI 在沒人說話時自己開口"),
    }
)
# More effort than OpenAI's default can cost more.
_reasoning = _object({"effort": _one_of((None, "minimal", "low"), "只能用 minimal 或 low")})

_SETTINGS: dict[str, _Check] = {
    "instructions": _plain,
    "output_modalities": _list(_plain),
    "max_output_tokens": _output_limit,
    "tools": _list(_function_tool),
    "tool_choice": _tool_choice,
    "parallel_tool_calls": _plain,
    "reasoning": _reasoning,
    "prompt": _refused("不能用存在 OpenAI 的 prompt，請把內容寫在 instructions"),
    "tracing": _refused("不能打開 tracing"),
}
_SESSION: dict[str, _Check] = {
    **_SETTINGS,
    "type": _one_of(("realtime",), "語音對話只能用 realtime"),
    "truncation": _truncation,
    "include": _list(_plain),
    "audio": _object(
        {
            "input": _object(
                {
                    "format": _audio_format,
                    "noise_reduction": _object(_plain_fields("type", "strength")),
                    "transcription": _captions,
                    "turn_detection": _turn_detection,
                }
            ),
            "output": _object({"format": _audio_format, "voice": _voice, "speed": _plain}),
        }
    ),
}


def _no_input(value: Any, path: str) -> Any:
    """OpenAI does not say that the limit of 8000 holds for this input. An empty one costs nothing."""
    if value:
        raise ClientEventRefused("不能自己指定一次回答的內容，請用 conversation.item.create 加進對話", param=path)
    return value


_RESPONSE: dict[str, _Check] = {
    **_SETTINGS,
    "audio": _object({"output": _object({"format": _audio_format, "voice": _voice})}),
    "conversation": _plain,
    "input": _no_input,
    "metadata": _anything,
}

_ITEM = _plain_fields("id", "object", "status")
_content_part = _by_type(
    {
        "input_text": _plain_fields("text"),
        "input_audio": _plain_fields("audio", "transcript"),
        "output_text": _plain_fields("text"),
        "output_audio": _plain_fields("audio", "transcript"),
    },
    "對話只能放文字和聲音，不能放圖片",
)
_item = _by_type(
    {
        "message": {**_ITEM, "role": _plain, "content": _list(_content_part)},
        "function_call": {**_ITEM, **_plain_fields("name", "arguments", "call_id")},
        "function_call_output": {**_ITEM, **_plain_fields("call_id", "output")},
    },
    "只能加入 message、function_call 或 function_call_output",
)

_EVENTS: dict[str, dict[str, _Check]] = {
    "session.update": {"session": _object(_SESSION)},
    "response.create": {"response": _object(_RESPONSE)},
    "response.cancel": _plain_fields("response_id"),
    "conversation.item.create": {"item": _item, "previous_item_id": _plain},
    "conversation.item.retrieve": _plain_fields("item_id"),
    "conversation.item.truncate": _plain_fields("item_id", "content_index", "audio_end_ms"),
    "conversation.item.delete": _plain_fields("item_id"),
    "input_audio_buffer.append": _plain_fields("audio"),
    "input_audio_buffer.commit": {},
    "input_audio_buffer.clear": {},
    "output_audio_buffer.clear": {},
}
_event = _by_type(
    {kind: {"event_id": _plain, **fields} for kind, fields in _EVENTS.items()},
    "語音對話不能用這種事件",
)


def _checked_event(event: dict[str, Any], model_names: Collection[str]) -> dict[str, Any]:
    for holder in ("session", "response"):
        settings = event.get(holder)
        if isinstance(settings, dict) and "model" in settings:
            event = {**event, holder: _without_model(settings, f"{holder}.model", model_names)}
    return _event(event, "")


def _without_model(settings: dict[str, Any], path: str, model_names: Collection[str]) -> dict[str, Any]:
    """The name of the model in use changes nothing, so OpenAI does not need it."""
    model = settings["model"]
    if model is not None and (not isinstance(model, str) or model not in model_names):
        raise ClientEventRefused("對話開始後不能換模型。要用別的模型，請重新連線", param=path)
    return {name: value for name, value in settings.items() if name != "model"}
