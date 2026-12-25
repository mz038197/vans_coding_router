from __future__ import annotations

import json
import math
import re
from typing import Any

from src.domain.classroom_model_choice import AUTOMATIC_MODELS, PICKED_MODELS

_UPSTREAM_AUTH_MESSAGE = (
    "Upstream provider authentication failed. Contact your teacher or administrator."
)
_MAX_UPSTREAM_ERROR_CHARS = 2000
_HTTP_STATUS_PREFIX = re.compile(r"HTTP \d{3}: ")


def extract_upstream_error_text(body: Any) -> str | None:
    """Pull a human-readable message from an upstream error body.

    Providers differ: OpenAI-style ``{"error": {"message": "..."}}``,
    Ollama-style ``{"error": "..."}``, raw JSON strings, or plain text.
    OpenRouter also wraps a provider's own body as ``"HTTP 400: {...}"``,
    and validation failures arrive as a list of located messages.
    """
    if body is None:
        return None

    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")

    if isinstance(body, str):
        text = body.strip()
        if not text:
            return None
        wrapped = _HTTP_STATUS_PREFIX.match(text)
        candidate = text[wrapped.end():] if wrapped else text
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            return text[:_MAX_UPSTREAM_ERROR_CHARS]
        if not isinstance(parsed, (dict, list)):
            return text[:_MAX_UPSTREAM_ERROR_CHARS]
        return extract_upstream_error_text(parsed) or text[:_MAX_UPSTREAM_ERROR_CHARS]

    if isinstance(body, list):
        lines = [line for line in (_located_message(item) for item in body) if line]
        return "; ".join(lines)[:_MAX_UPSTREAM_ERROR_CHARS] if lines else None

    if isinstance(body, dict):
        error_obj = body.get("error")
        if isinstance(error_obj, str) and error_obj.strip():
            return extract_upstream_error_text(error_obj)
        if isinstance(error_obj, dict):
            message = error_obj.get("message")
            if isinstance(message, str) and message.strip():
                return extract_upstream_error_text(message)
            nested = error_obj.get("error")
            if isinstance(nested, str) and nested.strip():
                return extract_upstream_error_text(nested)
        detail = body.get("detail")
        if isinstance(detail, (str, dict, list)) and detail:
            return extract_upstream_error_text(detail)
        message = body.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()[:_MAX_UPSTREAM_ERROR_CHARS]
        return None

    text = str(body).strip()
    return text[:_MAX_UPSTREAM_ERROR_CHARS] if text else None


def _located_message(item: Any) -> str | None:
    if not isinstance(item, dict):
        return extract_upstream_error_text(item)
    message = item.get("msg") or item.get("message")
    if not isinstance(message, str) or not message.strip():
        return None
    location = item.get("loc") or item.get("path")
    if isinstance(location, list) and location:
        return f"{'.'.join(str(part) for part in location)}: {message.strip()}"
    return message.strip()


