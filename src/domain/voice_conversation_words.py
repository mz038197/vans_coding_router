"""The words of one Voice Conversation, for its Prompt Log (ADR 0118): the text of both sides, never the sound."""

from __future__ import annotations

from typing import Any

from src.domain.session_words import SessionWords, messages_with_words

SPOKEN_WITHOUT_CAPTIONS = "（語音，沒有開字幕）"
# A function call and its result tell what the program did. They are not words of the conversation.
_MAX_FUNCTION_CHARS = 200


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


class VoiceConversationWords(SessionWords):
    """Collects the turns from the events, in the order of the conversation items.

    OpenAI confirms each item that the program adds, and the router refuses the `input` of a
    `response.create`, so the events of the program hold no other words.
    """

    feature = "Voice Conversation"

    def __init__(self) -> None:
        super().__init__()
        self._turns: dict[str, _Turn] = {}
        self._order: list[str] = []
        # The items that OpenAI placed and did not delete. The others are only in the log.
        self._in_conversation: set[str] = set()

    def turns(self) -> list[dict[str, str]]:
        """The turns with words, as messages of a Prompt Log."""
        turns = [self._turns[item_id] for item_id in self._order]
        return messages_with_words([(turn.role, turn.text()) for turn in turns])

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
        elif kind == "conversation.item.input_audio_transcription.completed":
            # A caption without words tells nothing, so the stand-in stays.
            if event["transcript"].strip():
                self._turn(event["item_id"], "user").fill(event["content_index"], event["transcript"])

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
