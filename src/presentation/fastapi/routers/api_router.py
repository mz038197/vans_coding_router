import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from contextlib import aclosing, suppress
from functools import partial

from anyio import CancelScope
from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.datastructures import FormData

from src.infrastructure.auth.client_api_key import normalize_api_key
from src.application.audio_request_adjustment import AdjustedAudioRequest, asks_for_stream
from src.application.dto.chat_dto import ChatCompletionInputDto
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.application.use_cases.realtime_translation_use_case import RealtimeTranslationUseCase
from src.application.use_cases.voice_conversation_use_case import VoiceConversationUseCase
from src.domain.entities.auth import AuthContext
from src.domain.errors import (
    AppError,
    AuthenticationError,
    InvalidJsonBodyError,
    InvalidModelIdError,
    ModelNotAllowedError,
    RealtimeTranscriptionDisabledError,
    RealtimeTranscriptionNotSupportedError,
    RelayedSessionError,
    ServiceUnavailableError,
    SpeechTranscriptionNotSupportedError,
    UpstreamBusyError,
    UpstreamServiceError,
)
from src.domain.voice_conversation_usage import TokenPrices
from src.presentation.fastapi.auth_errors import resolve_auth_error
from src.presentation.fastapi.auth_responses import openai_auth_error_response
from src.presentation.fastapi.error_handlers import (
    UNEXPECTED_STUDENT_MESSAGE,
    log_operational_failure,
)
from src.presentation.fastapi.openai_errors import (
    make_openai_error_body,
    openai_error_response,
    openai_stream_chat_error_bytes,
    openai_stream_error_bytes,
    openai_stream_responses_error_bytes,
)
from src.infrastructure.gateways.program_farewell import close_socket, say_goodbye
from src.infrastructure.gateways.realtime_proxy import (
    CaptionSender,
    RealtimeTranscript,
    UpstreamConnect,
    proxy_realtime_session,
)
from src.presentation.fastapi.schemas.api import (
    AudioSpeechRequestSchema,
    ChatCompletionsRequestSchema,
    ImageGenerationRequestSchema,
    WEB_FETCH_INVALID_QUERY_MESSAGE,
    WEB_FETCH_INVALID_URLS_MESSAGE,
    WebFetchRequestSchema,
    WebSearchRequestSchema,
)
from src.presentation.fastapi.streaming import AclosingStreamingResponse, FirstChunkStreamingResponse


def _client_ip(request: Request | WebSocket) -> str | None:
    """The caller's IP, for logs only.

    On Fly the socket peer is Fly's proxy, which overwrites Fly-Client-IP with the caller's
    address. Off Fly any caller can set that header, so never use this for access control.
    """
    fly_client_ip = request.headers.get("fly-client-ip", "").strip()
    if fly_client_ip:
        return fly_client_ip
    if request.client is None:
        return None
    return request.client.host


