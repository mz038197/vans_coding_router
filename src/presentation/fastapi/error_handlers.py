import logging
import types
import typing
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.domain.errors import (
    AdminBusinessError,
    ApiKeyExpiredError,
    ApiKeyNotStartedError,
    AppError,
    AudioParameterRefusedError,
    AuthenticationError,
    DecisionDisabledError,
    DecisionNotSupportedError,
    EmbeddingsDisabledError,
    EmbeddingsNotSupportedError,
    ImageGenerationDisabledError,
    ImageGenerationNotSupportedError,
    InvalidJsonBodyError,
    InvalidModelIdError,
    LiveError,
    ModelNotAllowedError,
    ServiceUnavailableError,
    StatefulResponsesNotSupportedError,
    SpeechTranscriptionDisabledError,
    SpeechTranscriptionNotSupportedError,
    TtsDisabledError,
    TtsNotSupportedError,
    UpstreamBusyError,
    UpstreamServiceError,
    UnresolvedApiKeyPlaceholderError,
    VoiceConversationError,
    WebFetchDisabledError,
    WebFetchUnavailableError,
    WebSearchDisabledError,
    WebSearchRateLimitedError,
    WebSearchUnavailableError,
    WrongCredentialTypeError,
)
from src.domain.extra_usage import is_key_failover_exhaustion
from src.presentation.fastapi.openai_errors import (
    is_chat_completions_path,
    is_openai_compatible_path,
    is_responses_path,
    make_openai_error_body,
    openai_error_response,
)

logger = logging.getLogger(__name__)
UNEXPECTED_STUDENT_MESSAGE = "Internal server error"


def _upstream_failure_reaches_the_operator(exc: UpstreamServiceError) -> bool:
    if exc.status_code in (401, 403):
        return True
    body = (exc.details or {}).get("body")
    return is_key_failover_exhaustion(exc.status_code, body)


def _upstream_error_type(status_code: int) -> str:
    # 上游說請求內容本身有問題時，錯在呼叫端；其餘（含 402 額度用完）仍是伺服器端的事。
    if status_code in (400, 413, 415, 422):
        return "invalid_request_error"
    return "server_error"


def log_operational_failure(method: str, path: str, exc: BaseException) -> None:
    exc_info = (type(exc), exc, exc.__traceback__)
    if isinstance(exc, UpstreamServiceError):
        if not _upstream_failure_reaches_the_operator(exc):
            return
        backend = str((exc.details or {}).get("backend") or "")
        logger.error(
            "%s %s -> %s backend=%s: %s",
            method,
            path,
            exc.status_code,
            backend,
            exc.user_facing_message(),
            exc_info=exc_info,
        )
        return
    if isinstance(exc, ServiceUnavailableError):
        status_code = exc.status_code
        sentence = exc.message
    else:
        status_code = 500
        sentence = UNEXPECTED_STUDENT_MESSAGE
    logger.error(
        "%s %s -> %s: %s",
        method,
        path,
        status_code,
        sentence,
        exc_info=exc_info,
    )


_PYDANTIC_VALUE_ERROR_PREFIX = "Value error, "


def _union_members(annotation: Any) -> tuple[Any, ...]:
    origin = typing.get_origin(annotation)
    if origin is typing.Union or origin is types.UnionType:
        return typing.get_args(annotation)
    return (annotation,)


def _list_item_type(annotation: Any) -> Any:
    for member in _union_members(annotation):
        if typing.get_origin(member) in (list, tuple, set, frozenset):
            args = typing.get_args(member)
            return args[0] if args else Any
    return None


def _model_field_type(annotation: Any, name: str) -> Any:
    for member in _union_members(annotation):
        if isinstance(member, type) and issubclass(member, BaseModel):
            for field_name, field in member.model_fields.items():
                if name in (field_name, field.alias):
                    return field.annotation
    return None


def _validation_param(loc: tuple, body_type: Any) -> str | None:
    """The failing field below the body, named only by the schema (ADR-0098).

    The walk follows the body schema: a field name or a list index is kept; anything
    the schema does not name, such as a caller's dict key, ends the param there.
    """
    if not loc or loc[0] != "body":
        return ".".join(str(part) for part in loc) or None
    param = ""
    current = body_type
    for part in loc[1:]:
        if isinstance(part, int):
            current = _list_item_type(current)
            if current is None:
                break
            param += f"[{part}]"
        else:
            current = _model_field_type(current, str(part))
            if current is None:
                break
            param += f".{part}" if param else str(part)
    return param or None


