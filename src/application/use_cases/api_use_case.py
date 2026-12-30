import json
import logging
from contextlib import aclosing
from dataclasses import asdict, dataclass, replace
from typing import Any, AsyncGenerator, Awaitable, Callable

from src.infrastructure.logging.log_images import without_images
from src.infrastructure.logging.message_preview import (
    AUDIO_SPEECH_PATH,
    AUDIO_TRANSCRIPTIONS_PATH,
    CHAT_COMPLETIONS_PATH,
    DECISIONS_PATH,
    EMBEDDINGS_PATH,
    IMAGES_PATH,
    REALTIME_PATH,
    RESPONSES_PATH,
    WEB_FETCH_PATH,
    WEB_SEARCH_PATH,
    build_message_preview,
    build_response_preview,
    extract_assistant_messages_for_log,
    messages_for_log,
    truncate_assistant_messages,
    truncate_log_text,
)

from src.application.audio_capability_list import AudioCapabilityList
from src.application.audio_request_adjustment import (
    AdjustedAudioRequest,
    adjust_for_walk,
    adjust_speech_request,
    adjust_transcription_request,
)
from src.application.database_threads import in_database_thread, store_in_database_thread
from src.application.vcr_auto_selection_memory import VcrAutoSelectionMemory
from src.application.vcr_auto_selector import SelectorAnswer, VcrAutoSelector
from src.application.vcr_auto_walk import VcrAutoWalk, stamp_reply_model
from src.domain.auto_tier import (
    AutoTier,
    TierSelection,
    auto_tiers,
    last_user_text_from_chat,
    last_user_text_from_responses,
    selection_tiers,
    selector_shelf_ids,
    tier_ordered_walk,
)
from src.domain.decision_model import DECISION_SHELF_KEY
from src.domain.model_shelf import (
    EMBEDDINGS_SHELF_KEY,
    IMAGE_SHELF_KEY,
    LIVE_SHELF_KEY,
    REALTIME_SHELF_KEY,
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    REALTIME_TRANSLATION_SHELF_KEY,
    SPEECH_SHELF_KEY,
    SPEECH_TRANSCRIPTION_SHELF_KEY,
    TEXT_SHELF_KEY,
    shelf_model_ids,
)
from src.domain.classroom_model_choice import AUTOMATIC_MODELS, choice_accepts_model, student_list_ids
from src.domain.vcr_auto import SELECTOR_USAGE_ENDPOINT, VCR_AUTO_MODEL_ID
from src.domain.voice_conversation import is_openai_model
from src.domain.entities.auth import AuthContext
from src.domain.entities.chat import ChatCompletionRequest, ChatMessage
from src.domain.session_model_allowlist import is_model_allowed
from src.domain.errors import (
    DecisionDisabledError,
    EmbeddingsDisabledError,
    ImageGenerationDisabledError,
    LiveDisabledError,
    ModelNotAllowedError,
    RealtimeTranscriptionDisabledError,
    RealtimeTranscriptionNotSupportedError,
    RealtimeTranslationDisabledError,
    RealtimeTranslationModelNotAllowedError,
    SpeechTranscriptionDisabledError,
    SpeechTranscriptionNotSupportedError,
    StatefulResponsesNotSupportedError,
    TtsDisabledError,
    VoiceConversationDisabledError,
    VoiceConversationModelNotAllowedError,
    WebFetchDisabledError,
    WebFetchUnavailableError,
    WebSearchDisabledError,
    WebSearchRateLimitedError,
    WebSearchUnavailableError,
)
from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.web_search_rate_limit import WEB_SEARCH_LIMIT_PER_MINUTE
from src.infrastructure.gateways.realtime_proxy import RealtimeUpstreamTarget
from src.infrastructure.gateways.slot_policy import wait_for_pool_slot
from src.domain.ports.api_key_repository import ApiKeyRepositoryPort
from src.domain.ports.llm_gateway import LLMGatewayPort
from src.domain.ports.request_log import RequestLogPort
from src.domain.ports.web_fetch import WebFetchPage, WebFetchPort
from src.domain.ports.web_search import WebSearchPort, WebSearchResult

_logger = logging.getLogger(__name__)

# The fixed model names of a Web Search and a Web Fetch Prompt Log; the provider is the operator's choice (ADR-0099).
WEB_SEARCH_LOG_MODEL = "web-search"
WEB_FETCH_LOG_MODEL = "web-fetch"
# A page fetched without a query is cut here, so one page cannot flood the caller (ADR-0099).
WEB_FETCH_MAX_PAGE_CHARS = 20_000


@dataclass(frozen=True)
class TranscriptionReply:
    content: Any
    unused_parameters: tuple[str, ...]


