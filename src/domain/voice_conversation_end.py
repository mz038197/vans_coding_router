"""When the router ends a Voice Conversation by itself, and what it tells the program then (ADR 0118)."""

from __future__ import annotations

from src.domain.errors import VoiceConversationError

IDLE_SECONDS = 3 * 60
LONGEST_SECONDS = 15 * 60
RECHECK_SECONDS = 15
# A check that takes longer counts as one without an answer.
CHECK_WAIT_SECONDS = 10
# One short failure of the database must not end the conversations of a whole class. After this many
# checks without an answer, the router does not know that the conversation is still allowed, and ends it.
UNANSWERED_CHECKS = 3
# An OpenAI that takes no more data cannot hold up the end for longer than this.
CLOSE_WAIT_SECONDS = 5
# A program that plays while it reads gets the reason of the end after the sound that is already on its
# way. The conversation at OpenAI has ended by then, so this wait costs nothing.
REASON_WAIT_SECONDS = 2 * 60
# A program that keeps up takes its last events in this time. After it, the waiting sound is dropped.
LAST_SOUND_SECONDS = 1

# What the person does, as OpenAI hears it, and the answers of the model.
_ACTIVITY_FROM_OPENAI = frozenset(
    {"input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped", "response.created", "response.done"}
)
# `input_audio_buffer.append` is not here: a forgotten microphone sends silence all the time.
_ACTIVITY_OF_PROGRAM = frozenset({"input_audio_buffer.commit", "conversation.item.create", "response.create"})


def is_activity_from_openai(kind: object) -> bool:
    return isinstance(kind, str) and kind in _ACTIVITY_FROM_OPENAI


def is_activity_of_program(kind: str) -> bool:
    return kind in _ACTIVITY_OF_PROGRAM


class VoiceConversationIdleError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "已經 3 分鐘沒有人說話，所以語音對話自動結束了。要繼續請重新連線",
            status_code=408,
            code="voice_conversation_idle",
        )


class VoiceConversationTooLongError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "一次語音對話最長 15 分鐘，時間到了所以自動結束。要繼續請重新連線",
            status_code=408,
            code="voice_conversation_time_limit",
        )


class VoiceConversationClassEndedError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "這堂課現在沒有進行，所以語音對話結束了", status_code=403, code="voice_conversation_class_ended"
        )


class VoiceConversationKeyInvalidError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "這把 API 金鑰已經失效，所以語音對話結束了。請到 Portal 確認金鑰",
            status_code=401,
            code="voice_conversation_key_invalid",
        )


class VoiceConversationModelRemovedError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "這個模型已經從「語音對話（Realtime）」取消勾選，所以語音對話結束了",
            status_code=403,
            code="voice_conversation_model_removed",
        )


class VoiceConversationReplacedError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "你開始了另一個語音對話，所以這一個結束了。一個人同時只能有一個語音對話",
            status_code=409,
            code="voice_conversation_replaced",
        )


class VoiceConversationCheckFailedError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "router 暫時無法確認金鑰和課堂，所以語音對話結束了。請稍後重新連線",
            status_code=503,
            code="voice_conversation_check_failed",
        )


class VoiceConversationTooSlowError(VoiceConversationError):
    def __init__(self) -> None:
        super().__init__(
            "你的程式收資料太慢，還沒收的聲音累積太多，所以語音對話結束了。請讓程式一邊播放一邊繼續收，再重新連線",
            status_code=408,
            code="voice_conversation_too_slow",
        )
