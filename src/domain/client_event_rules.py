"""An allowlist for the events that a program sends to OpenAI through the router.

A Voice Conversation (ADR 0118) and a Realtime Translation (ADR 0120) each give their own `ClientEventRules`.
The router refuses each event, field and type that the rules do not name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple

# A name from the program goes into the error. It can have any length.
_LONGEST_PARAM = 200


class ClientEventRefused(Exception):
    """OpenAI does not get this event. The session goes on."""

    def __init__(self, error_event: dict[str, Any]) -> None:
        super().__init__(error_event["error"]["message"])
        self._error_event = error_event

    def as_event(self) -> dict[str, Any]:
        """The `error` event of OpenAI Realtime. The inner `event_id` is the one of the refused event."""
        return self._error_event


class CheckedEvent(NamedTuple):
    # What OpenAI gets.
    event: dict[str, Any]
    text: str

    @property
    def kind(self) -> str:
        return self.event["type"]

    @property
    def event_id(self) -> str | None:
        return _text_or_none(self.event.get("event_id"))

    def with_event_id(self, event_id: str) -> CheckedEvent:
        return _checked({**self.event, "event_id": event_id})


class Refusal(Exception):
    """A check raises it. `ClientEventRules` makes the error of the feature from it."""

    def __init__(self, reason: str, *, param: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.param = param[:_LONGEST_PARAM] if param else None


class _NotAllowed(Refusal):
    """The feature does not have this event or field. Its name goes before the reason."""


class _Unreadable(Refusal):
    """The message is not an event at all."""


# A check gets a value and its path. It returns the value for OpenAI, or raises Refusal.
Check = Callable[[Any, str], Any]


@dataclass(frozen=True)
class ClientEventRules:
    """The events of one feature, and the words and codes of its errors."""

    feature: str
    # The end of each error: what the refusal does not stop.
    goes_on: str
    refused_code: str
    unreadable_code: str
    # The event that takes sound. A program that sends binary messages needs its name.
    sound_event: str
    # The fields of each event, without `type` and `event_id`.
    events: dict[str, dict[str, Check]]

    def check(
        self, text: str | None, prepare: Callable[[dict[str, Any]], dict[str, Any]] = lambda event: event
    ) -> CheckedEvent:
        """The event to send to OpenAI, or ClientEventRefused. None is a binary message.

        `prepare` can change the event before the check, and can raise Refusal. The result is written
        again from the checked values, so OpenAI cannot read the text in another way than the router did.
        """
        event_id = None
        try:
            event = self._read(text)
            event_id = _text_or_none(event.get("event_id"))
            return _checked(self._checked_event(prepare(event)))
        except Refusal as refusal:
            raise ClientEventRefused(self._error_event(refusal, event_id)) from refusal
        except (ValueError, RecursionError) as exc:
            # Not JSON, a number that is too large for JSON, or too many levels.
            raise ClientEventRefused(self._error_event(_Unreadable("訊息不是正確的 JSON"), event_id)) from exc

    def _read(self, text: str | None) -> dict[str, Any]:
        if text is None:
            raise _Unreadable(f"不能送二進位訊息，請把事件寫成 JSON 文字，聲音用 base64 放在 {self.sound_event}")
        event = json.loads(text, parse_constant=_refuse_constant)
        if not isinstance(event, dict):
            raise _Unreadable("訊息必須是一個 JSON 物件")
        return event

    def _checked_event(self, event: dict[str, Any]) -> dict[str, Any]:
        kind = event.get("type")
        if not isinstance(kind, str) or kind not in self.events:
            raise _NotAllowed("不能用這種事件", param="type")
        return _checked_fields(event, {"type": plain, "event_id": plain, **self.events[kind]}, "")

    def _error_event(self, refusal: Refusal, event_id: str | None) -> dict[str, Any]:
        subject = f"{refusal.param}：" if refusal.param else ""
        feature = self.feature if isinstance(refusal, _NotAllowed) else ""
        return {
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "code": self.unreadable_code if isinstance(refusal, _Unreadable) else self.refused_code,
                "message": f"{subject}{feature}{refusal.reason}。這個事件沒有送出，{self.goes_on}",
                "param": refusal.param,
                "event_id": event_id,
            },
        }


def _checked(event: dict[str, Any]) -> CheckedEvent:
    return CheckedEvent(event, json.dumps(event, separators=(",", ":"), allow_nan=False))


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


# The checks that the rules are made of.


def anything(value: Any, _path: str) -> Any:
    return value


def plain(value: Any, path: str) -> Any:
    """A text, a number, true, false or null: nothing can hide in it."""
    if isinstance(value, (dict, list)):
        raise Refusal("這個欄位不能放物件或陣列", param=path)
    return value


def plain_fields(*names: str) -> dict[str, Check]:
    return dict.fromkeys(names, plain)


def refused(reason: str) -> Check:
    """Only null is allowed: it sets nothing."""

    def check(value: Any, path: str) -> None:
        if value is not None:
            raise Refusal(reason, param=path)

    return check


def one_of(allowed: tuple[Any, ...], reason: str) -> Check:
    def check(value: Any, path: str) -> Any:
        if value not in allowed:
            raise Refusal(reason, param=path)
        return value

    return check


def object_with(fields: dict[str, Check], *, or_null: bool = True) -> Check:
    def check(value: Any, path: str) -> Any:
        if value is None and or_null:
            return None
        if not isinstance(value, dict):
            raise Refusal("這個欄位必須是物件", param=path)
        return _checked_fields(value, fields, path)

    return check


def list_of(item: Check) -> Check:
    def check(value: Any, path: str) -> Any:
        if value is None:
            return None
        if not isinstance(value, list):
            raise Refusal("這個欄位必須是陣列", param=path)
        return [item(entry, f"{path}[{index}]") for index, entry in enumerate(value)]

    return check


def plain_or(other: Check) -> Check:
    def check(value: Any, path: str) -> Any:
        return other(value, path) if isinstance(value, dict) else plain(value, path)

    return check


def by_type(kinds: dict[str, dict[str, Check]], reason: str) -> Check:
    """An object whose `type` decides its fields. A missing type is refused too."""

    def check(value: Any, path: str) -> Any:
        kind = value.get("type") if isinstance(value, dict) else None
        if not isinstance(kind, str) or kind not in kinds:
            raise Refusal(reason, param=f"{path}.type")
        return _checked_fields(value, {"type": plain, **kinds[kind]}, path)

    return check


def _checked_fields(value: dict[str, Any], fields: dict[str, Check], path: str) -> dict[str, Any]:
    checked = {}
    for name, entry in value.items():
        entry_path = f"{path}.{name}" if path else name
        if name not in fields:
            raise _NotAllowed("不能用這個欄位", param=entry_path)
        checked[name] = fields[name](entry, entry_path)
    return checked
