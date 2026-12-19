from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_LIVE_BODY_BYTES = 512 * 1024
# An offer with video lists many codecs and is a few KB. This leaves room for many more.
MAX_SDP_CHARS = 65_536
# OpenAI allows 16,384 tokens of instructions, and 128 messages with 8,192 tokens in all.
MAX_INSTRUCTIONS_CHARS = 20_000
MAX_INPUT_MESSAGES = 128
MAX_INPUT_CHARS = 32_000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LiveUserText(_Strict):
    type: Literal["input_text"]
    text: str = Field(min_length=1)


class LiveAssistantText(_Strict):
    type: Literal["output_text"]
    text: str = Field(min_length=1)


class LiveUserMessage(_Strict):
    type: Literal["message"] = "message"
    role: Literal["user"]
    content: list[LiveUserText] = Field(min_length=1, max_length=1)


class LiveAssistantMessage(_Strict):
    type: Literal["message"] = "message"
    role: Literal["assistant"]
    content: list[LiveAssistantText] = Field(min_length=1, max_length=1)


class LiveStartRequest(_Strict):
    model: str = Field(min_length=1, max_length=200)
    sdp: str = Field(min_length=1, max_length=MAX_SDP_CHARS)
    instructions: str | None = Field(default=None, max_length=MAX_INSTRUCTIONS_CHARS)
    voice: str | None = Field(default=None, min_length=1, max_length=64)
    input: list[
        Annotated[Union[LiveUserMessage, LiveAssistantMessage], Field(discriminator="role")]
    ] = Field(default_factory=list, max_length=MAX_INPUT_MESSAGES)

    @model_validator(mode="after")
    def _input_fits(self) -> LiveStartRequest:
        if sum(len(message.content[0].text) for message in self.input) > MAX_INPUT_CHARS:
            raise ValueError("input is too long")
        return self