class AppError(Exception):
    """跨層共用的應用錯誤基底類型。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        code: str = "APP_ERROR",
        details: Any | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details


class AuthenticationError(AppError):
    def __init__(self, message: str = "無效的 API 金鑰", *, code: str = "AUTH_INVALID_API_KEY"):
        super().__init__(
            message=message,
            status_code=401,
            code=code,
        )


class ApiKeyExpiredError(AppError):
    def __init__(self, message: str = "API 金鑰已過期，請至 Portal 重新取得邀請碼"):
        super().__init__(
            message=message,
            status_code=401,
            code="api_key_expired",
        )


class ApiKeyNotStartedError(AppError):
    def __init__(self, message: str = "課堂尚未開始，請在開始時間後再使用"):
        super().__init__(
            message=message,
            status_code=403,
            code="api_key_not_started",
        )


class WrongCredentialTypeError(AppError):
    def __init__(
        self,
        message: str = (
            "請使用 Vans Coding Router 的 vcr_sk_ API 金鑰。"
            "在 VS Code 執行 Chat: Manage Language Models → VSRouter → Update API Key"
        ),
    ):
        super().__init__(
            message=message,
            status_code=401,
            code="wrong_credential_type",
        )


class UnresolvedApiKeyPlaceholderError(AppError):
    def __init__(
        self,
        message: str = (
            "VS Code 未解析 API 金鑰（收到 ${apiKey} 占位符）。"
            "請到 Chat: Manage Language Models → VSRouter → Update API Key 重新設定，"
            "然后 Developer: Reload Window"
        ),
    ):
        super().__init__(
            message=message,
            status_code=401,
            code="unresolved_api_key_placeholder",
        )


class UpstreamServiceError(AppError):
    def __init__(self, *, status_code: int, backend: str, body: Any):
        super().__init__(
            message="Upstream provider error",
            status_code=status_code,
            code="UPSTREAM_SERVICE_ERROR",
            details={"backend": backend, "body": body},
        )

    def user_facing_message(self) -> str:
        if self.status_code in (401, 403):
            return _UPSTREAM_AUTH_MESSAGE
        body = (self.details or {}).get("body")
        extracted = extract_upstream_error_text(body)
        return extracted or self.message


class ServiceUnavailableError(AppError):
    def __init__(self, message: str):
        super().__init__(
            message=message,
            status_code=503,
            code="SERVICE_UNAVAILABLE",
        )


class UpstreamTransportError(ServiceUnavailableError):
    """The upstream could not be reached: a connect, read, or timeout failure."""


class MissingTargetError(AppError):
    def __init__(self, message: str):
        super().__init__(
            message=message,
            status_code=404,
            code="missing_target",
        )


class NoFreeConcurrencySlotError(Exception):
    """Selectable keys exist, but every one is at its concurrency cap.

    Callers that still have a later Model ID must move on without queueing.
    """


class UpstreamBusyError(AppError):
    def __init__(
        self,
        message: str = (
            "The model provider is busy. Please wait a moment and try again."
        ),
        *,
        public_model: str | None = None,
    ):
        super().__init__(
            message=message,
            status_code=503,
            code="upstream_busy",
        )
        self.public_model = public_model


class QuarantineReleaseCooldownError(AppError):
    def __init__(self, retry_after_sec: float):
        retry_after = max(1, math.ceil(retry_after_sec))
        super().__init__(
            message=f"上游金鑰剛由 Agent 解除隔離，請在 {retry_after} 秒後再試",
            status_code=429,
            code="quarantine_release_cooldown",
            details={"retry_after_sec": retry_after},
        )
        self.retry_after_sec = retry_after


class InvalidJsonBodyError(AppError):
    def __init__(self, message: str = "請求內容必須是 UTF-8 編碼的 JSON 物件"):
        super().__init__(
            message=message,
            status_code=400,
            code="invalid_json_body",
        )


class InvalidModelIdError(AppError):
    def __init__(self, message: str):
        super().__init__(
            message=message,
            status_code=400,
            code="invalid_model_id",
        )


class ImageGenerationNotSupportedError(AppError):
    def __init__(self, message: str = "此 provider 不支援生圖"):
        super().__init__(
            message=message,
            status_code=400,
            code="image_generation_not_supported",
        )


class ImageGenerationDisabledError(AppError):
    def __init__(self, message: str = "此課堂未開放生圖"):
        super().__init__(
            message=message,
            status_code=403,
            code="image_generation_disabled",
        )


class EmbeddingsNotSupportedError(AppError):
    def __init__(self, message: str = "此 provider 不支援 /v1/embeddings"):
        super().__init__(
            message=message,
            status_code=400,
            code="embeddings_not_supported",
        )


class DecisionNotSupportedError(AppError):
    def __init__(self, message: str = "此 provider 不支援 /v1/decisions"):
        super().__init__(
            message=message,
            status_code=400,
            code="decision_not_supported",
        )


class EmbeddingsDisabledError(AppError):
    def __init__(self, message: str = "此課堂未開放嵌入"):
        super().__init__(
            message=message,
            status_code=403,
            code="embeddings_disabled",
        )


class WebSearchDisabledError(AppError):
    def __init__(self, message: str = "此課堂未開放網路搜尋"):
        super().__init__(
            message=message,
            status_code=403,
            code="web_search_disabled",
        )


class WebSearchRateLimitedError(AppError):
    def __init__(self, message: str = "搜尋太頻繁，請稍後再試"):
        super().__init__(
            message=message,
            status_code=429,
            code="web_search_rate_limited",
        )


class WebSearchUnavailableError(AppError):
    def __init__(self, message: str = "網路搜尋目前無法使用"):
        super().__init__(
            message=message,
            status_code=503,
            code="web_search_unavailable",
        )


class WebFetchDisabledError(AppError):
    # The Web Search switch governs Web Fetch too (ADR-0099).
    def __init__(self, message: str = "此課堂未開放網路搜尋與讀取"):
        super().__init__(
            message=message,
            status_code=403,
            code="web_fetch_disabled",
        )


class WebFetchUnavailableError(AppError):
    def __init__(self, message: str = "網路讀取目前無法使用"):
        super().__init__(
            message=message,
            status_code=503,
            code="web_fetch_unavailable",
        )


class TtsNotSupportedError(AppError):
    def __init__(self, message: str = "此 provider 不支援 /v1/audio/speech"):
        super().__init__(
            message=message,
            status_code=400,
            code="tts_not_supported",
        )


class TtsDisabledError(AppError):
    def __init__(self, message: str = "此課堂未開放文字轉語音（TTS）"):
        super().__init__(
            message=message,
            status_code=403,
            code="tts_disabled",
        )


class ModelNotAllowedError(AppError):
    def __init__(self, message: str = "此課堂未開放此模型"):
        super().__init__(
            message=message,
            status_code=403,
            code="model_not_allowed",
        )


class SpeechTranscriptionNotSupportedError(AppError):
    def __init__(self, message: str = "此 provider 不支援 /v1/audio/transcriptions"):
        super().__init__(
            message=message,
            status_code=400,
            code="speech_transcription_not_supported",
        )


class SpeechTranscriptionDisabledError(AppError):
    def __init__(self, message: str = "此課堂未開放語音轉文字（STT）"):
        super().__init__(
            message=message,
            status_code=403,
            code="speech_transcription_disabled",
        )


class RealtimeTranscriptionDisabledError(AppError):
    """No model is on the shelf of Realtime Transcription."""

    def __init__(self, message: str = "沒有放即時字幕的模型，所以不能使用。課堂的模型由老師選擇。"):
        super().__init__(
            message=message,
            status_code=403,
            code="realtime_transcription_disabled",
        )


class RealtimeTranscriptionNotSupportedError(AppError):
    """The shelf of Realtime Transcription has the model, but its provider gives no captions here."""

    def __init__(self, message: str = "即時字幕目前只能用 OpenAI 的模型（openai@ 開頭）。課堂的模型由老師選擇。"):
        super().__init__(
            message=message,
            status_code=400,
            code="realtime_transcription_not_supported",
        )


class AudioParameterRefusedError(AppError):
    """The provider cannot take `param` of a Speech or File Transcription request (ADR 0117)."""

    def __init__(self, message: str, *, param: str):
        super().__init__(message=message, status_code=400, code="invalid_request_body")
        self.param = param


class AudioModelCannotUseParameterError(AudioParameterRefusedError):
    """This model cannot use `param`, and another model may. The vcr-auto walk leaves this model out."""


class LiveError(AppError):
    """A refusal of a Live Call request. `error_type` is the OpenAI error type of the reply."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str,
        error_type: str = "invalid_request_error",
        param: str | None = None,
    ):
        super().__init__(message=message, status_code=status_code, code=code)
        self.error_type = error_type
        self.param = param