def _body_type(request: Request) -> Any:
    body_field = getattr(request.scope.get("route"), "body_field", None)
    field_info = getattr(body_field, "field_info", None)
    return getattr(field_info, "annotation", None)


def _validation_message(error: dict, param: str | None) -> str:
    # 只用錯誤類型與欄位名組句子：Pydantic 的英文訊息可能夾帶呼叫端的輸入。
    error_type = error.get("type", "")
    if error_type == "value_error":
        message = str(error.get("msg", ""))
        if message.startswith(_PYDANTIC_VALUE_ERROR_PREFIX):
            message = message[len(_PYDANTIC_VALUE_ERROR_PREFIX):]
        return message
    if error_type == "json_invalid":
        return "請求內容不是有效的 JSON"
    if param is None:
        return "請求內容格式不正確"
    if error_type == "missing":
        return f"缺少必填欄位 {param}"
    if error_type == "too_short":
        return f"{param} 不可為空"
    return f"{param} 格式不正確"


def _malformed_openai_request_response(request: Request, exc: RequestValidationError) -> JSONResponse:
    """ADR-0098：OpenAI 相容路徑的格式錯誤一律 400，只回報第一個錯誤，不回顯輸入。"""
    errors = exc.errors()
    first = errors[0] if errors else {}
    # JSON 解析失敗時 loc 帶的是位元組位置，不是欄位。
    loc = () if first.get("type") == "json_invalid" else tuple(first.get("loc", ()))
    param = _validation_param(loc, _body_type(request))
    return openai_error_response(
        400,
        _validation_message(first, param),
        error_type="invalid_request_error",
        code="invalid_request_body",
        param=param,
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(request: Request, exc: RequestValidationError):
        if is_openai_compatible_path(request.url.path):
            return _malformed_openai_request_response(request, exc)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(AuthenticationError)
    async def handle_authentication_error(request: Request, exc: AuthenticationError):
        if is_openai_compatible_path(request.url.path):
            code = exc.code if exc.code != "AUTH_INVALID_API_KEY" else "invalid_api_key"
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=code,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message},
        )

    @app.exception_handler(ApiKeyExpiredError)
    @app.exception_handler(ApiKeyNotStartedError)
    async def handle_api_key_outside_session_window(
        request: Request, exc: ApiKeyExpiredError | ApiKeyNotStartedError
    ):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(WrongCredentialTypeError)
    async def handle_wrong_credential_type_error(request: Request, exc: WrongCredentialTypeError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(UnresolvedApiKeyPlaceholderError)
    async def handle_unresolved_api_key_placeholder(request: Request, exc: UnresolvedApiKeyPlaceholderError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(UpstreamServiceError)
    async def handle_upstream_error(request: Request, exc: UpstreamServiceError):
        log_operational_failure(request.method, request.url.path, exc)
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                502 if exc.status_code in (401, 403) else exc.status_code,
                exc.user_facing_message(),
                error_type=_upstream_error_type(exc.status_code),
                code="upstream_authentication_error" if exc.status_code in (401, 403) else None,
            )
        details = exc.details or {}
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": {
                    "message": "Upstream provider error",
                    "backend": details.get("backend", ""),
                    "body": details.get("body", ""),
                }
            },
        )

    @app.exception_handler(UpstreamBusyError)
    async def handle_upstream_busy(request: Request, exc: UpstreamBusyError):
        if is_openai_compatible_path(request.url.path):
            content = make_openai_error_body(
                exc.message,
                error_type="server_error",
                code=exc.code,
            )
            if exc.public_model and (
                is_chat_completions_path(request.url.path) or is_responses_path(request.url.path)
            ):
                content["model"] = exc.public_model
            return JSONResponse(status_code=exc.status_code, content=content)
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message},
        )

    @app.exception_handler(ServiceUnavailableError)
    async def handle_service_unavailable(request: Request, exc: ServiceUnavailableError):
        log_operational_failure(request.method, request.url.path, exc)
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="server_error",
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message},
        )

    @app.exception_handler(InvalidModelIdError)
    async def handle_invalid_model_id_error(request: Request, exc: InvalidModelIdError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
                param="model",
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message},
        )

    @app.exception_handler(InvalidJsonBodyError)
    async def handle_invalid_json_body_error(request: Request, exc: InvalidJsonBodyError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(EmbeddingsNotSupportedError)
    @app.exception_handler(DecisionNotSupportedError)
    @app.exception_handler(ImageGenerationNotSupportedError)
    async def handle_capability_not_supported(
        request: Request,
        exc: ImageGenerationNotSupportedError | EmbeddingsNotSupportedError | DecisionNotSupportedError,
    ):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(EmbeddingsDisabledError)
    async def handle_embeddings_disabled(request: Request, exc: EmbeddingsDisabledError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(DecisionDisabledError)
    async def handle_decision_disabled(request: Request, exc: DecisionDisabledError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(WebFetchDisabledError)
    @app.exception_handler(WebSearchDisabledError)
    async def handle_web_access_disabled(
        request: Request, exc: WebSearchDisabledError | WebFetchDisabledError
    ):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(WebSearchRateLimitedError)
    async def handle_web_search_rate_limited(request: Request, exc: WebSearchRateLimitedError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="rate_limit_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(WebFetchUnavailableError)
    @app.exception_handler(WebSearchUnavailableError)
    async def handle_web_access_unavailable(
        request: Request, exc: WebSearchUnavailableError | WebFetchUnavailableError
    ):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="server_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(AudioParameterRefusedError)
    async def handle_audio_parameter_refused(_: Request, exc: AudioParameterRefusedError):
        return openai_error_response(
            exc.status_code,
            exc.message,
            error_type="invalid_request_error",
            code=exc.code,
            param=exc.param,
        )

    @app.exception_handler(LiveError)
    async def handle_live_error(_: Request, exc: LiveError):
        return openai_error_response(
            exc.status_code,
            exc.message,
            error_type=exc.error_type,
            code=exc.code,
            param=exc.param,
        )

    @app.exception_handler(VoiceConversationError)
    async def handle_voice_conversation_error(_: Request, exc: VoiceConversationError):
        return openai_error_response(
            exc.status_code,
            exc.message,
            error_type="invalid_request_error",
            code=exc.code,
        )

    @app.exception_handler(ImageGenerationDisabledError)
    async def handle_image_generation_disabled(request: Request, exc: ImageGenerationDisabledError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(TtsNotSupportedError)
    async def handle_tts_not_supported(request: Request, exc: TtsNotSupportedError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(TtsDisabledError)
    async def handle_tts_disabled(request: Request, exc: TtsDisabledError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(ModelNotAllowedError)
    async def handle_model_not_allowed(request: Request, exc: ModelNotAllowedError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
                param="model",
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(SpeechTranscriptionNotSupportedError)
    async def handle_speech_transcription_not_supported(
        request: Request,
        exc: SpeechTranscriptionNotSupportedError,
    ):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(SpeechTranscriptionDisabledError)
    async def handle_speech_transcription_disabled(
        request: Request,
        exc: SpeechTranscriptionDisabledError,
    ):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
            )
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(StatefulResponsesNotSupportedError)
    async def handle_stateful_responses_error(request: Request, exc: StatefulResponsesNotSupportedError):
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                exc.status_code,
                exc.message,
                error_type="invalid_request_error",
                code=exc.code,
                param="previous_response_id",
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message},
        )

    @app.exception_handler(AdminBusinessError)
    async def handle_admin_business_error(_: Request, exc: AdminBusinessError):
        payload = {
            "detail": {
                "code": exc.code,
                "message": exc.message,
            }
        }
        if exc.details is not None:
            payload["detail"]["details"] = exc.details
        return JSONResponse(status_code=exc.status_code, content=payload)

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception):
        log_operational_failure(request.method, request.url.path, exc)
        if is_openai_compatible_path(request.url.path):
            return openai_error_response(
                500,
                UNEXPECTED_STUDENT_MESSAGE,
                error_type="server_error",
            )
        return JSONResponse(
            status_code=500,
            content={"detail": UNEXPECTED_STUDENT_MESSAGE},
        )

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError):
        if is_openai_compatible_path(request.url.path):
            return JSONResponse(
                status_code=exc.status_code,
                content=make_openai_error_body(
                    exc.message,
                    error_type="api_error",
                    code=exc.code,
                ),
            )
        payload = {"detail": exc.message}
        if exc.details is not None:
            payload["error"] = {"code": exc.code, "details": exc.details}
        return JSONResponse(status_code=exc.status_code, content=payload)