class ApiUseCase:
    def __init__(
        self,
        gateway: LLMGatewayPort,
        api_key_repo: ApiKeyRepositoryPort,
        logger: RequestLogPort,
        web_search_backend: WebSearchPort | None = None,
        web_search_limiter: PerMinuteRateLimiter | None = None,
        web_fetch_backend: WebFetchPort | None = None,
        vcr_auto_selector: VcrAutoSelector | None = None,
        vcr_auto_selection_memory: VcrAutoSelectionMemory | None = None,
        audio_capabilities: AudioCapabilityList | None = None,
    ):
        self.gateway = gateway
        self.vcr_auto_selector = vcr_auto_selector or VcrAutoSelector(gateway)
        self.vcr_auto_selection_memory = vcr_auto_selection_memory or VcrAutoSelectionMemory()
        # With no list, every model has no entry.
        self.audio_capabilities = audio_capabilities or AudioCapabilityList(None)
        self.api_key_repo = api_key_repo
        self.logger = logger
        self.web_search_backend = web_search_backend
        self.web_search_limiter = web_search_limiter or PerMinuteRateLimiter(WEB_SEARCH_LIMIT_PER_MINUTE)
        # Web Fetch has no per-minute limit (ADR-0099).
        self.web_fetch_backend = web_fetch_backend

    async def models(self, auth_context: AuthContext | None = None) -> dict[str, Any]:
        listed = await in_database_thread(self._text_model_list, auth_context)
        return listed if listed is not None else await self.gateway.models()

    def _text_model_list(self, auth_context: AuthContext | None) -> dict[str, Any] | None:
        """The models of the key. None: the key has no list of its own, so it sees those of the gateway."""
        if self._held_personal_key(auth_context):
            return self._openai_model_list(
                self._personal_list_ids(self._text_model_ids(auth_context))
            )
        if auth_context is not None and auth_context.session_id is not None:
            return self._openai_model_list(
                student_list_ids(
                    self.classroom_model_choice(auth_context),
                    self._text_model_ids(auth_context),
                )
            )
        return None

    async def chat_nonstream(
        self,
        req: ChatCompletionRequest,
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        await in_database_thread(self._assert_model_allowed, req.model, auth_context)
        if self._use_vcr_auto_walk(req.model, auth_context):
            return await self._chat_nonstream_vcr_auto(req, api_key, client_ip, auth_context)
        response = await self.gateway.chat_completions_nonstream(req)
        assistant_messages = extract_assistant_messages_for_log(response, CHAT_COMPLETIONS_PATH)
        await store_in_database_thread(
            self._log_request,
            req,
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(response),
            assistant_messages=assistant_messages,
            api_endpoint=CHAT_COMPLETIONS_PATH,
        )
        return response

    async def chat_stream(
        self,
        req: ChatCompletionRequest,
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> AsyncGenerator[bytes, None]:
        await in_database_thread(self._assert_model_allowed, req.model, auth_context)
        if self._use_vcr_auto_walk(req.model, auth_context):
            async for chunk in self._chat_stream_vcr_auto(req, api_key, client_ip, auth_context):
                yield chunk
            return
        tracker = _SseStreamTracker(CHAT_COMPLETIONS_PATH)
        async with aclosing(self.gateway.chat_completions_stream(req)) as stream:
            async for chunk in stream:
                tracker.feed(chunk)
                yield chunk
        await store_in_database_thread(
            self._log_request,
            req,
            api_key,
            client_ip,
            auth_context,
            tracker.usage,
            assistant_messages=tracker.assistant_messages,
            api_endpoint=CHAT_COMPLETIONS_PATH,
        )

    def validate_responses_request(self, body: dict[str, Any]) -> None:
        self._validate_responses_body(body)

    async def responses_create(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        self._validate_responses_body(body)
        await in_database_thread(self._assert_model_allowed, str(body.get("model") or ""), auth_context)
        if self._use_vcr_auto_walk(str(body.get("model") or ""), auth_context):
            return await self._responses_vcr_auto(body, api_key, client_ip, auth_context)
        response = await self.gateway.responses_create(body)
        assistant_messages = extract_assistant_messages_for_log(response, RESPONSES_PATH)
        await store_in_database_thread(
            self._log_responses_request,
            body,
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(response),
            assistant_messages=assistant_messages,
            api_endpoint=RESPONSES_PATH,
        )
        return response

    async def responses_create_stream(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> AsyncGenerator[bytes, None]:
        self._validate_responses_body(body)
        await in_database_thread(self._assert_model_allowed, str(body.get("model") or ""), auth_context)
        if self._use_vcr_auto_walk(str(body.get("model") or ""), auth_context):
            async for chunk in self._responses_stream_vcr_auto(body, api_key, client_ip, auth_context):
                yield chunk
            return
        tracker = _SseStreamTracker(RESPONSES_PATH)
        async with aclosing(self.gateway.responses_create_stream(body)) as stream:
            async for chunk in stream:
                tracker.feed(chunk)
                yield chunk
        await store_in_database_thread(
            self._log_responses_request,
            body,
            api_key,
            client_ip,
            auth_context,
            tracker.usage,
            assistant_messages=tracker.assistant_messages,
            api_endpoint=RESPONSES_PATH,
        )

    async def images_create(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        await in_database_thread(self._assert_image_generation_allowed, auth_context, body.get("model"))
        if self._use_vcr_auto_walk(str(body.get("model") or ""), auth_context):
            return await self._images_vcr_auto(body, api_key, client_ip, auth_context)
        response = await self.gateway.images_create(body)
        await store_in_database_thread(
            self._log_images_request,
            body,
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(response),
            response,
            api_endpoint=IMAGES_PATH,
        )
        return response

    async def images_create_stream(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> AsyncGenerator[bytes, None]:
        await in_database_thread(self._assert_image_generation_allowed, auth_context, body.get("model"))
        if self._use_vcr_auto_walk(str(body.get("model") or ""), auth_context):
            async for chunk in self._images_stream_vcr_auto(body, api_key, client_ip, auth_context):
                yield chunk
            return
        tracker = _ImageSseStreamTracker()
        async with aclosing(self.gateway.images_create_stream(body)) as stream:
            async for chunk in stream:
                tracker.feed(chunk)
                yield chunk
        await store_in_database_thread(
            self._log_images_request,
            body,
            api_key,
            client_ip,
            auth_context,
            tracker.usage,
            tracker.last_response,
            api_endpoint=IMAGES_PATH,
        )

    async def images_models(
        self,
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        del api_key, client_ip
        return await in_database_thread(
            self._shelf_list_or_refuse, auth_context, IMAGE_SHELF_KEY, ImageGenerationDisabledError
        )

    async def embeddings_create(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        await in_database_thread(self._assert_embeddings_allowed, auth_context, body.get("model"))
        if self._use_vcr_auto_walk(str(body.get("model") or ""), auth_context):
            return await self._embeddings_vcr_auto(body, api_key, client_ip, auth_context)
        response = await self.gateway.embeddings_create(body)
        await store_in_database_thread(
            self._log_embeddings_request,
            body,
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(response),
        )
        return response

    async def _embeddings_vcr_auto(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> dict[str, Any]:
        walker = VcrAutoWalk()

        async def call(model_id: str) -> dict[str, Any]:
            return await self.gateway.embeddings_create({**body, "model": model_id})

        # Only the first model: vectors of different models cannot be compared (ADR 0121).
        model_ids = await in_database_thread(self._shelf_model_ids, auth_context, EMBEDDINGS_SHELF_KEY)
        hit = await walker.run(model_ids[:1], call)
        await store_in_database_thread(
            self._log_embeddings_request,
            {**body, "model": hit.model_id},
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(hit.value),
        )
        return hit.value

    async def embeddings_models(
        self,
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        del api_key, client_ip
        return await in_database_thread(
            self._shelf_list_or_refuse, auth_context, EMBEDDINGS_SHELF_KEY, EmbeddingsDisabledError
        )

    async def web_search(
        self,
        queries: list[str],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        await in_database_thread(self._assert_web_access_allowed, auth_context)
        if self.web_search_backend is None:
            raise WebSearchUnavailableError()
        # After both refusals: a search that cannot run does not spend the key's minute.
        if not self.web_search_limiter.allow(api_key or ""):
            raise WebSearchRateLimitedError()
        results = await self.web_search_backend.search(queries)
        await store_in_database_thread(
            self._log_summarised_call,
            WEB_SEARCH_LOG_MODEL,
            "\n".join(queries),
            _web_search_reply_summary(results),
            None,
            WEB_SEARCH_PATH,
            api_key,
            client_ip,
            auth_context,
        )
        return {
            "results": [
                {
                    "query": result.query,
                    "title": result.title,
                    "url": result.url,
                    "text": result.text,
                }
                for result in results
            ]
        }

    async def web_fetch(
        self,
        urls: list[str],
        query: str | None,
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        await in_database_thread(self._assert_web_access_allowed, auth_context, WebFetchDisabledError)
        if self.web_fetch_backend is None:
            raise WebFetchUnavailableError()
        pages = await self.web_fetch_backend.fetch(urls, query)
        answers = [_web_fetch_page_answer(page) for page in pages]
        await store_in_database_thread(
            self._log_summarised_call,
            WEB_FETCH_LOG_MODEL,
            "\n".join(urls),
            _web_fetch_reply_summary(answers),
            None,
            WEB_FETCH_PATH,
            api_key,
            client_ip,
            auth_context,
        )
        return {"results": [asdict(answer) for answer in answers]}

    async def speech_models(
        self,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        return await in_database_thread(self._shelf_student_list, auth_context, SPEECH_SHELF_KEY)

    async def transcription_models(
        self,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        return await in_database_thread(self._shelf_student_list, auth_context, SPEECH_TRANSCRIPTION_SHELF_KEY)

    async def live_models(
        self,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        return await in_database_thread(self._shelf_student_list, auth_context, LIVE_SHELF_KEY)

    def assert_live_allowed(self, auth_context: AuthContext | None, model_id: Any) -> None:
        self._assert_shelf_allowed(auth_context, LIVE_SHELF_KEY, model_id, LiveDisabledError)

    def live_shelf_model_ids(self, auth_context: AuthContext | None) -> list[str]:
        return self._shelf_model_ids(auth_context, LIVE_SHELF_KEY)

    async def realtime_models(
        self,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        return await in_database_thread(self._shelf_student_list, auth_context, REALTIME_SHELF_KEY)

    def assert_realtime_allowed(self, auth_context: AuthContext | None, model_id: Any) -> None:
        choice = self.classroom_model_choice(auth_context)
        self._assert_relayed_session_allowed(
            auth_context,
            REALTIME_SHELF_KEY,
            model_id,
            disabled=lambda: VoiceConversationDisabledError(choice),
            not_allowed=lambda: VoiceConversationModelNotAllowedError(choice),
        )

    def realtime_shelf_model_ids(self, auth_context: AuthContext | None) -> list[str]:
        return self._shelf_model_ids(auth_context, REALTIME_SHELF_KEY)

    async def realtime_transcription_models(
        self,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        return await in_database_thread(self._shelf_student_list, auth_context, REALTIME_TRANSCRIPTION_SHELF_KEY)

    def realtime_transcription_shelf_model_ids(self, auth_context: AuthContext | None) -> list[str]:
        return self._shelf_model_ids(auth_context, REALTIME_TRANSCRIPTION_SHELF_KEY)

    async def realtime_translation_models(
        self,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        return await in_database_thread(self._shelf_student_list, auth_context, REALTIME_TRANSLATION_SHELF_KEY)

    def assert_realtime_translation_allowed(self, auth_context: AuthContext | None, model_id: Any) -> None:
        self._assert_relayed_session_allowed(
            auth_context,
            REALTIME_TRANSLATION_SHELF_KEY,
            model_id,
            disabled=RealtimeTranslationDisabledError,
            not_allowed=lambda: RealtimeTranslationModelNotAllowedError(self.classroom_model_choice(auth_context)),
        )

    def realtime_translation_shelf_model_ids(self, auth_context: AuthContext | None) -> list[str]:
        return self._shelf_model_ids(auth_context, REALTIME_TRANSLATION_SHELF_KEY)

    def _assert_relayed_session_allowed(
        self,
        auth_context: AuthContext | None,
        shelf_key: str,
        model_id: Any,
        *,
        disabled: Callable[[], Exception],
        not_allowed: Callable[[], Exception],
    ) -> None:
        """The rules of each shelf, with the refusals of the feature."""
        try:
            self._assert_shelf_allowed(auth_context, shelf_key, model_id, disabled)
        except ModelNotAllowedError:
            raise not_allowed() from None

    async def decision_models(
        self,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        return await in_database_thread(self._shelf_student_list, auth_context, DECISION_SHELF_KEY)

    def _openai_model_list(self, model_ids: list[str]) -> dict[str, Any]:
        return {
            "object": "list",
            "data": [{"id": model_id, "object": "model"} for model_id in model_ids],
        }

    def _personal_list_ids(self, shelf_ids: list[str]) -> list[str]:
        if not shelf_ids:
            return []
        rest = [model_id for model_id in shelf_ids if model_id != VCR_AUTO_MODEL_ID]
        return [VCR_AUTO_MODEL_ID, *rest]

    def _shelf_list_or_refuse(
        self,
        auth_context: AuthContext | None,
        shelf_key: str,
        empty_error: type[Exception],
    ) -> dict[str, Any]:
        """The shared shelf list, except that a Classroom API Key with an empty shelf is refused."""
        ids = self._shelf_model_ids(auth_context, shelf_key)
        if not ids and not self._is_personal_api_key(auth_context):
            raise empty_error()
        return self._student_list_from_shelf(auth_context, ids)

    def _shelf_student_list(self, auth_context: AuthContext | None, shelf_key: str) -> dict[str, Any]:
        return self._student_list_from_shelf(auth_context, self._shelf_model_ids(auth_context, shelf_key))

    def _student_list_from_shelf(self, auth_context: AuthContext | None, ids: list[str]) -> dict[str, Any]:
        if self._held_personal_key(auth_context):
            return self._openai_model_list(self._personal_list_ids(ids))
        if self._is_personal_api_key(auth_context):
            return self._openai_model_list(ids)
        if auth_context is None or auth_context.session_id is None:
            return self._openai_model_list([])
        return self._openai_model_list(
            student_list_ids(self.classroom_model_choice(auth_context), ids)
        )

    async def audio_speech_stream(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
        on_request: Callable[[AdjustedAudioRequest], None] = lambda _adjusted: None,
    ) -> AsyncGenerator[bytes, None]:
        """Stream the sound.

        `on_request` gets the request for each model just before the router tries that model.
        Its last call before the first sound is thus about the model that answers.
        """
        if self._use_vcr_auto_walk(str(body.get("model") or ""), auth_context):
            async with aclosing(
                self._audio_speech_stream_vcr_auto(body, api_key, client_ip, auth_context, on_request)
            ) as stream:
                async for chunk in stream:
                    yield chunk
            return
        byte_count = 0
        adjusted = adjust_speech_request(body, self.audio_capabilities)
        on_request(adjusted)
        async with aclosing(self.gateway.audio_speech_create_stream(adjusted.request)) as stream:
            async for chunk in stream:
                byte_count += len(chunk)
                yield chunk
        await store_in_database_thread(
            self._log_tts_request,
            body,
            api_key,
            client_ip,
            auth_context,
            byte_count,
            api_endpoint=AUDIO_SPEECH_PATH,
        )

    def _assert_image_generation_allowed(
        self,
        auth_context: AuthContext | None,
        model_id: Any,
    ) -> None:
        self._assert_shelf_allowed(
            auth_context,
            IMAGE_SHELF_KEY,
            model_id,
            ImageGenerationDisabledError,
        )

    def _assert_embeddings_allowed(
        self,
        auth_context: AuthContext | None,
        model_id: Any,
    ) -> None:
        self._assert_shelf_allowed(
            auth_context,
            EMBEDDINGS_SHELF_KEY,
            model_id,
            EmbeddingsDisabledError,
        )

    def _assert_web_access_allowed(
        self,
        auth_context: AuthContext | None,
        refusal: type[WebSearchDisabledError | WebFetchDisabledError] = WebSearchDisabledError,
    ) -> None:
        # A switch on the sitting, not a shelf: there is no Model ID to check.
        # The same switch governs Web Fetch, which passes its own refusal (ADR-0099).
        if self._is_personal_api_key(auth_context):
            return
        checker = getattr(self.api_key_repo, "is_web_search_enabled", None)
        if auth_context is None or not callable(checker) or not checker(auth_context.session_id):
            raise refusal()

    def _assert_tts_allowed(self, auth_context: AuthContext | None, model_id: Any) -> None:
        self._assert_shelf_allowed(
            auth_context,
            SPEECH_SHELF_KEY,
            model_id,
            TtsDisabledError,
        )

    def _use_vcr_auto_walk(self, model_id: Any, auth_context: AuthContext | None) -> bool:
        return model_id == VCR_AUTO_MODEL_ID and auth_context is not None

    def _assert_model_allowed(self, model_id: str, auth_context: AuthContext | None) -> None:
        if self._held_personal_key(auth_context):
            self._assert_holder_shelf(
                self._text_model_ids(auth_context),
                model_id,
                ModelNotAllowedError,
            )
            return
        if self._classroom_session(auth_context) and not choice_accepts_model(
            self.classroom_model_choice(auth_context),
            model_id,
            self._text_model_ids(auth_context),
        ):
            raise ModelNotAllowedError()
        if self._use_vcr_auto_walk(model_id, auth_context):
            if not self._text_model_ids(auth_context):
                raise ModelNotAllowedError()
            return
        if auth_context is None or auth_context.session_id is None:
            return
        getter = getattr(self.api_key_repo, "get_session_model_allowlist", None)
        if not callable(getter):
            return
        if not is_model_allowed(model_id, getter(auth_context.session_id)):
            raise ModelNotAllowedError()

    async def validate_model_allowed(
        self,
        model_id: str,
        auth_context: AuthContext | None = None,
    ) -> None:
        await in_database_thread(self._assert_model_allowed, model_id, auth_context)

    async def validate_audio_speech_request(
        self,
        body: dict[str, Any],
        auth_context: AuthContext | None = None,
    ) -> None:
        await in_database_thread(self._assert_tts_allowed, auth_context, body.get("model"))
        if not self._use_vcr_auto_walk(str(body.get("model") or ""), auth_context):
            self._prepare_audio_speech_body(body)

    def _prepare_audio_speech_body(self, body: dict[str, Any]) -> None:
        prepare = getattr(self.gateway, "prepare_audio_speech_body", None)
        if callable(prepare):
            prepare(body)

    async def audio_transcriptions_create(
        self,
        fields: dict[str, Any],
        requests: dict[str, AdjustedAudioRequest],
        file: tuple[str, bytes, str | None],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> TranscriptionReply:
        """`requests` comes from audio_transcription_requests."""
        if self._use_vcr_auto_walk(str(fields.get("model") or ""), auth_context):
            return await self._transcriptions_vcr_auto(
                fields, requests, file, api_key, client_ip, auth_context
            )
        [adjusted] = requests.values()
        response = await self.gateway.audio_transcriptions_create(adjusted.request, file)
        await store_in_database_thread(
            self._log_transcription_request,
            fields,
            file[0],
            api_key,
            client_ip,
            auth_context,
            transcript_text=str(response.get("text") or "") if isinstance(response, dict) else "",
            api_endpoint=AUDIO_TRANSCRIPTIONS_PATH,
        )
        return TranscriptionReply(response, adjusted.unused_parameters)

    async def audio_transcriptions_create_stream(
        self,
        fields: dict[str, Any],
        requests: dict[str, AdjustedAudioRequest],
        file: tuple[str, bytes, str | None],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> AsyncGenerator[bytes, None]:
        """`requests` comes from audio_transcription_requests."""
        if self._use_vcr_auto_walk(str(fields.get("model") or ""), auth_context):
            async for chunk in self._transcriptions_stream_vcr_auto(
                fields, requests, file, api_key, client_ip, auth_context
            ):
                yield chunk
            return
        chunks: list[bytes] = []
        [adjusted] = requests.values()
        async with aclosing(
            self.gateway.audio_transcriptions_create_stream(adjusted.request, file)
        ) as stream:
            async for chunk in stream:
                chunks.append(chunk)
                yield chunk
        await store_in_database_thread(
            self._log_transcription_request,
            fields,
            file[0],
            api_key,
            client_ip,
            auth_context,
            transcript_text=_transcript_text_from_stream_chunks(chunks),
            api_endpoint=AUDIO_TRANSCRIPTIONS_PATH,
        )

    async def audio_transcription_requests(
        self,
        fields: dict[str, Any],
        auth_context: AuthContext | None = None,
    ) -> dict[str, AdjustedAudioRequest]:
        """Check a File Transcription, and adjust it for each model that it may use, in walk order.

        The caller sends exactly these requests. A refusal thus always comes before the reply starts:
        it does not depend on which model is free, or on a later refresh of the Audio Capability List.
        """
        model_ids = await in_database_thread(self._speech_transcription_walk, auth_context, fields.get("model"))
        if not self._use_vcr_auto_walk(fields.get("model"), auth_context):
            self._prepare_audio_transcriptions_fields(fields)
        return adjust_for_walk(
            model_ids,
            lambda candidate: adjust_transcription_request(
                {**fields, "model": candidate}, candidate.partition("@")[0], self.audio_capabilities
            ),
        )

    def _speech_transcription_walk(self, auth_context: AuthContext | None, model_id: Any) -> list[str]:
        """Check the model of a File Transcription, and give the models that it may use, in walk order."""
        self._assert_speech_transcription_allowed(auth_context, model_id)
        if self._use_vcr_auto_walk(model_id, auth_context):
            return self._shelf_model_ids(auth_context, SPEECH_TRANSCRIPTION_SHELF_KEY)
        return [str(model_id or "")]

    def _assert_speech_transcription_allowed(
        self,
        auth_context: AuthContext | None,
        model_id: Any,
    ) -> None:
        self._assert_shelf_allowed(
            auth_context,
            SPEECH_TRANSCRIPTION_SHELF_KEY,
            model_id,
            SpeechTranscriptionDisabledError,
        )

    def _assert_realtime_transcription_allowed(
        self,
        auth_context: AuthContext | None,
        model_id: Any,
    ) -> None:
        self._assert_shelf_allowed(
            auth_context,
            REALTIME_TRANSCRIPTION_SHELF_KEY,
            model_id,
            RealtimeTranscriptionDisabledError,
        )

    def _assert_shelf_allowed(
        self,
        auth_context: AuthContext | None,
        shelf_key: str,
        model_id: Any,
        disabled_error: Callable[[], Exception],
    ) -> None:
        if self._held_personal_key(auth_context):
            self._assert_holder_shelf(
                self._shelf_model_ids(auth_context, shelf_key),
                model_id,
                disabled_error,
            )
            return
        if self._is_personal_api_key(auth_context):
            if self._use_vcr_auto_walk(model_id, auth_context) and not self._shelf_model_ids(
                auth_context, shelf_key
            ):
                raise disabled_error()
            return
        ids = self._shelf_model_ids(auth_context, shelf_key)
        if not ids:
            raise disabled_error()
        if self._classroom_session(auth_context) and not choice_accepts_model(
            self.classroom_model_choice(auth_context),
            model_id,
            ids,
        ):
            raise ModelNotAllowedError()
        if self._use_vcr_auto_walk(model_id, auth_context):
            return
        if not isinstance(model_id, str) or model_id not in ids:
            raise ModelNotAllowedError()

    def _holder_template(self, auth_context: AuthContext | None) -> list[Any] | None:
        if auth_context is None or auth_context.user_id is None:
            return None
        getter = getattr(self.api_key_repo, "get_router_model_template", None)
        if not callable(getter):
            return None
        return getter(auth_context.user_id)

    def _shelf_model_ids(self, auth_context: AuthContext | None, shelf_key: str) -> list[str]:
        if self._is_personal_api_key(auth_context):
            return shelf_model_ids(self._holder_template(auth_context), shelf_key)
        if auth_context is None or auth_context.session_id is None:
            return []
        getter = getattr(self.api_key_repo, "get_shelf_model_ids", None)
        if not callable(getter):
            return []
        ids = getter(auth_context.session_id, shelf_key) or []
        return [model_id for model_id in ids if isinstance(model_id, str) and model_id]

    def _text_model_ids(self, auth_context: AuthContext | None) -> list[str]:
        if self._is_personal_api_key(auth_context):
            return shelf_model_ids(self._holder_template(auth_context), TEXT_SHELF_KEY)
        if auth_context is None or auth_context.session_id is None:
            return []
        getter = getattr(self.api_key_repo, "get_session_model_allowlist", None)
        if not callable(getter):
            return []
        ids = getter(auth_context.session_id) or []
        return [model_id for model_id in ids if isinstance(model_id, str) and model_id]

    async def _vcr_auto_text_walk(
        self,
        auth_context: AuthContext | None,
        last_user_text: str,
    ) -> tuple[list[str], TierSelection | None]:
        """The text-shelf walk for a vcr-auto chat or Responses call, and the tier chosen.

        The selection is None whenever selection did not run or failed; the walk then
        keeps document order.
        """
        model_ids, document, choice = await in_database_thread(self._text_walk_documents, auth_context)
        tiers = selection_tiers(document, choice)
        if not tiers:
            return model_ids, None
        selection = await self._remembered_selection(auth_context, document, tiers, last_user_text)
        if selection is None:
            return model_ids, None
        return tier_ordered_walk(document, model_ids, selection.tier_id), selection

    def _text_walk_documents(
        self, auth_context: AuthContext | None
    ) -> tuple[list[str], list[Any] | None, str | None]:
        """The text shelf, then the document and the choice of `_selection_document`."""
        return self._text_model_ids(auth_context), *self._selection_document(auth_context)

    async def _remembered_selection(
        self,
        auth_context: AuthContext | None,
        document: list[Any] | None,
        tiers: list[AutoTier],
        last_user_text: str,
    ) -> TierSelection | None:
        """One question, one selection: reuse this key's choice for the same last user message.

        A failed selection is not remembered, so the next call asks again.
        """
        memory_key = None
        if auth_context is not None and auth_context.api_key_id is not None:
            memory_key = str(auth_context.api_key_id)
        all_tiers = auto_tiers(document)
        if memory_key is not None:
            remembered = self.vcr_auto_selection_memory.recall(memory_key, last_user_text, all_tiers)
            if remembered is not None:
                return remembered
        answer = await self.vcr_auto_selector.select(selector_shelf_ids(document), tiers, last_user_text)
        selection = answer.selection
        # Before the store: a second call with the same question then finds it without a wait.
        if selection is not None and memory_key is not None:
            self.vcr_auto_selection_memory.remember(memory_key, last_user_text, all_tiers, selection)
        await store_in_database_thread(self._record_selector_usage, auth_context, answer)
        return selection

    def _record_selector_usage(self, auth_context: AuthContext | None, answer: SelectorAnswer) -> None:
        """One Selector Usage per selector reply that reports tokens (ADR-0097).

        An empty usage block, or one whose total is zero, reports no tokens and adds nothing.

        Written at selection time, so a walk with no output does not lose it. Never a
        Prompt Log. A record that cannot be stored must not fail the call it serves.
        """
        if answer.model_id is None or answer.usage is None:
            return
        usage = _usage_from_raw_usage(answer.usage)
        if usage["total_tokens"] <= 0:
            return
        try:
            self._record_token_usage(auth_context, answer.model_id, usage, SELECTOR_USAGE_ENDPOINT)
        except Exception:
            _logger.exception("Selector Usage write failed for %s", answer.model_id)

    def _selection_document(
        self, auth_context: AuthContext | None
    ) -> tuple[list[Any] | None, str | None]:
        """The document whose Auto Tiers order the walk, and its Classroom Model Choice.

        A Personal API Key uses its holder's Router Model Template, which always walks as
        Automatic Models; a Classroom API Key uses its sitting's document and choice.
        """
        if self._is_personal_api_key(auth_context):
            return self._holder_template(auth_context), AUTOMATIC_MODELS
        choice = self.classroom_model_choice(auth_context)
        getter = getattr(self.api_key_repo, "get_session_chat_language_models", None)
        if choice != AUTOMATIC_MODELS or not callable(getter):
            return None, choice
        return getter(auth_context.session_id), choice

    async def _chat_nonstream_vcr_auto(
        self,
        req: ChatCompletionRequest,
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> dict[str, Any]:
        walker = VcrAutoWalk(public_model=VCR_AUTO_MODEL_ID)

        async def call(model_id: str) -> dict[str, Any]:
            return await self.gateway.chat_completions_nonstream(replace(req, model=model_id))

        model_ids, selection = await self._vcr_auto_text_walk(
            auth_context, last_user_text_from_chat(req.messages)
        )
        hit = await walker.run(model_ids, call)
        await store_in_database_thread(
            self._log_request,
            replace(req, model=hit.model_id),
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(hit.value),
            assistant_messages=extract_assistant_messages_for_log(hit.value, CHAT_COMPLETIONS_PATH),
            api_endpoint=CHAT_COMPLETIONS_PATH,
            selection=selection,
        )
        return stamp_reply_model(hit.value, VCR_AUTO_MODEL_ID)

    async def _chat_stream_vcr_auto(
        self,
        req: ChatCompletionRequest,
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> AsyncGenerator[bytes, None]:
        walker = VcrAutoWalk(public_model=VCR_AUTO_MODEL_ID, rewrite_sse=True)
        tracker = _SseStreamTracker(CHAT_COMPLETIONS_PATH)

        def open_stream(model_id: str) -> AsyncGenerator[bytes, None]:
            return self.gateway.chat_completions_stream(replace(req, model=model_id))

        model_ids, selection = await self._vcr_auto_text_walk(
            auth_context, last_user_text_from_chat(req.messages)
        )
        async for chunk in walker.stream(model_ids, open_stream):
            tracker.feed(chunk)
            yield chunk
        if walker.model_id is None:
            return
        await store_in_database_thread(
            self._log_request,
            replace(req, model=walker.model_id),
            api_key,
            client_ip,
            auth_context,
            tracker.usage,
            assistant_messages=tracker.assistant_messages,
            api_endpoint=CHAT_COMPLETIONS_PATH,
            selection=selection,
        )

    async def _responses_vcr_auto(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> dict[str, Any]:
        walker = VcrAutoWalk(public_model=VCR_AUTO_MODEL_ID)

        async def call(model_id: str) -> dict[str, Any]:
            return await self.gateway.responses_create({**body, "model": model_id})

        model_ids, selection = await self._vcr_auto_text_walk(
            auth_context, last_user_text_from_responses(body)
        )
        hit = await walker.run(model_ids, call)
        logged = {**body, "model": hit.model_id}
        await store_in_database_thread(
            self._log_responses_request,
            logged,
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(hit.value),
            assistant_messages=extract_assistant_messages_for_log(hit.value, RESPONSES_PATH),
            api_endpoint=RESPONSES_PATH,
            selection=selection,
        )
        return stamp_reply_model(hit.value, VCR_AUTO_MODEL_ID)

    async def _responses_stream_vcr_auto(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> AsyncGenerator[bytes, None]:
        walker = VcrAutoWalk(public_model=VCR_AUTO_MODEL_ID, rewrite_sse=True)
        tracker = _SseStreamTracker(RESPONSES_PATH)

        def open_stream(model_id: str) -> AsyncGenerator[bytes, None]:
            return self.gateway.responses_create_stream({**body, "model": model_id})

        model_ids, selection = await self._vcr_auto_text_walk(
            auth_context, last_user_text_from_responses(body)
        )
        async for chunk in walker.stream(model_ids, open_stream):
            tracker.feed(chunk)
            yield chunk
        if walker.model_id is None:
            return
        await store_in_database_thread(
            self._log_responses_request,
            {**body, "model": walker.model_id},
            api_key,
            client_ip,
            auth_context,
            tracker.usage,
            assistant_messages=tracker.assistant_messages,
            api_endpoint=RESPONSES_PATH,
            selection=selection,
        )

    async def _images_vcr_auto(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> dict[str, Any]:
        walker = VcrAutoWalk()

        async def call(model_id: str) -> dict[str, Any]:
            return await self.gateway.images_create({**body, "model": model_id})

        model_ids = await in_database_thread(self._shelf_model_ids, auth_context, IMAGE_SHELF_KEY)
        hit = await walker.run(model_ids, call)
        await store_in_database_thread(
            self._log_images_request,
            {**body, "model": hit.model_id},
            api_key,
            client_ip,
            auth_context,
            _usage_from_response(hit.value),
            hit.value,
            api_endpoint=IMAGES_PATH,
        )
        return hit.value

    async def _images_stream_vcr_auto(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> AsyncGenerator[bytes, None]:
        walker = VcrAutoWalk()
        tracker = _ImageSseStreamTracker()

        def open_stream(model_id: str) -> AsyncGenerator[bytes, None]:
            return self.gateway.images_create_stream({**body, "model": model_id})

        model_ids = await in_database_thread(self._shelf_model_ids, auth_context, IMAGE_SHELF_KEY)
        async for chunk in walker.stream(model_ids, open_stream):
            tracker.feed(chunk)
            yield chunk
        if walker.model_id is None:
            return
        await store_in_database_thread(
            self._log_images_request,
            {**body, "model": walker.model_id},
            api_key,
            client_ip,
            auth_context,
            tracker.usage,
            tracker.last_response,
            api_endpoint=IMAGES_PATH,
        )

    async def _audio_speech_stream_vcr_auto(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        on_request: Callable[[AdjustedAudioRequest], None],
    ) -> AsyncGenerator[bytes, None]:
        walker = VcrAutoWalk()
        byte_count = 0

        def open_stream(model_id: str) -> AsyncGenerator[bytes, None]:
            adjusted = requests[model_id]
            on_request(adjusted)
            return self.gateway.audio_speech_create_stream(adjusted.request)

        requests = adjust_for_walk(
            await in_database_thread(self._shelf_model_ids, auth_context, SPEECH_SHELF_KEY),
            lambda model_id: adjust_speech_request({**body, "model": model_id}, self.audio_capabilities),
        )
        async with aclosing(walker.stream(list(requests), open_stream)) as stream:
            async for chunk in stream:
                byte_count += len(chunk)
                yield chunk
        if walker.model_id is None:
            return
        await store_in_database_thread(
            self._log_tts_request,
            {**body, "model": walker.model_id},
            api_key,
            client_ip,
            auth_context,
            byte_count,
            api_endpoint=AUDIO_SPEECH_PATH,
        )

    async def _transcriptions_vcr_auto(
        self,
        fields: dict[str, Any],
        requests: dict[str, AdjustedAudioRequest],
        file: tuple[str, bytes, str | None],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> TranscriptionReply:
        walker = VcrAutoWalk()

        async def call(model_id: str) -> TranscriptionReply:
            adjusted = requests[model_id]
            content = await self.gateway.audio_transcriptions_create(adjusted.request, file)
            return TranscriptionReply(content, adjusted.unused_parameters)

        hit = await walker.run(list(requests), call)
        reply: TranscriptionReply = hit.value
        response = reply.content if isinstance(reply.content, dict) else {}
        await store_in_database_thread(
            self._log_transcription_request,
            {**fields, "model": hit.model_id},
            file[0],
            api_key,
            client_ip,
            auth_context,
            transcript_text=str(response.get("text") or ""),
            api_endpoint=AUDIO_TRANSCRIPTIONS_PATH,
        )
        return reply

    async def _transcriptions_stream_vcr_auto(
        self,
        fields: dict[str, Any],
        requests: dict[str, AdjustedAudioRequest],
        file: tuple[str, bytes, str | None],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> AsyncGenerator[bytes, None]:
        walker = VcrAutoWalk()
        chunks: list[bytes] = []

        def open_stream(model_id: str) -> AsyncGenerator[bytes, None]:
            return self.gateway.audio_transcriptions_create_stream(requests[model_id].request, file)

        async for chunk in walker.stream(list(requests), open_stream):
            chunks.append(chunk)
            yield chunk
        if walker.model_id is None:
            return
        await store_in_database_thread(
            self._log_transcription_request,
            {**fields, "model": walker.model_id},
            file[0],
            api_key,
            client_ip,
            auth_context,
            transcript_text=_transcript_text_from_stream_chunks(chunks),
            api_endpoint=AUDIO_TRANSCRIPTIONS_PATH,
        )

    async def _decisions_vcr_auto(
        self,
        body: dict[str, Any],
        auth_context: AuthContext | None,
    ) -> tuple[str, dict[str, Any]]:
        walker = VcrAutoWalk()

        async def call(model_id: str) -> dict[str, Any]:
            return await self.gateway.decisions_create({**body, "model": model_id})

        model_ids = await in_database_thread(self._shelf_model_ids, auth_context, DECISION_SHELF_KEY)
        hit = await walker.run(model_ids, call)
        return hit.model_id, hit.value

    async def decisions_create(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None = None,
        auth_context: AuthContext | None = None,
    ) -> dict[str, Any]:
        # The one place a Decision Request is cut down; every later step only replaces model.
        decision_body = {
            "model": body.get("model"),
            "state": body.get("state"),
            "questions": body.get("questions"),
        }
        model_id = decision_body["model"]
        await in_database_thread(
            self._assert_shelf_allowed, auth_context, DECISION_SHELF_KEY, model_id, DecisionDisabledError
        )
        if self._use_vcr_auto_walk(model_id, auth_context):
            model_id, response = await self._decisions_vcr_auto(decision_body, auth_context)
        else:
            response = await self.gateway.decisions_create(decision_body)
        await store_in_database_thread(
            self._log_decision_request,
            {**decision_body, "model": model_id},
            response,
            api_key,
            client_ip,
            auth_context,
        )
        return response

    def _is_personal_api_key(self, auth_context: AuthContext | None) -> bool:
        return auth_context is not None and auth_context.session_id is None

    def _assert_holder_shelf(
        self,
        shelf_ids: list[str],
        model_id: Any,
        empty_error: Callable[[], Exception],
    ) -> None:
        if not shelf_ids:
            raise empty_error()
        if model_id == VCR_AUTO_MODEL_ID:
            return
        if not isinstance(model_id, str) or model_id not in shelf_ids:
            raise ModelNotAllowedError()

    def _held_personal_key(self, auth_context: AuthContext | None) -> bool:
        return (
            auth_context is not None
            and auth_context.session_id is None
            and auth_context.user_id is not None
        )

    def _classroom_session(self, auth_context: AuthContext | None) -> bool:
        return (
            auth_context is not None
            and auth_context.session_id is not None
            and callable(getattr(self.api_key_repo, "get_classroom_model_choice", None))
        )

    def classroom_model_choice(self, auth_context: AuthContext | None) -> str | None:
        """The Classroom Model Choice of the sitting. None: a Personal API Key, or a sitting with no choice yet."""
        if not self._classroom_session(auth_context):
            return None
        return self.api_key_repo.get_classroom_model_choice(auth_context.session_id)

    async def open_realtime(
        self,
        model_id: str,
        auth_context: AuthContext | None = None,
    ) -> tuple[RealtimeUpstreamTarget, Callable[[], Awaitable[None]] | None, str]:
        model_ids = await in_database_thread(self._realtime_transcription_walk, auth_context, model_id)
        if not self._use_vcr_auto_walk(model_id, auth_context):
            return await self.validate_realtime_request(model_id, auth_context), None, model_id
        if not model_ids:
            raise RealtimeTranscriptionDisabledError()
        model_ids = [candidate for candidate in model_ids if is_openai_model(candidate)]
        if not model_ids:
            raise RealtimeTranscriptionNotSupportedError()
        lease = getattr(self.gateway, "lease_realtime", None)
        if not callable(lease):
            raise SpeechTranscriptionNotSupportedError("此 gateway 不支援 realtime transcription")
        walker = VcrAutoWalk()

        async def call(candidate: str) -> tuple[RealtimeUpstreamTarget, Callable[[], Awaitable[None]]]:
            return await lease(candidate, wait=wait_for_pool_slot.get())

        hit = await walker.run(model_ids, call)
        target, release = hit.value
        return target, release, hit.model_id

    def _realtime_transcription_walk(self, auth_context: AuthContext | None, model_id: str) -> list[str]:
        """Check the model of the captions, and give the models that they may use, in walk order."""
        self._assert_realtime_transcription_allowed(auth_context, model_id)
        if self._use_vcr_auto_walk(model_id, auth_context):
            return self._shelf_model_ids(auth_context, REALTIME_TRANSCRIPTION_SHELF_KEY)
        return [model_id]

    async def validate_realtime_request(
        self,
        model_id: str,
        auth_context: AuthContext | None = None,
    ) -> RealtimeUpstreamTarget:
        await in_database_thread(self._assert_realtime_transcription_allowed, auth_context, model_id)
        if not is_openai_model(model_id):
            raise RealtimeTranscriptionNotSupportedError()
        resolve = getattr(self.gateway, "resolve_realtime", None)
        if not callable(resolve):
            raise SpeechTranscriptionNotSupportedError(
                "此 gateway 不支援 realtime transcription"
            )
        return resolve(model_id)

    def log_realtime_transcription(
        self,
        model_id: str,
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        transcript_text: str,
    ) -> None:
        """Log captions that ended. A failure goes only to the server log: the program still needs its reason."""
        try:
            self._log_transcription_request(
                {"model": model_id},
                "realtime",
                api_key,
                client_ip,
                auth_context,
                transcript_text=transcript_text,
                api_endpoint=REALTIME_PATH,
            )
        except Exception:
            _logger.exception("The log of captions failed for %s", model_id)

    def log_relayed_session(
        self,
        api_endpoint: str,
        model_id: str,
        messages: list[dict[str, Any]],
        client_ip: str | None,
        auth_context: AuthContext,
    ) -> None:
        """Store the Prompt Log of one relayed session that ended. A failure goes only to the server log.

        Its Token Usage is not recorded here. It has no line in the request log file: that file
        keeps the words also when the sitting has its Prompt Logs switched off.
        """
        try:
            self._store_prompt_log(
                auth_context, messages, model_id, "ok", client_ip, None, None, api_endpoint, None
            )
        except Exception:
            _logger.exception("Prompt log write failed for %s on %s", model_id, api_endpoint)

    def _prepare_audio_transcriptions_fields(self, fields: dict[str, Any]) -> None:
        prepare = getattr(self.gateway, "prepare_audio_transcriptions_fields", None)
        if callable(prepare):
            prepare(fields)

    def _log_transcription_request(
        self,
        fields: dict[str, Any],
        filename: str,
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        transcript_text: str,
        api_endpoint: str = AUDIO_TRANSCRIPTIONS_PATH,
    ) -> None:
        model = fields.get("model")
        model_name = model if isinstance(model, str) else "N/A"
        filename_text = filename or "audio"
        messages = [{"role": "user", "content": f"[audio file: {filename_text}]"}]
        assistant_messages = (
            [{"role": "assistant", "content": transcript_text}] if transcript_text else []
        )
        is_valid, teacher_name, auth_context = self._auth_for_log(api_key, auth_context)
        self.logger.log_validation_result(
            teacher_name=teacher_name,
            api_key=api_key or "未提供",
            model=model_name,
            messages=messages,
            is_valid=is_valid,
            client_ip=client_ip,
        )
        self._log_prompt(
            auth_context,
            messages,
            model_name,
            "ok" if is_valid else "rejected",
            client_ip,
            None,
            assistant_messages=assistant_messages,
            api_endpoint=api_endpoint,
        )

    def _validate_responses_body(self, body: dict[str, Any]) -> None:
        previous_response_id = body.get("previous_response_id")
        if previous_response_id not in (None, ""):
            raise StatefulResponsesNotSupportedError()

    def _log_responses_request(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        usage: dict[str, int] | None,
        assistant_messages: list[dict[str, Any]] | None = None,
        api_endpoint: str = RESPONSES_PATH,
        selection: TierSelection | None = None,
    ) -> None:
        model = body.get("model")
        model_name = model if isinstance(model, str) else "N/A"
        messages = _responses_input_for_log(body)
        is_valid, teacher_name, auth_context = self._auth_for_log(api_key, auth_context)
        self.logger.log_validation_result(
            teacher_name=teacher_name,
            api_key=api_key or "未提供",
            model=model_name,
            messages=messages,
            is_valid=is_valid,
            client_ip=client_ip,
        )
        self._log_prompt(
            auth_context,
            messages,
            model_name,
            "ok" if is_valid else "rejected",
            client_ip,
            usage,
            assistant_messages=assistant_messages,
            api_endpoint=api_endpoint,
            selection=selection,
        )

    def _log_request(
        self,
        req: ChatCompletionRequest,
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        usage: dict[str, int] | None,
        assistant_messages: list[dict[str, Any]] | None = None,
        api_endpoint: str = CHAT_COMPLETIONS_PATH,
        selection: TierSelection | None = None,
    ) -> None:
        is_valid, teacher_name, auth_context = self._auth_for_log(api_key, auth_context)
        messages = [_message_to_log_dict(m) for m in req.messages]
        self.logger.log_validation_result(
            teacher_name=teacher_name,
            api_key=api_key or "未提供",
            model=req.model,
            messages=messages,
            is_valid=is_valid,
            client_ip=client_ip,
        )
        self._log_prompt(
            auth_context,
            messages,
            req.model,
            "ok" if is_valid else "rejected",
            client_ip,
            usage,
            assistant_messages=assistant_messages,
            api_endpoint=api_endpoint,
            selection=selection,
        )

    def _auth_for_log(
        self,
        api_key: str | None,
        auth_context: AuthContext | None,
    ) -> tuple[bool, str | None, AuthContext | None]:
        teacher_name: str | None = None
        is_valid = True
        api_key_value = api_key or ""
        if self.api_key_repo.is_enabled():
            if auth_context is None and hasattr(self.api_key_repo, "verify_api_key_context"):
                auth_context = self.api_key_repo.verify_api_key_context(api_key_value)
                is_valid = auth_context is not None
            else:
                is_valid, teacher_name = self.api_key_repo.verify_api_key(api_key_value)
        if auth_context is not None:
            teacher_name = auth_context.teacher_name
        return is_valid, teacher_name, auth_context

    def _log_prompt(
        self,
        auth_context: AuthContext | None,
        messages: list[dict[str, Any]],
        model: str,
        status: str,
        client_ip: str | None,
        usage: dict[str, int] | None,
        assistant_messages: list[dict[str, Any]] | None = None,
        api_endpoint: str = "",
        selection: TierSelection | None = None,
    ) -> None:
        """selection: the Auto Tier a vcr-auto selector chose; None leaves the tier empty.

        Token Usage is recorded first and independently of whether a Prompt Log is stored.
        A Prompt Log that cannot be stored is reported to the server log; the reply has
        already reached the caller, so it must not turn into an error.
        """
        if status == "ok":
            self._record_token_usage(auth_context, model, usage, api_endpoint)
        try:
            self._store_prompt_log(
                auth_context, messages, model, status, client_ip, usage,
                assistant_messages, api_endpoint, selection,
            )
        except Exception:
            _logger.exception("Prompt log write failed for %s on %s", model, api_endpoint)

    def _store_prompt_log(
        self,
        auth_context: AuthContext | None,
        messages: list[dict[str, Any]],
        model: str,
        status: str,
        client_ip: str | None,
        usage: dict[str, int] | None,
        assistant_messages: list[dict[str, Any]] | None,
        api_endpoint: str,
        selection: TierSelection | None,
    ) -> None:
        if not hasattr(self.api_key_repo, "log_prompt"):
            return
        if auth_context and auth_context.session_id and hasattr(
            self.api_key_repo, "is_prompt_logging_enabled"
        ):
            if not self.api_key_repo.is_prompt_logging_enabled(auth_context.session_id):
                return
        logged_request = messages_for_log(messages)
        logged_assistant = truncate_assistant_messages(messages_for_log(assistant_messages or []))
        logged_messages = logged_request + logged_assistant
        raw_prompt = _messages_to_text(logged_request)
        self.api_key_repo.log_prompt(
            auth=auth_context,
            raw_prompt=raw_prompt,
            final_prompt=raw_prompt,
            model=model,
            status=status,
            client_ip=client_ip,
            **_token_counts(usage),
            message_preview=build_message_preview(logged_request),
            response_preview=build_response_preview(logged_messages),
            messages_json=json.dumps(logged_messages, ensure_ascii=False),
            api_endpoint=api_endpoint,
            tier=selection,
        )

    def _record_token_usage(
        self,
        auth_context: AuthContext | None,
        model: str,
        usage: dict[str, int] | None,
        api_endpoint: str,
    ) -> None:
        """One Token Usage row per successful request, whether or not prompt logging is on."""
        if auth_context is None or not hasattr(self.api_key_repo, "record_token_usage"):
            return
        self.api_key_repo.record_token_usage(
            auth=auth_context,
            model=model,
            api_endpoint=api_endpoint,
            **_token_counts(usage),
        )

    def _log_one_call(
        self,
        model: Any,
        messages: list[dict[str, Any]],
        assistant_messages: list[dict[str, Any]],
        usage: dict[str, int] | None,
        api_endpoint: str,
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> None:
        """One non-chat call's validation line and Prompt Log, from its already-summarised sides."""
        model_name = model if isinstance(model, str) else "N/A"
        is_valid, teacher_name, auth_context = self._auth_for_log(api_key, auth_context)
        self.logger.log_validation_result(
            teacher_name=teacher_name,
            api_key=api_key or "未提供",
            model=model_name,
            messages=messages,
            is_valid=is_valid,
            client_ip=client_ip,
        )
        self._log_prompt(
            auth_context,
            messages,
            model_name,
            "ok" if is_valid else "rejected",
            client_ip,
            usage,
            assistant_messages=assistant_messages,
            api_endpoint=api_endpoint,
        )

    def _log_images_request(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        usage: dict[str, int] | None,
        response: dict[str, Any] | None,
        api_endpoint: str = IMAGES_PATH,
    ) -> None:
        prompt = body.get("prompt")
        prompt_text = prompt if isinstance(prompt, str) else ""
        messages = [{"role": "user", "content": prompt_text}] if prompt_text else []
        image_count = _image_count_from_response(response)
        assistant_messages = (
            [{"role": "assistant", "content": f"[image: {image_count} generated]"}]
            if image_count
            else []
        )
        self._log_one_call(
            body.get("model"), messages, assistant_messages, usage, api_endpoint,
            api_key, client_ip, auth_context,
        )

    def _log_embeddings_request(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        usage: dict[str, int] | None,
    ) -> None:
        messages = [{"role": "user", "content": _embeddings_log_input(body.get("input"))}]
        assistant_messages = [{"role": "assistant", "content": "已產生嵌入"}]
        self._log_one_call(
            body.get("model"), messages, assistant_messages, usage, EMBEDDINGS_PATH,
            api_key, client_ip, auth_context,
        )

    def _log_decision_request(
        self,
        body: dict[str, Any],
        response: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> None:
        """A Decision Prompt Log holds a summary of the call, never the raw body."""
        self._log_summarised_call(
            body.get("model"),
            _decision_request_summary(body),
            _decision_reply_summary(response),
            _usage_from_response(response),
            DECISIONS_PATH,
            api_key,
            client_ip,
            auth_context,
        )

    def _log_summarised_call(
        self,
        model: Any,
        request_text: str,
        reply_text: str,
        usage: dict[str, int] | None,
        api_endpoint: str,
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
    ) -> None:
        """One call that answered, logged from a text summary of each side (Decision, Web Search, Web Fetch).

        It adds one Token Usage record, and one Prompt Log when that sitting's prompt logging is on.
        Both sides are cut with the same limit as every other Prompt Log's reply.
        """
        request_text, _ = truncate_log_text(request_text)
        reply_text, _ = truncate_log_text(reply_text)
        self._log_one_call(
            model,
            [{"role": "user", "content": request_text}],
            [{"role": "assistant", "content": reply_text}],
            usage,
            api_endpoint,
            api_key,
            client_ip,
            auth_context,
        )

    def _log_tts_request(
        self,
        body: dict[str, Any],
        api_key: str | None,
        client_ip: str | None,
        auth_context: AuthContext | None,
        byte_count: int,
        api_endpoint: str = AUDIO_SPEECH_PATH,
    ) -> None:
        text_input = body.get("input")
        input_text = text_input if isinstance(text_input, str) else ""
        messages = [{"role": "user", "content": input_text}] if input_text else []
        assistant_messages = (
            [{"role": "assistant", "content": f"[audio: {byte_count} bytes streamed]"}]
            if byte_count
            else []
        )
        self._log_one_call(
            body.get("model"), messages, assistant_messages, None, api_endpoint,
            api_key, client_ip, auth_context,
        )

    def log_invalid_auth(self, api_key: str, client_ip: str | None = None) -> None:
        from src.infrastructure.auth.client_api_key import normalize_api_key
        from src.presentation.fastapi.auth_errors import resolve_auth_error

        api_key = normalize_api_key(api_key)
        teacher_name: str | None = None
        is_valid = False
        if self.api_key_repo.is_enabled():
            auth_err = resolve_auth_error(api_key, self.api_key_repo)
            if auth_err is None:
                context = self.api_key_repo.verify_api_key_context(api_key)
                is_valid = context is not None
                if context is not None:
                    teacher_name = context.teacher_name
        self.logger.log_validation_result(
            teacher_name=teacher_name,
            api_key=(api_key[:14] + "...") if len(api_key) > 14 else (api_key or "未提供"),
            model="N/A",
            messages=[],
            is_valid=is_valid,
            client_ip=client_ip,
        )


def _logged_text(content: str | list[Any]) -> str:
    """Log 只留文字區塊，圖片的位置放一句說明；其他區塊不進 log。"""
    if isinstance(content, str):
        return content
    return " ".join(
        part["text"]
        for part in without_images(content)
        if isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
        and part["text"].strip()
    )


def _message_to_log_dict(m: ChatMessage) -> dict[str, Any]:
    d: dict[str, Any] = {"role": m.role, "content": _logged_text(m.content)}
    if m.tool_calls:
        d["tool_calls"] = m.tool_calls
    if m.tool_call_id:
        d["tool_call_id"] = m.tool_call_id
    if m.tool_name:
        d["tool_name"] = m.tool_name
    return d


def _token_counts(usage: dict[str, int] | None) -> dict[str, int]:
    """prompt/completion/total tokens from an upstream usage block; missing or null counts are 0."""
    usage = usage or {}
    return {
        name: int(usage.get(name, 0) or 0)
        for name in ("prompt_tokens", "completion_tokens", "total_tokens")
    }


def _messages_to_text(messages: list[dict[str, Any]]) -> str:
    parts = []
    for message in messages:
        parts.append(f"{message.get('role', '')}: {message.get('content', '')}")
    return "\n".join(parts)


def _extract_usage_raw(payload: dict[str, Any]) -> dict[str, Any] | None:
    usage = payload.get("usage")
    if isinstance(usage, dict):
        return usage
    response = payload.get("response")
    if isinstance(response, dict):
        nested = response.get("usage")
        if isinstance(nested, dict):
            return nested
    return None


def _usage_from_raw_usage(usage: dict[str, Any]) -> dict[str, int]:
    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _embeddings_log_input(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return "\n".join(raw)
    return "［非文字嵌入輸入］"


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _decision_state_part_text(part: Any) -> str:
    if isinstance(part, str):
        return part
    if isinstance(part, dict):
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            return part["text"]
    return _compact_json(part)


def _decision_state_text(state: Any) -> str:
    """Text is kept, any other shape is compact JSON."""
    if isinstance(state, str):
        return state
    if isinstance(state, list):
        return "\n".join(_decision_state_part_text(part) for part in state)
    if state is None:
        return ""
    return _compact_json(state)


def _decision_request_summary(body: dict[str, Any]) -> str:
    body = without_images(body)
    lines = [_decision_state_text(body.get("state"))]
    questions = body.get("questions")
    if isinstance(questions, dict):
        for name, question in questions.items():
            instructions = question.get("instructions") if isinstance(question, dict) else question
            text = instructions if isinstance(instructions, str) else _compact_json(instructions)
            lines.append(f"{name}：{text}")
    elif questions is not None:
        lines.append(_compact_json(questions))
    return "\n".join(line for line in lines if line)


def _decision_answer_value(answer: Any) -> str:
    if isinstance(answer, dict) and isinstance(answer.get("type"), str) and answer["type"] in answer:
        value = answer[answer["type"]]
    else:
        value = answer
    return value if isinstance(value, str) else _compact_json(value)


def _decision_reply_summary(response: dict[str, Any]) -> str:
    answers = response.get("answers")
    if not isinstance(answers, dict):
        return ""
    return "\n".join(f"{name}：{_decision_answer_value(answer)}" for name, answer in answers.items())


def _web_search_reply_summary(results: list[WebSearchResult]) -> str:
    """The titles and links a search found; the excerpts belong to third parties and stay out."""
    return "\n\n".join(f"{result.title}\n{result.url}" for result in results)


@dataclass(frozen=True)
class WebFetchPageAnswer:
    """One page of a fetch answer, in the order and shape the caller reads."""

    url: str
    ok: bool
    text: str | None
    truncated: bool
    error: str | None


def _web_fetch_reply_summary(answers: list[WebFetchPageAnswer]) -> str:
    """Each page's address, outcome, and length; the page text belongs to third parties and stays out."""
    lines = []
    for answer in answers:
        if answer.ok:
            cut = "（已截斷）" if answer.truncated else ""
            lines.append(f"{answer.url}\n讀取成功，{len(answer.text or '')} 字{cut}")
        else:
            lines.append(f"{answer.url}\n讀取失敗：{answer.error}")
    return "\n\n".join(lines)


def _web_fetch_page_answer(page: WebFetchPage) -> WebFetchPageAnswer:
    """One page of a fetch answer. A whole page is cut at WEB_FETCH_MAX_PAGE_CHARS and marked.

    The cut applies with a query too; the provider then sends only a few short chunks, so it seldom reaches them.
    """
    if page.error is not None:
        return WebFetchPageAnswer(url=page.url, ok=False, text=None, truncated=False, error=page.error)
    text = page.text or ""
    return WebFetchPageAnswer(
        url=page.url,
        ok=True,
        text=text[:WEB_FETCH_MAX_PAGE_CHARS],
        truncated=len(text) > WEB_FETCH_MAX_PAGE_CHARS,
        error=None,
    )


def _usage_from_response(response: dict[str, Any]) -> dict[str, int]:
    usage = _extract_usage_raw(response)
    if not usage:
        return {}
    return _usage_from_raw_usage(usage)


def _payload_from_sse_event(event: str) -> dict[str, Any] | None:
    for line in event.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _usage_from_sse_event(event: str) -> dict[str, int] | None:
    parsed = _payload_from_sse_event(event)
    if not parsed:
        return None
    usage = _extract_usage_raw(parsed)
    if usage is not None:
        return _usage_from_raw_usage(usage)
    return None


def _merge_usage(current: dict[str, int], new: dict[str, int]) -> dict[str, int]:
    if not new:
        return current
    if not current:
        return new
    if (new.get("total_tokens") or 0) >= (current.get("total_tokens") or 0):
        return new
    return current


def _assistant_text_from_sse_payload(payload: dict[str, Any], api_endpoint: str) -> str | None:
    if api_endpoint == RESPONSES_PATH:
        messages = extract_assistant_messages_for_log(payload, RESPONSES_PATH)
        if messages:
            content = messages[0].get("content")
            return content if isinstance(content, str) else None
        nested = payload.get("response")
        if isinstance(nested, dict):
            messages = extract_assistant_messages_for_log(nested, RESPONSES_PATH)
            if messages:
                content = messages[0].get("content")
                return content if isinstance(content, str) else None
        return None

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    delta = first.get("delta")
    if isinstance(delta, dict):
        content = delta.get("content")
        if isinstance(content, str) and content:
            return content
    message = first.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str) and content:
            return content
    return None


class _SseStreamTracker:
    def __init__(self, api_endpoint: str) -> None:
        self.api_endpoint = api_endpoint
        self._buffer = ""
        self.usage: dict[str, int] = {}
        self._assistant_parts: list[str] = []
        self._responses_completed = False

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk.decode("utf-8", errors="ignore")
        while "\n\n" in self._buffer:
            event, self._buffer = self._buffer.split("\n\n", 1)
            if not event.strip():
                continue
            found = _usage_from_sse_event(event)
            if found is not None:
                self.usage = _merge_usage(self.usage, found)
            payload = _payload_from_sse_event(event)
            if payload is not None:
                self._feed_payload(payload)

    def _feed_payload(self, payload: dict[str, Any]) -> None:
        if self.api_endpoint == RESPONSES_PATH and payload.get("type") == "response.completed":
            self._responses_completed = True
            self._assistant_parts = []
            text = _assistant_text_from_sse_payload(payload, self.api_endpoint)
            if text:
                self._assistant_parts.append(text)
            return

        if self._responses_completed:
            return

        text = _assistant_text_from_sse_payload(payload, self.api_endpoint)
        if text:
            self._assistant_parts.append(text)

    @property
    def assistant_messages(self) -> list[dict[str, Any]]:
        if not self._assistant_parts:
            return []
        combined, _ = truncate_log_text("".join(self._assistant_parts))
        if not combined:
            return []
        return [{"role": "assistant", "content": combined}]


class _SseUsageTracker(_SseStreamTracker):
    """Backward-compatible alias for tests that only track usage."""

    def __init__(self) -> None:
        super().__init__(CHAT_COMPLETIONS_PATH)


class _ImageSseStreamTracker:
    def __init__(self) -> None:
        self._buffer = ""
        self.usage: dict[str, int] = {}
        self.last_response: dict[str, Any] | None = None

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk.decode("utf-8", errors="ignore")
        while "\n\n" in self._buffer:
            event, self._buffer = self._buffer.split("\n\n", 1)
            if not event.strip():
                continue
            found = _usage_from_sse_event(event)
            if found is not None:
                self.usage = _merge_usage(self.usage, found)
            payload = _payload_from_sse_event(event)
            if payload is not None:
                event_type = payload.get("type")
                if event_type == "image_generation.completed" or "data" in payload:
                    self.last_response = payload


def _image_count_from_response(response: dict[str, Any] | None) -> int:
    if not response:
        return 0
    data = response.get("data")
    if isinstance(data, list):
        return len(data)
    if response.get("type") == "image_generation.completed" and response.get("b64_json"):
        return 1
    return 0


def _usage_from_sse_chunk(chunk: bytes) -> dict[str, int] | None:
    tracker = _SseUsageTracker()
    tracker.feed(chunk)
    return tracker.usage or None


def _responses_input_for_log(body: dict[str, Any]) -> list[dict[str, Any]]:
    value = body.get("input")
    if isinstance(value, str):
        return [{"role": "user", "content": value}]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _transcript_text_from_stream_chunks(chunks: list[bytes]) -> str:
    deltas: list[str] = []
    for chunk in chunks:
        text = chunk.decode("utf-8", errors="replace")
        for line in text.splitlines():
            if not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            delta = data.get("delta")
            if isinstance(delta, str) and delta:
                deltas.append(delta)
                continue
            full_text = data.get("text")
            if isinstance(full_text, str) and full_text and data.get("type") in {
                "transcript.text.done",
                "transcription.completed",
            }:
                return full_text
    return "".join(deltas)