class LiveDisabledError(LiveError):
    def __init__(self, message: str = "此課堂未開放即時對話（Live）"):
        super().__init__(message, status_code=403, code="live_disabled")


class LiveNotSupportedError(LiveError):
    def __init__(self, message: str = "此 provider 不支援即時對話（Live）"):
        super().__init__(message, status_code=400, code="live_not_supported", param="model")


class LiveUserRequiredError(LiveError):
    def __init__(self, message: str = "這把金鑰沒有持有人，不能記帳，所以不能開始通話"):
        super().__init__(message, status_code=403, code="live_user_required")


class LiveUnavailableError(LiveError):
    def __init__(self, message: str = "即時對話（Live）目前無法使用"):
        super().__init__(message, status_code=503, code="live_unavailable", error_type="server_error")


class LiveRateLimitedError(LiveError):
    def __init__(self, message: str = "開始通話太頻繁，請稍後再試"):
        super().__init__(message, status_code=429, code="live_rate_limited", error_type="rate_limit_error")


class LiveUserLimitError(LiveError):
    def __init__(self, message: str = "你本月的即時對話分鐘數已經用完"):
        super().__init__(message, status_code=429, code="live_user_monthly_limit", error_type="rate_limit_error")


class LiveSiteLimitError(LiveError):
    def __init__(self, message: str = "全站本月的即時對話分鐘數已經用完"):
        super().__init__(message, status_code=429, code="live_site_monthly_limit", error_type="rate_limit_error")


