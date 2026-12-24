"""The words of one Voice Conversation, for its Prompt Log (ADR 0118): the text of both sides, never the sound."""

from __future__ import annotations

import json
import logging
from typing import Any

SPOKEN_WITHOUT_CAPTIONS = "（語音，沒有開字幕）"
# A function call and its result tell what the program did. They are not words of the conversation.
_MAX_FUNCTION_CHARS = 200

_logger = logging.getLogger(__name__)


class _Turn:
    """One conversation item. A part is its text, or None for speech of the person that has no text."""

    def __init__(self, role: str) -> None:
        self.role = role
        self.parts: dict[int, str | None] = {}

    def write(self, index: int, text: str) -> None:
        if not isinstance(index, int) or not isinstance(text, str):
            raise TypeError
        self.parts[index] = text

    def add(self, index: int, delta: str) -> None:
        self.write(index, (self.parts.get(index) or "") + delta)

    def fill(self, index: int, text: str) -> None:
        """An interrupted answer can end with less text than already came. Keep the longer one."""
        if len(text) >= len(self.parts.get(index) or ""):
            self.write(index, text)

    def text(self) -> str:
        parts = (self.parts[index] for index in sorted(self.parts))
        return "\n".join(SPOKEN_WITHOUT_CAPTIONS if part is None else part for part in parts if part != "")


class VoiceConversationWords:
    """Collects the turns from the events, in the order of the conversation items.

    A bad event never raises here: the log must not end a conversation.
    """

    def __init__(self) -> None:
        self._turns: dict[str, _Turn] = {}
        self._order: list[str] = []
        # The items that OpenAI placed and did not delete. The others are only in the log.
        self._in_conversation: set[str] = set()
        self._requests = 0
        self._reported = False

    def hear(self, event: dict[str, Any]) -> None:
        """An event of OpenAI."""
        try:
            self._hear(event)
        except Exception as exc:
            self._report(exc)

    def send(self, text: str) -> None:
        """An event of the program that goes to OpenAI.

        OpenAI confirms each new conversation item, but not the `input` of a `response.create`.
        """
        try:
            self._send(json.loads(text))
        except Exception as exc:
            self._report(exc)

    def turns(self) -> list[dict[str, str]]:
        """The turns with words, as messages of a Prompt Log."""
        messages = [
            # A half emoji (a lone surrogate) cannot go into the database.
            {"role": turn.role, "content": turn.text().strip().encode("utf-8", "replace").decode("utf-8")}
            for turn in (self._turns[item_id] for item_id in self._order)
        ]
        return [message for message in messages if message["content"]]

    def _report(self, exc: Exception) -> None:
        if self._reported:
            return
        self._reported = True
        # Only the type: the message of an exception can repeat the event.
        _logger.warning("A Voice Conversation event is not in the Prompt Log: %s", type(exc).__name__)

    def _hear(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind in ("conversation.item.added", "conversation.item.created", "conversation.item.done"):
            item = event["item"]
            if self._read_item(item["id"], item):
                self._place(item["id"], event.get("previous_item_id"))
        elif kind == "input_audio_buffer.committed":
            self._turn(event["item_id"], "user").parts.setdefault(0, None)
            self._place(event["item_id"], event.get("previous_item_id"))
        elif kind == "conversation.item.deleted":
            self._in_conversation.discard(event["item_id"])
        elif kind in ("response.output_item.added", "response.output_item.done"):
            # A response outside the conversation has only these events for its items.
            self._read_item(event["item"]["id"], event["item"])
        elif kind in ("response.output_audio_transcript.delta", "response.output_text.delta"):
            self._turn(event["item_id"], "assistant").add(event["content_index"], event["delta"])
        elif kind == "response.output_audio_transcript.done":
            self._turn(event["item_id"], "assistant").fill(event["content_index"], event["transcript"])
        elif kind == "response.output_text.done":
            self._turn(event["item_id"], "assistant").fill(event["content_index"], event["text"])

    def _send(self, event: Any) -> None:
        if not isinstance(event, dict) or event.get("type") != "response.create":
            return
        response = event.get("response")
        for item in (response.get("input") or []) if isinstance(response, dict) else []:
            self._requests += 1
            self._read_item(f"request {self._requests}", item)

    def _turn(self, item_id: str, role: str) -> _Turn:
        """The turn of this item. A new one goes to the end until OpenAI tells its place."""
        if item_id not in self._turns:
            self._turns[item_id] = _Turn(role)
            self._order.append(item_id)
        return self._turns[item_id]

    def _place(self, item_id: str, previous: str | None) -> None:
        if item_id in self._in_conversation:
            return
        self._order.remove(item_id)
        if previous is None:
            index = 0
        elif previous in self._order:
            index = self._order.index(previous) + 1
        else:
            index = len(self._order)
        # OpenAI does not count these items, but they came before this one.
        while index < len(self._order) and self._order[index] not in self._in_conversation:
            index += 1
        self._order.insert(index, item_id)
        self._in_conversation.add(item_id)

    def _read_item(self, item_id: str, item: dict[str, Any]) -> bool:
        """Take the words of an item. False: this kind of item has none."""
        kind = item.get("type")
        if kind == "message":
            role = item["role"]
            if role not in ("user", "assistant", "system", "developer"):
                return False
            turn = self._turn(item_id, "system" if role == "developer" else role)
            for index, part in enumerate(item.get("content") or []):
                text = part.get("text") or part.get("transcript")
                if text:
                    turn.fill(index, text)
                elif part.get("type") == "input_audio":
                    turn.parts.setdefault(index, None)
        elif kind == "function_call":
            line = f"[呼叫工具 {item.get('name')}] {item.get('arguments') or ''}"
            self._turn(item_id, "assistant").write(0, _short(line))
        elif kind == "function_call_output":
            self._turn(item_id, "tool").write(0, _short(f"[工具結果] {item.get('output') or ''}"))
        else:
            return False
        return True


def _short(line: str) -> str:
    return line if len(line) <= _MAX_FUNCTION_CHARS else line[:_MAX_FUNCTION_CHARS] + "…"
