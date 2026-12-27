from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import aclosing
from datetime import datetime, timezone
from typing import Any, AsyncGenerator

import httpx

from src.domain.entities.chat import ChatCompletionRequest, ChatMessage
from src.domain.errors import (
    ServiceUnavailableError,
    UpstreamServiceError,
    UpstreamTransportError,
    extract_upstream_error_text,
)
from src.domain.extra_usage import (
    DEFAULT_EXTRA_USAGE_MESSAGE,
    account_credit_remaining_from_credits_payload,
    included_monthly_usage_from_documents,
    is_key_failover_exhaustion,
    is_openai_credit_exhaustion,
    key_monthly_limit_from_key_payload,
)
from src.infrastructure.config import (
    ProviderSettings,
    resolve_provider_admin_api_key,
    resolve_provider_api_keys,
)
from src.infrastructure.gateways.copilot_compat import (
    VALID_REASONING_EFFORTS,
    OllamaThinkingCache,
    derive_ollama_native_base,
    is_ollama_provider,
    strip_ollama_cloud_inference_suffix,
    normalize_chat_completions_response,
    normalize_chat_completions_sse,
    project_responses_reasoning,
    project_responses_reasoning_sse,
    sanitize_responses_request,
)
from src.infrastructure.gateways.credit_exhaustion_error import (
    credit_exhaustion_error,
    default_credit_exhaustion_message,
)
from src.infrastructure.gateways.openai_organization_spend import OpenAIOrganizationSpend
from src.infrastructure.gateways.realtime_proxy import (
    RealtimeUpstreamTarget,
    UpstreamUrl,
    http_base_to_realtime_ws_url,
)
from src.infrastructure.gateways.slot_policy import wait_for_pool_slot
from src.infrastructure.gateways.upstream_key_pool import NoSelectableUpstreamKeyError, UpstreamKeyPool

logger = logging.getLogger(__name__)

_ollama_thinking_cache = OllamaThinkingCache()
_OLLAMA_CLOUD_USAGE_URL = "https://ollama.com/api/usage"
_OLLAMA_CLOUD_ME_URL = "https://ollama.com/api/me"
_OPENROUTER_CREDITS_PATH = "/credits"
_OPENROUTER_KEY_PATH = "/key"
_USAGE_TIMEOUT = httpx.Timeout(2.0)
_USAGE_CACHE_TTL_SEC = 45.0