class LiveCallNotFoundError(LiveError):
    def __init__(self, message: str = "找不到這個通話"):
        super().__init__(message, status_code=404, code="live_call_not_found")


class LiveCallEndedError(LiveError):
    def __init__(self, message: str = "這個通話已經結束"):
        super().__init__(message, status_code=409, code="live_call_ended")


class InvalidLiveRequestError(LiveError):
    def __init__(self, message: str, *, param: str | None = None):
        super().__init__(message, status_code=400, code="invalid_live_request", param=param)


class LiveRequestTooLargeError(LiveError):
    def __init__(self, message: str = "請求內容太大"):
        super().__init__(message, status_code=413, code="live_request_too_large")


class RelayedSessionError(AppError):
    """Why a session whose sound the router relays is refused or ended. `code` is also the reason of the close."""

    def __init__(self, message: str, *, status_code: int, code: str):
        super().__init__(message=message, status_code=status_code, code=code)


class VoiceConversationError(RelayedSessionError):
    """A refusal or an end of a Voice Conversation."""


def _how_to_get_captions(choice: str | None) -> str:
    """For a program that wanted captions. `choice` is the Classroom Model Choice; None accepts both kinds of names."""
    model = {AUTOMATIC_MODELS: " vcr-auto", PICKED_MODELS: "「即時字幕」的模型名稱"}
    both = " vcr-auto 或「即時字幕」的模型名稱"
    return "如果要字幕，請在網址加 intent=transcription，模型用" + model.get(choice, both)


class VoiceConversationDisabledError(VoiceConversationError):
    def __init__(self, choice: str | None):
        super().__init__(
            "沒有勾選語音對話（Realtime）的模型，所以不能開始對話。課堂的模型由老師勾選。"
            + _how_to_get_captions(choice),
            status_code=403,
            code="voice_conversation_disabled",
        )


class VoiceConversationModelNotAllowedError(VoiceConversationError):
    def __init__(self, choice: str | None):
        reason = (
            "這堂課的模型選擇是「自動」，所以語音對話（Realtime）的模型只能用 vcr-auto。"
            if choice == AUTOMATIC_MODELS
            else "這個模型不是你可以用的語音對話（Realtime）模型，所以不能開始對話。"
        )
        super().__init__(reason + _how_to_get_captions(choice), status_code=403, code="model_not_allowed")