def _extract_api_key(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        value = normalize_api_key(auth_header[7:])
        return value or None
    value = normalize_api_key(request.headers.get("X-API-Key"))
    return value or None


def _web_fetch_validation_error(exc: ValidationError) -> JSONResponse:
    """The addresses are checked first; only a request with good addresses is refused for its query."""
    fields = {error["loc"][0] if error["loc"] else None for error in exc.errors()}
    if fields == {"query"}:
        return openai_error_response(
            400,
            WEB_FETCH_INVALID_QUERY_MESSAGE,
            error_type="invalid_request_error",
            code="invalid_query",
            param="query",
        )
    return openai_error_response(
        400,
        WEB_FETCH_INVALID_URLS_MESSAGE,
        error_type="invalid_request_error",
        code="invalid_urls",
        param="urls",
    )


async def _json_object_body(request: Request) -> dict[str, Any]:
    # 壞掉的 UTF-8 或 JSON 是呼叫端的錯，不是伺服器錯誤。
    try:
        body = await request.json()
    except ValueError as exc:
        raise InvalidJsonBodyError() from exc
    if not isinstance(body, dict):
        raise InvalidJsonBodyError()
    return body


_UNUSED_PARAMETERS_HEADER = "X-VCR-Unused-Parameters"


def _unused_parameters_header(names: tuple[str, ...]) -> dict[str, str]:
    """The header that names the parameters the answering model did not get, or no header."""
    return {_UNUSED_PARAMETERS_HEADER: ", ".join(names)} if names else {}


# The router reads these fields itself, so each keeps one value: the last one.
_SINGLE_VALUE_TRANSCRIPTION_FIELDS = frozenset({"model", "stream"})


def _transcription_fields(form: FormData) -> dict[str, Any]:
    """The text fields of the form. A repeated name keeps all its values, as a list."""
    fields: dict[str, Any] = {}
    for key, value in form.multi_items():
        if key == "file" or not isinstance(value, str):
            continue
        if key not in fields or key in _SINGLE_VALUE_TRANSCRIPTION_FIELDS:
            fields[key] = value
        elif isinstance(fields[key], list):
            fields[key].append(value)
        else:
            fields[key] = [fields[key], value]
    return fields


def _upstream_error_message(exc: UpstreamServiceError) -> str:
    return exc.user_facing_message()


async def _default_realtime_connect(url: str, headers: dict[str, str]):
    import websockets

    # The default of 1 MiB ends the connection when OpenAI sends a whole recording in one event.
    return await websockets.connect(url, additional_headers=headers, max_size=16 * 1024 * 1024)


_REALTIME_CLOSES: tuple[tuple[type[AppError], int, str], ...] = (
    (InvalidModelIdError, 1008, "invalid_model_id"),
    (RealtimeTranscriptionDisabledError, 1008, "realtime_transcription_disabled"),
    (RealtimeTranscriptionNotSupportedError, 1008, "realtime_transcription_not_supported"),
    (ModelNotAllowedError, 1008, "model_not_allowed"),
    (SpeechTranscriptionNotSupportedError, 1008, "speech_transcription_not_supported"),
    (UpstreamBusyError, 1013, "upstream_busy"),
    (UpstreamServiceError, 1011, "upstream_error"),
    (ServiceUnavailableError, 1013, "upstream_unavailable"),
)


def _realtime_failure(exc: AppError) -> tuple[int, str, str]:
    """The close code, the close reason and the sentence for the user."""
    message = _upstream_error_message(exc) if isinstance(exc, UpstreamServiceError) else exc.message
    for error_class, close_code, reason in _REALTIME_CLOSES:
        if isinstance(exc, error_class):
            return close_code, reason, message
    if isinstance(exc, RelayedSessionError):
        return 1008, exc.code, message
    return 1011, "realtime_proxy_error", message


async def _close_realtime(
    ws: WebSocket, close_code: int, reason: str, message: str | None = None, *, answer_by: float | None = None
) -> None:
    """Close the socket. With a message, first send it as an OpenAI Realtime `error` event."""
    # The client may be gone already. Then there is nobody to tell.
    with suppress(RuntimeError, WebSocketDisconnect):
        if message is not None:
            error_type = "invalid_request_error" if close_code == 1008 else "server_error"
            body = make_openai_error_body(message, error_type=error_type, code=reason)
            await ws.send_json({"type": "error", **body})
        await close_socket(ws, close_code, reason, answer_by)


def _log_relayed_session_failure(ws: WebSocket, failure: Exception) -> None:
    """The operator sees more of the failure than the student, and does not see a refusal."""
    if not isinstance(failure, AppError) or isinstance(failure, (UpstreamServiceError, ServiceUnavailableError)):
        log_operational_failure("WS", ws.url.path, failure)


async def _close_relayed_session(
    ws: WebSocket, failure: Exception | None, answer_by: float | None = None
) -> None:
    """Close the socket of a session whose sound the router relays. No failure: it ended normally."""
    if failure is None:
        await _close_realtime(ws, 1000, "", answer_by=answer_by)
        return
    if isinstance(failure, AppError):
        await _close_realtime(ws, *_realtime_failure(failure), answer_by=answer_by)
    else:
        await _close_realtime(
            ws, 1011, "realtime_proxy_error", UNEXPECTED_STUDENT_MESSAGE, answer_by=answer_by
        )


def create_api_router(
    api_use_case: ApiUseCase,
    *,
    auth_use_case: AuthUseCase | None = None,
    realtime_connect: UpstreamConnect | None = None,
    realtime_prices: Mapping[str, TokenPrices] | None = None,
    realtime_caption_prices: Mapping[str, float] | None = None,
    realtime_translation_prices: Mapping[str, float] | None = None,
    realtime_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    realtime_sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> APIRouter:
    router = APIRouter(tags=["API"])
    auth = auth_use_case or AuthUseCase(api_key_repo=api_use_case.api_key_repo)
    connect = realtime_connect or _default_realtime_connect
    voice_conversations = VoiceConversationUseCase(
        api_use_case,
        connect,
        prices=realtime_prices,
        caption_prices=realtime_caption_prices,
        clock=realtime_clock,
        sleep=realtime_sleep,
    )
    translations = RealtimeTranslationUseCase(
        api_use_case, connect, prices=realtime_translation_prices, clock=realtime_clock, sleep=realtime_sleep
    )

    @router.get("/health")
    async def health():
        return await api_use_case.health()

    @router.get("/v1/models")
    async def list_models(request: Request):
        auth_context = getattr(request.state, "auth_context", None)
        return await api_use_case.models(auth_context)

    @router.get("/v1/auth/check")
    async def auth_check(request: Request):
        api_key = _extract_api_key(request) or ""
        auth_context = getattr(request.state, "auth_context", None)
        if auth_context is not None:
            return {
                "valid": True,
                "key_prefix": auth_context.key_prefix,
                "session_id": auth_context.session_id,
                "class_id": auth_context.class_id,
            }
        return openai_auth_error_response(api_key, api_use_case.api_key_repo)

    async def _stream_with_error_handling(
        domain_req, api_key, client_ip, auth_context, http_method: str, http_path: str
    ):
        """包含錯誤處理的流式生成器"""
        try:
            async with aclosing(
                api_use_case.chat_stream(domain_req, api_key, client_ip, auth_context)
            ) as stream:
                async for chunk in stream:
                    yield chunk
        except UpstreamServiceError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_chat_error_bytes(_upstream_error_message(e), model=domain_req.model)
        except UpstreamBusyError as e:
            yield openai_stream_chat_error_bytes(e.message, model=domain_req.model)
        except ServiceUnavailableError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_chat_error_bytes(e.message, model=domain_req.model)
        except AppError as e:
            yield openai_stream_chat_error_bytes(e.message, model=domain_req.model)
        except Exception as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_chat_error_bytes(UNEXPECTED_STUDENT_MESSAGE, model=domain_req.model)

    async def _responses_stream_with_error_handling(
        body: dict[str, Any], api_key, client_ip, auth_context, http_method: str, http_path: str
    ):
        model = str(body.get("model") or "")
        try:
            async with aclosing(
                api_use_case.responses_create_stream(body, api_key, client_ip, auth_context)
            ) as stream:
                async for chunk in stream:
                    yield chunk
        except UpstreamServiceError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_responses_error_bytes(_upstream_error_message(e), model=model)
        except UpstreamBusyError as e:
            yield openai_stream_responses_error_bytes(e.message, model=model)
        except ServiceUnavailableError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_responses_error_bytes(e.message, model=model)
        except AppError as e:
            yield openai_stream_responses_error_bytes(e.message, model=model)
        except Exception as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_responses_error_bytes(UNEXPECTED_STUDENT_MESSAGE, model=model)

    @router.post("/v1/chat/completions")
    async def chat_completions(req: ChatCompletionsRequestSchema, request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        input_dto = ChatCompletionInputDto(
            model=req.model,
            messages=[m.model_dump() for m in req.messages],
            stream=req.stream,
            extra=dict(req.model_extra or {}),
        )
        domain_req = input_dto.to_domain()
        api_use_case.validate_model_allowed(domain_req.model, auth_context)

        if domain_req.stream:
            generator = _stream_with_error_handling(
                domain_req, api_key, client_ip, auth_context, request.method, request.url.path
            )
            return AclosingStreamingResponse(generator, media_type="text/event-stream")

        data = await api_use_case.chat_nonstream(domain_req, api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    @router.post("/v1/responses")
    async def responses_create(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        body = await _json_object_body(request)
        auth_context = getattr(request.state, "auth_context", None)
        api_use_case.validate_responses_request(body)
        api_use_case.validate_model_allowed(str(body.get("model") or ""), auth_context)

        if body.get("stream"):
            generator = _responses_stream_with_error_handling(
                body, api_key, client_ip, auth_context, request.method, request.url.path
            )
            return AclosingStreamingResponse(generator, media_type="text/event-stream")

        data = await api_use_case.responses_create(body, api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    async def _images_stream_with_error_handling(
        body: dict[str, Any], api_key, client_ip, auth_context, http_method: str, http_path: str
    ):
        try:
            async with aclosing(
                api_use_case.images_create_stream(body, api_key, client_ip, auth_context)
            ) as stream:
                async for chunk in stream:
                    yield chunk
        except UpstreamServiceError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_error_bytes(_upstream_error_message(e), error_type="server_error")
        except ServiceUnavailableError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_error_bytes(e.message, error_type="server_error")
        except AppError as e:
            yield openai_stream_error_bytes(e.message, error_type="server_error")
        except Exception as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_error_bytes(UNEXPECTED_STUDENT_MESSAGE, error_type="server_error")

    @router.post("/v1/images")
    async def images_create(req: ImageGenerationRequestSchema, request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        body = req.model_dump(exclude_none=True)
        if req.stream:
            generator = _images_stream_with_error_handling(
                body, api_key, client_ip, auth_context, request.method, request.url.path
            )
            return AclosingStreamingResponse(generator, media_type="text/event-stream")

        data = await api_use_case.images_create(body, api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    @router.get("/v1/images/models")
    async def images_models(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        data = await api_use_case.images_models(api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    @router.post("/v1/embeddings")
    async def embeddings_create(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        body = await _json_object_body(request)
        data = await api_use_case.embeddings_create(body, api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    @router.get("/v1/embeddings/models")
    async def embeddings_models(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        data = await api_use_case.embeddings_models(api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    @router.post("/v1/search")
    async def web_search(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        # 不交給 FastAPI 驗證：它的 422 不是 OpenAI 相容的錯誤格式。
        try:
            req = WebSearchRequestSchema.model_validate(await request.json())
        except ValueError:
            return openai_error_response(
                400,
                "queries 必須是 1 到 3 個查詢，每個查詢 1 到 1000 個字元",
                error_type="invalid_request_error",
                code="invalid_queries",
                param="queries",
            )

        data = await api_use_case.web_search(req.queries, api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    @router.post("/v1/fetch")
    async def web_fetch(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        # 不交給 FastAPI 驗證：它的 422 不是 OpenAI 相容的錯誤格式。
        try:
            req = WebFetchRequestSchema.model_validate(await _json_object_body(request))
        except ValidationError as exc:
            return _web_fetch_validation_error(exc)
        data = await api_use_case.web_fetch(req.urls, req.query, api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    async def _for_key_holder(request: Request, loader):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)
        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)
        return JSONResponse(content=await loader(auth_context))

    @router.get("/v1/audio/speech/models")
    async def speech_models(request: Request):
        return await _for_key_holder(request, api_use_case.speech_models)

    @router.get("/v1/audio/transcriptions/models")
    async def transcription_models(request: Request):
        return await _for_key_holder(request, api_use_case.transcription_models)

    @router.get("/v1/realtime/models")
    async def realtime_models(request: Request):
        return await _for_key_holder(request, api_use_case.realtime_models)

    @router.get("/v1/realtime/transcription/models")
    async def realtime_transcription_models(request: Request):
        return await _for_key_holder(request, api_use_case.realtime_transcription_models)

    @router.get("/v1/realtime/translations/models")
    async def realtime_translation_models(request: Request):
        return await _for_key_holder(request, api_use_case.realtime_translation_models)

    @router.get("/v1/realtime/usage")
    async def realtime_usage(request: Request):
        return await _for_key_holder(request, voice_conversations.usage)

    @router.get("/v1/decisions/models")
    async def decision_models(request: Request):
        return await _for_key_holder(request, api_use_case.decision_models)

    def _audio_speech_media_type(response_format: str | None) -> str:
        if response_format == "pcm":
            return "audio/pcm"
        if response_format == "wav":
            return "audio/wav"
        if response_format == "mp3":
            return "audio/mpeg"
        if response_format == "opus":
            return "audio/opus"
        if response_format == "aac":
            return "audio/aac"
        if response_format == "flac":
            return "audio/flac"
        return "application/octet-stream"

    async def _audio_speech_stream_with_error_handling(
        body: dict[str, Any],
        api_key,
        client_ip,
        auth_context,
        http_method: str,
        http_path: str,
        on_request: Callable[[AdjustedAudioRequest], None],
    ):
        """聲音開始前的失敗照原樣丟出，由 error handler 回真正的狀態碼；之後的失敗寫進內容。"""
        sound_started = False
        try:
            async with aclosing(
                api_use_case.audio_speech_stream(body, api_key, client_ip, auth_context, on_request)
            ) as stream:
                async for chunk in stream:
                    sound_started = sound_started or bool(chunk)
                    yield chunk
        except Exception as e:
            if not sound_started:
                raise
            if isinstance(e, UpstreamServiceError):
                log_operational_failure(http_method, http_path, e)
                message = _upstream_error_message(e)
            elif isinstance(e, AppError):
                if isinstance(e, ServiceUnavailableError):
                    log_operational_failure(http_method, http_path, e)
                message = e.message
            else:
                log_operational_failure(http_method, http_path, e)
                message = UNEXPECTED_STUDENT_MESSAGE
            yield openai_stream_error_bytes(message, error_type="server_error")

    @router.post("/v1/audio/speech")
    async def audio_speech_create(req: AudioSpeechRequestSchema, request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        body = req.model_dump(exclude_none=True)
        api_use_case.validate_audio_speech_request(body, auth_context)

        def describe_answer(adjusted: AdjustedAudioRequest) -> None:
            """The response reads its headers after the first sound, so the model that answers sets them last."""
            response.headers["content-type"] = _audio_speech_media_type(adjusted.request["response_format"])
            # A model that was tried earlier can have left its names here.
            del response.headers[_UNUSED_PARAMETERS_HEADER]
            response.headers.update(_unused_parameters_header(adjusted.unused_parameters))

        generator = _audio_speech_stream_with_error_handling(
            body, api_key, client_ip, auth_context, request.method, request.url.path, describe_answer
        )
        response = FirstChunkStreamingResponse(generator)
        return response

    async def _audio_transcriptions_stream_with_error_handling(
        fields: dict[str, Any],
        requests: dict[str, AdjustedAudioRequest],
        file: tuple[str, bytes, str | None],
        api_key,
        client_ip,
        auth_context,
        http_method: str,
        http_path: str,
    ):
        try:
            async with aclosing(
                api_use_case.audio_transcriptions_create_stream(
                    fields, requests, file, api_key, client_ip, auth_context
                )
            ) as stream:
                async for chunk in stream:
                    yield chunk
        except UpstreamServiceError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_error_bytes(_upstream_error_message(e), error_type="server_error")
        except ServiceUnavailableError as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_error_bytes(e.message, error_type="server_error")
        except AppError as e:
            yield openai_stream_error_bytes(e.message, error_type="server_error")
        except Exception as e:
            log_operational_failure(http_method, http_path, e)
            yield openai_stream_error_bytes(UNEXPECTED_STUDENT_MESSAGE, error_type="server_error")

    @router.post("/v1/audio/transcriptions")
    async def audio_transcriptions_create(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            return openai_error_response(
                400,
                "Missing file",
                error_type="invalid_request_error",
                code="invalid_request_error",
                param="file",
            )
        file_bytes = await upload.read()
        filename = getattr(upload, "filename", None) or "audio"
        content_type = getattr(upload, "content_type", None)
        fields = _transcription_fields(form)

        requests = api_use_case.audio_transcription_requests(fields, auth_context)
        file = (str(filename), file_bytes, content_type)
        if asks_for_stream(fields):
            # Only OpenRouter leaves parameters unused, and it gets no stream, so there is no header to add.
            generator = _audio_transcriptions_stream_with_error_handling(
                fields, requests, file, api_key, client_ip, auth_context, request.method, request.url.path
            )
            return AclosingStreamingResponse(generator, media_type="text/event-stream")

        reply = await api_use_case.audio_transcriptions_create(
            fields, requests, file, api_key, client_ip, auth_context
        )
        return JSONResponse(
            content=reply.content,
            headers=_unused_parameters_header(reply.unused_parameters),
        )

    @router.post("/v1/decisions")
    async def decisions_create(request: Request):
        api_key = _extract_api_key(request)
        client_ip = _client_ip(request)
        auth_context = getattr(request.state, "auth_context", None)

        if getattr(request.state, "invalid_api_key", False):
            api_use_case.log_invalid_auth(api_key or "", client_ip)
            return openai_auth_error_response(api_key or "", api_use_case.api_key_repo)

        body = await _json_object_body(request)
        data = await api_use_case.decisions_create(body, api_key, client_ip, auth_context)
        return JSONResponse(content=data)

    def _extract_ws_api_key(ws: WebSocket) -> str | None:
        auth_header = ws.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            value = normalize_api_key(auth_header[7:])
            return value or None
        value = normalize_api_key(ws.headers.get("x-api-key"))
        if value:
            return value
        query_key = ws.query_params.get("api_key")
        if query_key:
            return normalize_api_key(query_key) or None
        return None

    async def _accept(ws: WebSocket) -> tuple[str, AuthContext | None]:
        """The API key and its holder. No holder: the program knows why, and the socket is closed."""
        # Accept first: a browser cannot read why a socket closed before the accept.
        await ws.accept()
        api_key = _extract_ws_api_key(ws) or ""
        auth_context = auth.verify_context(api_key)
        if auth_context is None:
            error = resolve_auth_error(api_key, api_use_case.api_key_repo) or AuthenticationError()
            await _close_realtime(ws, 1008, "invalid_api_key", error.message)
        return api_key, auth_context

    @router.websocket("/v1/realtime/translations")
    async def realtime_translations(ws: WebSocket, model: str = Query(default="")):
        api_key, auth_context = await _accept(ws)
        if auth_context is None:
            return
        await translations.run(
            ws,
            model,
            auth_context,
            partial(_close_relayed_session, ws),
            log_failure=partial(_log_relayed_session_failure, ws),
            api_key=api_key,
            client_ip=_client_ip(ws),
        )

    @router.websocket("/v1/realtime")
    async def realtime_proxy(ws: WebSocket, model: str = Query(default=""), intent: str = Query(default="")):
        api_key, auth_context = await _accept(ws)
        if auth_context is None:
            return
        try:
            conversation = voice_conversations.is_asked_for(model, intent, auth_context)
        except AppError as exc:
            await _close_realtime(ws, *_realtime_failure(exc))
            return
        if conversation:
            await voice_conversations.run(
                ws,
                model,
                auth_context,
                partial(_close_relayed_session, ws),
                log_failure=partial(_log_relayed_session_failure, ws),
                api_key=api_key,
                client_ip=_client_ip(ws),
            )
            return
        try:
            target, release, producing_model = await api_use_case.open_realtime(model, auth_context)
        except AppError as exc:
            await _close_realtime(ws, *_realtime_failure(exc))
            return

        transcript = RealtimeTranscript()
        end: tuple[int, str] | tuple[int, str, str] = (1000, "")
        async with CaptionSender(ws) as to_client:
            try:
                await proxy_realtime_session(ws, to_client, target, transcript, connect=connect)
            except AppError as exc:
                end = _realtime_failure(exc)
            except Exception:
                end = (1011, "realtime_proxy_error", UNEXPECTED_STUDENT_MESSAGE)
            finally:
                # The captions are over. The log and the slot do not wait for a slow program.
                try:
                    # No await before it, so a cancelled request cannot cut it off.
                    api_use_case.log_realtime_transcription(
                        producing_model,
                        api_key,
                        _client_ip(ws),
                        auth_context,
                        transcript.text(),
                    )
                finally:
                    if release is not None:
                        with CancelScope(shield=True):
                            await release()

            async def tell(answer_by: float) -> None:
                await to_client.send_the_rest()
                await _close_realtime(ws, *end, answer_by=answer_by)

            await say_goodbye(ws, tell, realtime_sleep)

    return router
