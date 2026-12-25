"""When the router ends a Realtime Translation by itself, and what it tells the program then (ADR 0120)."""

from __future__ import annotations

from typing import Any

from src.domain.errors import RealtimeTranslationError
from src.domain.realtime_translation_usage import SOUND_BYTES_PER_SECOND
from src.domain.relayed_session_end import LONGEST_SECONDS, EndReasons

# OpenAI bills the length of the sound, and a program can send recorded sound faster than a person speaks.
MOST_SOUND_BYTES = LONGEST_SECONDS * SOUND_BYTES_PER_SECOND


def is_new_translated_text(event: dict[str, Any]) -> bool:
    """The only sign of use: a forgotten microphone sends silence all the time."""
    text = event.get("delta")
    return event.get("type") == "session.output_transcript.delta" and isinstance(text, str) and bool(text.strip())


class RealtimeTranslationIdleError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "已經 3 分鐘沒有新的譯文，所以即時口譯自動結束了。要繼續請重新連線",
            status_code=408,
            code="realtime_translation_idle",
        )


class RealtimeTranslationTooLongError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "一次即時口譯最長 15 分鐘，時間到了所以自動結束。要繼續請重新連線",
            status_code=408,
            code="realtime_translation_time_limit",
        )


class RealtimeTranslationTooMuchSoundError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "一次即時口譯最多 15 分鐘的聲音（安靜的時間也算），已經到了所以自動結束。要繼續請重新連線",
            status_code=408,
            code="realtime_translation_sound_limit",
        )


class RealtimeTranslationClassEndedError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "這堂課現在沒有進行，所以即時口譯結束了",
            status_code=403,
            code="realtime_translation_class_ended",
        )


class RealtimeTranslationKeyInvalidError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "這把 API 金鑰已經失效，所以即時口譯結束了。請到 Portal 確認金鑰",
            status_code=401,
            code="realtime_translation_key_invalid",
        )


class RealtimeTranslationModelRemovedError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "這個模型已經從「即時口譯」取消勾選，所以即時口譯結束了",
            status_code=403,
            code="realtime_translation_model_removed",
        )


class RealtimeTranslationReplacedError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "你開始了另一個即時口譯，所以這一個結束了。一個人同時只能有一個即時口譯",
            status_code=409,
            code="realtime_translation_replaced",
        )


class RealtimeTranslationCheckFailedError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "router 暫時無法確認金鑰和課堂，所以即時口譯結束了。請稍後重新連線",
            status_code=503,
            code="realtime_translation_check_failed",
        )


class RealtimeTranslationTooSlowError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "你的程式收資料太慢，還沒收的聲音累積太多，所以即時口譯結束了。請讓程式一邊播放一邊繼續收，再重新連線",
            status_code=408,
            code="realtime_translation_too_slow",
        )


END_REASONS = EndReasons(
    idle=RealtimeTranslationIdleError,
    too_long=RealtimeTranslationTooLongError,
    too_slow=RealtimeTranslationTooSlowError,
    replaced=RealtimeTranslationReplacedError,
    check_failed=RealtimeTranslationCheckFailedError,
    class_ended=RealtimeTranslationClassEndedError,
    key_invalid=RealtimeTranslationKeyInvalidError,
    model_removed=RealtimeTranslationModelRemovedError,
)