class OpenAICompatibleGateway:
    def __init__(
        self,
        provider: ProviderSettings,
        timeout: float = 900.0,
        *,
        usage_client: httpx.AsyncClient | None = None,
    ):
        self.provider = provider
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._usage_client = usage_client
        self._created_usage_client = False
        self._monthly_usage_cache: dict[int, tuple[dict[str, Any], float]] = {}
        self._account_credit_cache: dict[int, tuple[float, float]] = {}
        self._key_monthly_limit_cache: dict[int, tuple[dict[str, Any], float]] = {}
        admin_key = resolve_provider_admin_api_key(provider)
        self._organization_spend = (
            OpenAIOrganizationSpend(provider.base_url, admin_key, self._ensure_usage_client)
            if admin_key and provider.name == "openai"
            else None
        )
        # Build once at construction so concurrent requests share one pool.
        self._pool = self._create_pool()

    def _create_pool(self) -> UpstreamKeyPool | None:
        keys = resolve_provider_api_keys(self.provider)
        if not keys:
            return None
        return UpstreamKeyPool(
            keys,
            max_concurrent_per_key=self.provider.max_concurrent_per_key,
            queue_timeout_sec=self.provider.queue_timeout_sec,
            acquire_delay_ms=self.provider.acquire_delay_ms,
            quarantine_ttl_sec=self.provider.quarantine_ttl_sec,
            tie_break_round_robin=self.provider.name == "ollama_cloud",
        )

    def _ensure_pool(self) -> UpstreamKeyPool | None:
        return self._pool

    async def acquire_realtime_slot(self, *, wait: bool) -> int:
        pool = self._ensure_pool()
        if pool is None:
            raise NoSelectableUpstreamKeyError()
        try:
            return await pool.acquire(wait=wait)
        except NoSelectableUpstreamKeyError:
            raise self._exhausted_keys_error(pool) from None

    async def release_realtime_slot(self, index: int) -> None:
        pool = self._ensure_pool()
        if pool is not None:
            await pool.release(index)

    def realtime_target_for_slot(
        self, upstream_model: str, index: int, *, upstream_url: UpstreamUrl | None = None
    ) -> RealtimeUpstreamTarget:
        pool = self._ensure_pool()
        if pool is None or not self.provider.base_url:
            raise ServiceUnavailableError(f"{self.provider.name} unavailable: missing base_url")
        base_url = self.provider.base_url
        return RealtimeUpstreamTarget(
            provider_name=self.provider.name,
            upstream_model=upstream_model,
            ws_url=(
                upstream_url(base_url, upstream_model)
                if upstream_url is not None
                else http_base_to_realtime_ws_url(base_url)
            ),
            api_key=pool.key_at(index),
        )

    @staticmethod
    async def _release_pool_slot(pool: UpstreamKeyPool | None, index: int | None) -> None:
        """Release a pool slot without masking the caller's primary exception.

        ``UpstreamKeyPool.release`` is shielded for accounting safety. Any other
        unexpected failure here is swallowed so ``finally`` cannot replace the
        original request/stream error (cancellation is still propagated).
        """
        if pool is None or index is None:
            return
        try:
            await pool.release(index)
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    async def startup(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)

    async def shutdown(self) -> None:
        if self._organization_spend is not None:
            await self._organization_spend.stop()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._created_usage_client and self._usage_client is not None:
            await self._usage_client.aclose()
            self._usage_client = None

    def pool_status(self) -> dict[str, Any] | None:
        """Sanitized upstream key-pool snapshot, or None when the provider has no keys."""
        if self._pool is None:
            return None
        raw = self._pool.status()
        label_prefix = self.provider.name.upper()
        keys = [
            {
                "index": item["index"],
                "label": f"{label_prefix} {int(item['index']) + 1}",
                "in_flight": item["in_flight"],
                "cap": item["cap"],
                "quarantined": item.get("quarantined", False),
                "quarantine_remaining_sec": item.get("quarantine_remaining_sec"),
            }
            for item in raw["keys"]
        ]
        return {
            "key_count": raw["key_count"],
            "max_concurrent_per_key": raw["max_concurrent_per_key"],
            "capacity": raw["capacity"],
            "in_flight_total": raw["in_flight_total"],
            "waiting": raw["waiting"],
            "busy_total": raw["busy_total"],
            "keys": keys,
        }

    async def attach_included_monthly_usage(self, pool: dict[str, Any]) -> dict[str, Any]:
        """Overlay Included Monthly Usage onto ollama_cloud pool keys without touching in-flight."""
        if self.provider.name != "ollama_cloud":
            return pool
        keys = list(pool.get("keys") or [])
        usages = await asyncio.gather(
            *(self._included_monthly_usage_for_index(int(item["index"])) for item in keys)
        )
        attached = []
        for item, usage in zip(keys, usages, strict=True):
            row = dict(item)
            row["included_monthly_usage"] = usage
            attached.append(row)
        return {**pool, "keys": attached}

    async def attach_account_credit_remaining(self, pool: dict[str, Any]) -> dict[str, Any]:
        """Overlay Account Credit Remaining onto openrouter pool keys without touching in-flight."""
        if self.provider.name != "openrouter":
            return pool
        keys = list(pool.get("keys") or [])
        remainings = await asyncio.gather(
            *(self._account_credit_remaining_for_index(int(item["index"])) for item in keys)
        )
        attached = []
        for item, remaining in zip(keys, remainings, strict=True):
            row = dict(item)
            row["account_credit_remaining"] = remaining
            attached.append(row)
        return {**pool, "keys": attached}

    async def attach_key_monthly_limit(self, pool: dict[str, Any]) -> dict[str, Any]:
        """Overlay Key Monthly Limit onto openrouter pool keys without touching in-flight."""
        if self.provider.name != "openrouter":
            return pool
        keys = list(pool.get("keys") or [])
        limits = await asyncio.gather(
            *(self._key_monthly_limit_for_index(int(item["index"])) for item in keys)
        )
        attached = []
        for item, limit in zip(keys, limits, strict=True):
            row = dict(item)
            row["key_monthly_limit"] = limit
            attached.append(row)
        return {**pool, "keys": attached}

    async def attach_organization_monthly_spend(self, pool: dict[str, Any]) -> dict[str, Any]:
        """Overlay Organization Monthly Spend onto the first openai key; unchanged without an Admin key.

        One Admin key reads one organization, and the second pool key can be of another account.
        """
        keys = list(pool.get("keys") or [])
        if self._organization_spend is None or not keys:
            return pool
        first = {**keys[0], "organization_monthly_spend": await self._organization_spend.current()}
        return {**pool, "keys": [first, *keys[1:]]}

    async def _account_credit_remaining_for_index(self, index: int) -> float | None:
        now = time.monotonic()
        cached = self._account_credit_cache.get(index)
        if cached is not None and cached[1] > now:
            return cached[0]
        payload = await self._fetch_openrouter_document(index, _OPENROUTER_CREDITS_PATH)
        remaining = account_credit_remaining_from_credits_payload(payload)
        if remaining is not None:
            self._account_credit_cache[index] = (remaining, now + _USAGE_CACHE_TTL_SEC)
        return remaining

    async def _key_monthly_limit_for_index(self, index: int) -> dict[str, Any] | None:
        now = time.monotonic()
        cached = self._key_monthly_limit_cache.get(index)
        if cached is not None and cached[1] > now:
            return cached[0]
        payload = await self._fetch_openrouter_document(index, _OPENROUTER_KEY_PATH)
        meter = key_monthly_limit_from_key_payload(payload, now=datetime.now(timezone.utc))
        if meter is not None:
            self._key_monthly_limit_cache[index] = (meter, now + _USAGE_CACHE_TTL_SEC)
        return meter

    async def _fetch_openrouter_document(self, index: int, path: str) -> Any:
        """GET one OpenRouter account document with that key; None when unavailable."""
        pool = self._ensure_pool()
        if pool is None or not (0 <= index < pool.key_count):
            return None
        api_key = pool.key_at(index)
        if not api_key:
            return None
        try:
            client = await self._ensure_usage_client()
            response = await client.get(
                self.provider.base_url.rstrip("/") + path,
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
                timeout=_USAGE_TIMEOUT,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.info(
                "openrouter_document_unavailable provider=%s index=%s path=%s",
                self.provider.name,
                index,
                path,
            )
            return None
        if response.status_code >= 400:
            return None
        try:
            return response.json()
        except json.JSONDecodeError:
            return None

    async def _ensure_usage_client(self) -> httpx.AsyncClient:
        if self._usage_client is None:
            self._usage_client = httpx.AsyncClient(timeout=_USAGE_TIMEOUT)
            self._created_usage_client = True
        return self._usage_client

    async def _included_monthly_usage_for_index(self, index: int) -> dict[str, Any] | None:
        now = time.monotonic()
        cached = self._monthly_usage_cache.get(index)
        if cached is not None and cached[1] > now:
            return cached[0]
        usage = await self._fetch_included_monthly_usage(index)
        if usage is not None:
            self._monthly_usage_cache[index] = (usage, now + _USAGE_CACHE_TTL_SEC)
        return usage

    async def _fetch_included_monthly_usage(self, index: int) -> dict[str, Any] | None:
        pool = self._ensure_pool()
        if pool is None or not (0 <= index < pool.key_count):
            return None
        api_key = pool.key_at(index)
        if not api_key:
            return None
        headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        try:
            client = await self._ensure_usage_client()
            account_response, usage_response = await asyncio.gather(
                client.post(
                    _OLLAMA_CLOUD_ME_URL,
                    headers={**headers, "Content-Type": "application/json"},
                    json={},
                    timeout=_USAGE_TIMEOUT,
                ),
                client.get(
                    _OLLAMA_CLOUD_USAGE_URL,
                    params={"range": "30d"},
                    headers=headers,
                    timeout=_USAGE_TIMEOUT,
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.info(
                "included_monthly_usage_unavailable provider=%s index=%s",
                self.provider.name,
                index,
            )
            return None
        if account_response.status_code >= 400 or usage_response.status_code >= 400:
            return None
        try:
            account_payload = account_response.json()
            usage_payload = usage_response.json()
        except json.JSONDecodeError:
            return None
        return included_monthly_usage_from_documents(
            usage_payload,
            account_payload,
            now=datetime.now(timezone.utc),
        )

    async def release_key_quarantine(self, index: int) -> None:
        pool = self._ensure_pool()
        if pool is None:
            raise KeyError(f"provider「{self.provider.name}」has no upstream key pool")
        if not (0 <= index < pool.key_count):
            raise IndexError(f"key index {index} out of range")
        await pool.release_quarantine(index)

    def is_key_quarantined(self, index: int) -> bool:
        pool = self._ensure_pool()
        if pool is None:
            raise KeyError(f"provider「{self.provider.name}」has no upstream key pool")
        return pool.is_quarantined(index)

    async def health(self) -> dict[str, Any]:
        pool = self.pool_status()
        try:
            response = await self._request("GET", "/models", use_pool=False)
            return {
                "ok": response.status_code < 500,
                "status_code": response.status_code,
                "pool": pool,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "pool": pool}

    async def models(self, *, output_modalities: str | None = None) -> dict[str, Any]:
        if self.provider.name == "ollama_cloud":
            return await self._ollama_cloud_models()
        path = "/models"
        if self.provider.name == "openrouter" and output_modalities in {
            "text",
            "decisions",
            "image",
            "embeddings",
            "speech",
            "transcription",
        }:
            path = f"/models?output_modalities={output_modalities}"
        response = await self._request("GET", path, use_pool=False)
        return self._json_or_error(response)

    async def _ollama_cloud_models(self) -> dict[str, Any]:
        """Ollama's own list in the shape of `/models`. Only this list has `capabilities` (ADR 0123)."""
        self._require_base_url()
        listed = self._json_or_error(
            await self._request(
                "GET", "/api/tags", use_pool=False, base_url=derive_ollama_native_base(self.provider.base_url)
            )
        )
        models = listed.get("models")
        if not isinstance(models, list):
            raise UpstreamServiceError(status_code=502, backend=self.provider.name, body=listed)
        return {
            "object": "list",
            "data": [
                {"id": item["name"], "object": "model", "capabilities": item.get("capabilities")}
                for item in models
                if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
            ],
        }

    async def chat_completions_nonstream(self, req: ChatCompletionRequest) -> dict[str, Any]:
        payload = await self._prepare_chat_payload(req, stream=False)
        response = await self._request("POST", "/chat/completions", json=payload)
        return normalize_chat_completions_response(self._json_or_error(response))

    async def chat_completions_stream(self, req: ChatCompletionRequest) -> AsyncGenerator[bytes, None]:
        payload = await self._prepare_chat_payload(req, stream=True)
        upstream = self._stream("POST", "/chat/completions", json=payload)
        async with aclosing(normalize_chat_completions_sse(upstream, backend=self.provider.name)) as stream:
            async for chunk in stream:
                yield chunk

    async def responses_create(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = await self._prepare_responses_body(body)
        payload["stream"] = False
        response = await self._request("POST", "/responses", json=payload)
        return project_responses_reasoning(self._json_or_error(response))

    async def responses_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        payload = await self._prepare_responses_body(body)
        payload["stream"] = True
        payload.setdefault("stream_options", {"include_usage": True})
        upstream = self._stream("POST", "/responses", json=payload)
        async with aclosing(project_responses_reasoning_sse(upstream, backend=self.provider.name)) as stream:
            async for chunk in stream:
                yield chunk

    async def images_create(self, body: dict[str, Any]) -> dict[str, Any]:
        response = await self._request("POST", "/images", json=body)
        return self._json_or_error(response)

    async def decisions_create(self, body: dict[str, Any]) -> dict[str, Any]:
        response = await self._request("POST", "/systemone", json=body)
        return self._json_or_error(response)

    async def images_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        payload = dict(body)
        payload["stream"] = True
        async with aclosing(self._stream("POST", "/images", json=payload)) as stream:
            async for chunk in stream:
                yield chunk

    async def images_models(self) -> dict[str, Any]:
        return await self.models(output_modalities="image")

    async def embeddings_create(self, body: dict[str, Any]) -> dict[str, Any]:
        response = await self._request("POST", "/embeddings", json=body)
        return self._json_or_error(response)

    async def embeddings_models(self) -> dict[str, Any]:
        return await self.models(output_modalities="embeddings")

    async def audio_speech_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        async with aclosing(self._stream("POST", "/audio/speech", json=body)) as stream:
            async for chunk in stream:
                yield chunk

    async def audio_models(self, call: str) -> dict[str, Any]:
        """OpenRouter's public list of what each model of this audio call supports."""
        path = {"speech": "/audio/speech/models", "transcription": "/audio/transcriptions/models"}[call]
        return self._json_or_error(await self._request("GET", path, use_pool=False))

    async def audio_transcriptions_create(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> dict[str, Any]:
        response = await self._request(
            "POST",
            "/audio/transcriptions",
            data=_multipart_form_data(fields),
            files=_multipart_file(file),
        )
        return self._json_or_error(response)

    async def audio_transcriptions_create_stream(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> AsyncGenerator[bytes, None]:
        payload = dict(fields)
        payload["stream"] = "true"
        async with aclosing(
            self._stream(
                "POST",
                "/audio/transcriptions",
                data=_multipart_form_data(payload),
                files=_multipart_file(file),
            )
        ) as stream:
            async for chunk in stream:
                yield chunk

    def _uses_openai_credit_exhaustion_rule(self) -> bool:
        """True for the provider named "openai": its 429 Credit Exhaustion becomes a 402 (VC-272)."""
        return self.provider.name == "openai"

    def _exhausted_keys_error(self, pool: UpstreamKeyPool | None) -> UpstreamServiceError:
        message = None
        if pool is not None:
            message = pool.last_extra_usage_message
        if self._uses_openai_credit_exhaustion_rule():
            return credit_exhaustion_error(message or DEFAULT_OPENAI_CREDIT_EXHAUSTION_MESSAGE, backend="openai")
        body = {"error": message or DEFAULT_EXTRA_USAGE_MESSAGE}
        return UpstreamServiceError(status_code=402, backend=self.provider.name, body=body)

    def _is_key_failover_exhaustion(self, status_code: int, body: Any) -> bool:
        """True when this provider's response should quarantine the key and run Key Failover."""
        if is_key_failover_exhaustion(status_code, body):
            return True
        return self._uses_openai_credit_exhaustion_rule() and is_openai_credit_exhaustion(status_code, body)

    def _quarantine_exhausted_key(self, pool: UpstreamKeyPool, index: int, body: Any) -> UpstreamServiceError:
        if self._uses_openai_credit_exhaustion_rule():
            message = extract_upstream_error_text(body) or DEFAULT_OPENAI_CREDIT_EXHAUSTION_MESSAGE
            pool.quarantine(index, message)
            return credit_exhaustion_error(message, backend="openai", upstream=body)
        message = extract_upstream_error_text(body) or DEFAULT_EXTRA_USAGE_MESSAGE
        pool.quarantine(index, message)
        return UpstreamServiceError(status_code=402, backend=self.provider.name, body=body)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        use_pool: bool = True,
        base_url: str | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        await self.startup()
        assert self._client is not None
        self._require_base_url()
        url = f"{base_url or self.provider.base_url}{path}"
        pool = self._ensure_pool() if use_pool else None
        if pool is None:
            index: int | None = None
            try:
                headers = self._headers()
                return await self._client.request(
                    method,
                    url,
                    headers=headers,
                    **kwargs,
                )
            except httpx.RequestError as exc:
                raise UpstreamTransportError(f"{self.provider.name} unavailable: {exc}") from exc

        tried: set[int] = set()
        last_error: UpstreamServiceError | None = None
        while True:
            if pool.all_quarantined():
                raise last_error or self._exhausted_keys_error(pool)
            index = None
            try:
                try:
                    index = await pool.acquire(
                        exclude=frozenset(tried),
                        wait=wait_for_pool_slot.get(),
                    )
                except NoSelectableUpstreamKeyError as exc:
                    raise (last_error or self._exhausted_keys_error(pool)) from exc
                headers = self._headers(api_key=pool.key_at(index))
                response = await self._client.request(
                    method,
                    url,
                    headers=headers,
                    **kwargs,
                )
                if response.status_code >= 400 and self._is_key_failover_exhaustion(
                    response.status_code, response.text
                ):
                    last_error = self._quarantine_exhausted_key(pool, index, response.text)
                    tried.add(index)
                    logger.info(
                        "key_failover provider=%s failed_index=%s tried=%s",
                        self.provider.name,
                        index,
                        sorted(tried),
                    )
                    continue
                if tried:
                    logger.info(
                        "key_failover_success provider=%s index=%s after_tried=%s",
                        self.provider.name,
                        index,
                        sorted(tried),
                    )
                return response
            except httpx.RequestError as exc:
                raise UpstreamTransportError(f"{self.provider.name} unavailable: {exc}") from exc
            finally:
                await self._release_pool_slot(pool, index)

    async def _stream(
        self,
        method: str,
        path: str,
        *,
        use_pool: bool = True,
        **kwargs: Any,
    ) -> AsyncGenerator[bytes, None]:
        await self.startup()
        assert self._client is not None
        self._require_base_url()
        pool = self._ensure_pool() if use_pool else None
        if pool is None:
            index: int | None = None
            try:
                headers = self._headers()
                try:
                    async with self._client.stream(
                        method,
                        f"{self.provider.base_url}{path}",
                        headers=headers,
                        **kwargs,
                    ) as response:
                        if response.status_code >= 400:
                            body = await response.aread()
                            raise UpstreamServiceError(
                                status_code=response.status_code,
                                backend=self.provider.name,
                                body=body.decode("utf-8", errors="replace"),
                            )
                        async for chunk in response.aiter_bytes():
                            yield chunk
                except httpx.RequestError as exc:
                    raise UpstreamTransportError(f"{self.provider.name} unavailable: {exc}") from exc
            finally:
                await self._release_pool_slot(pool, index)
            return

        tried: set[int] = set()
        last_error: UpstreamServiceError | None = None
        while True:
            if pool.all_quarantined():
                raise last_error or self._exhausted_keys_error(pool)
            index = None
            failover = False
            try:
                try:
                    index = await pool.acquire(
                        exclude=frozenset(tried),
                        wait=wait_for_pool_slot.get(),
                    )
                except NoSelectableUpstreamKeyError as exc:
                    raise (last_error or self._exhausted_keys_error(pool)) from exc
                headers = self._headers(api_key=pool.key_at(index))
                try:
                    async with self._client.stream(
                        method,
                        f"{self.provider.base_url}{path}",
                        headers=headers,
                        **kwargs,
                    ) as response:
                        if response.status_code >= 400:
                            body = await response.aread()
                            text = body.decode("utf-8", errors="replace")
                            if self._is_key_failover_exhaustion(response.status_code, text):
                                last_error = self._quarantine_exhausted_key(pool, index, text)
                                tried.add(index)
                                failover = True
                                logger.info(
                                    "key_failover provider=%s failed_index=%s tried=%s",
                                    self.provider.name,
                                    index,
                                    sorted(tried),
                                )
                            else:
                                raise UpstreamServiceError(
                                    status_code=response.status_code,
                                    backend=self.provider.name,
                                    body=text,
                                )
                        else:
                            if tried:
                                logger.info(
                                    "key_failover_success provider=%s index=%s after_tried=%s",
                                    self.provider.name,
                                    index,
                                    sorted(tried),
                                )
                            async for chunk in response.aiter_bytes():
                                yield chunk
                            return
                except httpx.RequestError as exc:
                    raise UpstreamTransportError(f"{self.provider.name} unavailable: {exc}") from exc
            finally:
                await self._release_pool_slot(pool, index)
            if not failover:
                return

    def _json_or_error(self, response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except json.JSONDecodeError:
            body = response.text
        if response.status_code >= 400:
            raise UpstreamServiceError(status_code=response.status_code, backend=self.provider.name, body=body)
        return body if isinstance(body, dict) else {"data": body}

    def _require_base_url(self) -> None:
        if not self.provider.base_url:
            raise ServiceUnavailableError(f"{self.provider.name} unavailable: missing base_url")

    def _headers(self, *, api_key: str | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json", **self.provider.extra_headers}
        key = api_key
        if key is None:
            pool = self._ensure_pool()
            key = pool.key_at(0) if pool is not None else ""
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    async def _prepare_chat_payload(self, req: ChatCompletionRequest, stream: bool) -> dict[str, Any]:
        payload = _chat_payload(req, stream)
        if not is_ollama_provider(self.provider.name, self.provider.base_url):
            return payload

        # Ollama 只讀 max_tokens，不補的話 max_completion_tokens 的上限會被忽略。
        limit = payload.get("max_completion_tokens")
        if limit is not None and payload.get("max_tokens") is None:
            payload["max_tokens"] = limit

        if "reasoning_effort" in payload:
            effort = payload["reasoning_effort"]
            valid = isinstance(effort, str) and effort in VALID_REASONING_EFFORTS
            if not valid or await self._ollama_supports_thinking(req.model) is False:
                del payload["reasoning_effort"]
        return payload

    async def _prepare_responses_body(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = dict(body)
        if not is_ollama_provider(self.provider.name, self.provider.base_url):
            return payload

        model = payload.get("model")
        if not isinstance(model, str) or not model.strip():
            return payload

        supports_thinking = await self._ollama_supports_thinking(model)
        if supports_thinking is None:
            return payload
        return sanitize_responses_request(payload, supports_thinking)

    async def _ollama_supports_thinking(self, model: str) -> bool | None:
        """None when this provider has no native Ollama address to ask."""
        native_base = derive_ollama_native_base(self.provider.base_url)
        if native_base is None:
            return None

        await self.startup()
        assert self._client is not None
        show_model = strip_ollama_cloud_inference_suffix(model)
        # Probe uses first key without taking a concurrency slot (cached).
        return await _ollama_thinking_cache.supports_thinking(
            self._client,
            native_base,
            show_model,
            self._headers(),
        )


DEFAULT_OPENAI_CREDIT_EXHAUSTION_MESSAGE = default_credit_exhaustion_message("OpenAI")


def _multipart_form_data(fields: dict[str, Any]) -> dict[str, str | list[str]]:
    """A list value becomes one form field for each item."""
    data: dict[str, str | list[str]] = {}
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, list):
            data[key] = [str(item) for item in value]
        elif isinstance(value, bool):
            data[key] = "true" if value else "false"
        else:
            data[key] = str(value)
    return data


def _multipart_file(file: tuple[str, bytes, str | None]) -> dict[str, tuple[str, bytes, str]]:
    filename, content, content_type = file
    return {"file": (filename, content, content_type or "application/octet-stream")}


def _chat_payload(req: ChatCompletionRequest, stream: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        **req.extra,
        "model": req.model,
        "messages": [_message_payload(message) for message in req.messages],
        "stream": stream,
    }
    if stream:
        # Usage 是用量紀錄的來源，客戶端不能關掉。
        sent = payload.get("stream_options")
        payload["stream_options"] = {**(sent if isinstance(sent, dict) else {}), "include_usage": True}
    return payload


def _message_payload(message: ChatMessage) -> dict[str, Any]:
    payload: dict[str, Any] = {**message.extra, "role": message.role, "content": message.content}
    for key in ("tool_calls", "tool_call_id", "name"):
        value = getattr(message, key)
        if value is not None:
            payload[key] = value
    if message.tool_name is not None:
        payload["name"] = message.tool_name
    return payload