class VoiceConversationNotSupportedError(VoiceConversationError):
    def __init__(self, message: str = "語音對話（Realtime）目前只支援 OpenAI 的模型，請老師改勾 openai@ 開頭的模型"):
        super().__init__(message, status_code=400, code="voice_conversation_not_supported")


class VoiceConversationNoCaptionsError(VoiceConversationError):
    def __init__(self, choice: str | None):
        # Automatic Models refuse this model for a conversation too, so the address alone does not help.
        what_to_do = (
            "請把模型改成 vcr-auto。如果要對話，也要拿掉網址的 intent=transcription"
            if choice == AUTOMATIC_MODELS
            else "請拿掉網址的 intent=transcription，或改用字幕的模型"
        )
        super().__init__(
            "這個模型只能做語音對話，不能只做字幕。" + what_to_do,
            status_code=400,
            code="voice_conversation_no_captions",
        )


class VoiceConversationUserRequiredError(VoiceConversationError):
    def __init__(self, message: str = "這把金鑰沒有對應的使用者，所以不能開始語音對話"):
        super().__init__(message, status_code=403, code="voice_conversation_user_required")


class RealtimeTranslationError(RelayedSessionError):
    """A refusal or an end of a Realtime Translation (ADR 0120)."""


class RealtimeTranslationDisabledError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "沒有勾選即時口譯的模型，所以不能開始口譯。課堂的模型由老師勾選",
            status_code=403,
            code="realtime_translation_disabled",
        )


class RealtimeTranslationModelNotAllowedError(RealtimeTranslationError):
    def __init__(self, choice: str | None):
        super().__init__(
            "這堂課的模型選擇是「自動」，所以即時口譯的模型只能用 vcr-auto"
            if choice == AUTOMATIC_MODELS
            else "這個模型不是你可以用的即時口譯模型，所以不能開始口譯",
            status_code=403,
            code="model_not_allowed",
        )


class RealtimeTranslationNotSupportedError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "即時口譯目前只支援 OpenAI 的模型，請老師改勾 openai@ 開頭的模型",
            status_code=400,
            code="realtime_translation_not_supported",
        )


class RealtimeTranslationUserRequiredError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "這把金鑰沒有對應的使用者，所以不能開始即時口譯",
            status_code=403,
            code="realtime_translation_user_required",
        )


class DecisionDisabledError(AppError):
    def __init__(self, message: str = "此課堂未開放決策"):
        super().__init__(
            message=message,
            status_code=403,
            code="decision_disabled",
        )


class StatefulResponsesNotSupportedError(AppError):
    def __init__(
        self,
        message: str = "Stateful responses are not supported. Omit previous_response_id.",
    ):
        super().__init__(
            message=message,
            status_code=400,
            code="previous_response_not_found",
        )


class AdminBusinessError(AppError):
    """Admin 業務錯誤（REST 風格）。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ADMIN_BUSINESS_ERROR",
        status_code: int = 400,
        details: Any | None = None,
    ):
        super().__init__(
            message=message,
            status_code=status_code,
            code=code,
            details=details,
        )


class RedeemRefusedError(ValueError):
    """The Invite Code rules refuse a seat. ``code`` names the reason; the message stays as the Portal shows it.

    It is a ValueError, so a caller that shows ``str(exc)`` keeps doing so. The Sign-in Page
    picks its own notice from ``code`` and never matches the message text.
    """

    INVALID_INVITE = "invalid_invite"
    EXPIRED_INVITE = "expired_invite"
    NICKNAME_REQUIRED = "nickname_required"
    NICKNAME_TOO_LONG = "nickname_too_long"
    # A nickname student's Invite Code card takes only a sitting of the own Class (ADR 0113).
    OTHER_CLASS_INVITE = "other_class_invite"

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
