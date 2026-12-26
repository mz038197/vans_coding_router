from __future__ import annotations

from contextlib import aclosing
from dataclasses import replace
from typing import Any, AsyncGenerator

from src.domain.entities.chat import ChatCompletionRequest
from src.domain.errors import (
    InvalidModelIdError,
    ServiceUnavailableError,
    SpeechTranscriptionNotSupportedError,
)
from src.domain.ports.llm_gateway import LLMGatewayPort
from src.infrastructure.config import resolve_provider_api_keys
from src.infrastructure.gateways.copilot_compat import to_ollama_cloud_inference_id
from src.infrastructure.gateways.realtime_proxy import (
    RealtimeUpstreamTarget,
    UpstreamUrl,
    http_base_to_realtime_ws_url,
)
from src.infrastructure.routing.model_id import format_model_id, parse_model_id

_OLLAMA_CLOUD_PROVIDER = "ollama_cloud"


def _without_models_field(fields: dict[str, Any]) -> dict[str, Any]:
    """`models` 讓上游改用別的模型回答，會繞過 router 對 `model` 的權限檢查，所以不轉發。"""
    return {key: value for key, value in fields.items() if key != "models"}


class RoutingGateway:
    def __init__(self, gateways: dict[str, LLMGatewayPort]):
        self.gateways = gateways

    async def startup(self) -> None:
        for gateway in self.gateways.values():
            await gateway.startup()

    async def shutdown(self) -> None:
        for gateway in self.gateways.values():
            await gateway.shutdown()

    async def health(self) -> dict[str, Any]:
        providers: dict[str, Any] = {}
        for name, gateway in self.gateways.items():
            providers[name] = await gateway.health()
        return {"ok": all(item.get("ok") for item in providers.values()), "providers": providers}

    def pool_status(self) -> dict[str, Any]:
        """Pool status of every provider that has a key pool, capped or not."""
        providers: dict[str, Any] = {}
        for name, gateway in self.gateways.items():
            status_fn = getattr(gateway, "pool_status", None)
            if not callable(status_fn):
                continue
            pool = status_fn()
            if pool is None:
                continue
            providers[name] = {"pool": pool}
        return {"providers": providers}

    async def overlay_included_monthly_usage(self, status: dict[str, Any]) -> dict[str, Any]:
        return await self._overlay_pool_attach(status, "attach_included_monthly_usage")

    async def overlay_account_credit_remaining(self, status: dict[str, Any]) -> dict[str, Any]:
        return await self._overlay_pool_attach(status, "attach_account_credit_remaining")

    async def overlay_key_monthly_limit(self, status: dict[str, Any]) -> dict[str, Any]:
        return await self._overlay_pool_attach(status, "attach_key_monthly_limit")

    async def overlay_organization_monthly_spend(self, status: dict[str, Any]) -> dict[str, Any]:
        return await self._overlay_pool_attach(status, "attach_organization_monthly_spend")

    async def _overlay_pool_attach(self, status: dict[str, Any], attach_name: str) -> dict[str, Any]:
        providers = status.get("providers")
        if not isinstance(providers, dict):
            return status
        out: dict[str, Any] = {}
        for name, payload in providers.items():
            item = dict(payload) if isinstance(payload, dict) else payload
            gateway = self.gateways.get(name)
            attach = getattr(gateway, attach_name, None)
            pool = item.get("pool") if isinstance(item, dict) else None
            if callable(attach) and isinstance(pool, dict):
                try:
                    item = {**item, "pool": await attach(pool)}
                except Exception:
                    pass
            out[name] = item
        return {**status, "providers": out}

    async def release_key_quarantine(self, provider: str, index: int) -> None:
        gateway = self.gateways.get(provider)
        if gateway is None:
            raise ValueError(f"未知 provider：{provider}")
        release_fn = getattr(gateway, "release_key_quarantine", None)
        if not callable(release_fn):
            raise ValueError(f"provider「{provider}」不支援解除隔離")
        await release_fn(index)

    def is_key_quarantined(self, provider: str, index: int) -> bool:
        gateway = self.gateways.get(provider)
        if gateway is None:
            raise ValueError(f"未知 provider：{provider}")
        status_fn = getattr(gateway, "is_key_quarantined", None)
        if not callable(status_fn):
            raise ValueError(f"provider「{provider}」不支援查詢隔離狀態")
        return bool(status_fn(index))

    async def provider_models(
        self,
        provider: str,
        *,
        output_modalities: str | None = None,
    ) -> dict[str, Any]:
        """One provider's model list. An upstream failure raises."""
        gateway = self.gateways.get(provider)
        if gateway is None:
            raise ValueError(f"未知 provider：{provider}")
        if provider == "openrouter" and output_modalities:
            models = await gateway.models(output_modalities=output_modalities)
        else:
            models = await gateway.models()
        data: list[dict[str, Any]] = []
        for item in models.get("data", []):
            if not isinstance(item, dict):
                continue
            upstream_id = str(item.get("id", ""))
            if not upstream_id:
                continue
            entry = dict(item)
            client_upstream_id = upstream_id
            if provider == _OLLAMA_CLOUD_PROVIDER:
                client_upstream_id = to_ollama_cloud_inference_id(upstream_id)
            entry["id"] = format_model_id(provider, client_upstream_id)
            entry["provider"] = provider
            data.append(entry)
        return {"object": "list", "data": data}

    async def models(self, *, output_modalities: str | None = None) -> dict[str, Any]:
        data: list[dict[str, Any]] = []
        errors: dict[str, Any] = {}
        for name in self.gateways:
            try:
                portion = await self.provider_models(name, output_modalities=output_modalities)
            except Exception as exc:
                errors[name] = str(exc)
                continue
            data.extend(portion.get("data") or [])
        result: dict[str, Any] = {"object": "list", "data": data}
        if errors:
            result["provider_errors"] = errors
        return result

    async def chat_completions_nonstream(self, req: ChatCompletionRequest) -> dict[str, Any]:
        gateway, upstream_req = self._resolve_chat_request(req)
        return await gateway.chat_completions_nonstream(upstream_req)

    async def chat_completions_stream(self, req: ChatCompletionRequest) -> AsyncGenerator[bytes, None]:
        gateway, upstream_req = self._resolve_chat_request(req)
        async with aclosing(gateway.chat_completions_stream(upstream_req)) as stream:
            async for chunk in stream:
                yield chunk

    async def responses_create(self, body: dict[str, Any]) -> dict[str, Any]:
        gateway, payload = self._resolve_responses_body(body)
        return await gateway.responses_create(payload)

    async def responses_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        gateway, payload = self._resolve_responses_body(body)
        async with aclosing(gateway.responses_create_stream(payload)) as stream:
            async for chunk in stream:
                yield chunk

    async def images_create(self, body: dict[str, Any]) -> dict[str, Any]:
        gateway, payload = self._resolve_model_only_body(body)
        return await gateway.images_create(payload)

    async def images_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        gateway, payload = self._resolve_model_only_body(body)
        async with aclosing(gateway.images_create_stream(payload)) as stream:
            async for chunk in stream:
                yield chunk

    async def decisions_create(self, body: dict[str, Any]) -> dict[str, Any]:
        gateway, payload = self._resolve_model_only_body(body)
        return await gateway.decisions_create(payload)

    async def embeddings_create(self, body: dict[str, Any]) -> dict[str, Any]:
        gateway, payload = self._resolve_model_only_body(body)
        return await gateway.embeddings_create(payload)

    async def embeddings_models(self) -> dict[str, Any]:
        listed = await self.models(output_modalities="embeddings")
        data = [
            item
            for item in listed.get("data") or []
            if isinstance(item, dict) and item.get("provider") == "openrouter"
        ]
        result: dict[str, Any] = {"object": "list", "data": data}
        errors = listed.get("provider_errors") or {}
        if "openrouter" in errors:
            result["provider_errors"] = {"openrouter": errors["openrouter"]}
        return result

    async def images_models(self) -> dict[str, Any]:
        listed = await self.models(output_modalities="image")
        data = [
            item
            for item in listed.get("data") or []
            if isinstance(item, dict) and item.get("provider") == "openrouter"
        ]
        result: dict[str, Any] = {"object": "list", "data": data}
        errors = listed.get("provider_errors") or {}
        if "openrouter" in errors:
            result["provider_errors"] = {"openrouter": errors["openrouter"]}
        return result

    async def audio_speech_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        gateway, payload = self._resolve_model_only_body(body)
        async with aclosing(gateway.audio_speech_create_stream(payload)) as stream:
            async for chunk in stream:
                yield chunk

    def prepare_audio_speech_body(self, body: dict[str, Any]) -> None:
        self._resolve_model_only_body(body)

    async def audio_transcriptions_create(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> dict[str, Any]:
        gateway, payload = self._resolve_audio_transcriptions_fields(fields)
        return await gateway.audio_transcriptions_create(payload, file)

    async def audio_transcriptions_create_stream(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> AsyncGenerator[bytes, None]:
        gateway, payload = self._resolve_audio_transcriptions_fields(fields)
        async with aclosing(gateway.audio_transcriptions_create_stream(payload, file)) as stream:
            async for chunk in stream:
                yield chunk

    def prepare_audio_transcriptions_fields(self, fields: dict[str, Any]) -> None:
        self._resolve_audio_transcriptions_fields(fields)

    async def lease_realtime(self, model_id: str, *, wait: bool, upstream_url: UpstreamUrl | None = None):
        """Acquire one pool slot and the realtime target for a shelf Model ID.

        Returns ``(target, release)``. ``release`` returns that slot. The target is for
        captions, or for the feature of ``upstream_url``.
        """
        provider_name, upstream_model = parse_model_id(model_id, self._known_providers())
        upstream_model = self._normalize_upstream_model(provider_name, upstream_model)
        gateway = self.gateways[provider_name]
        acquire = getattr(gateway, "acquire_realtime_slot", None)
        release_slot = getattr(gateway, "release_realtime_slot", None)
        build = getattr(gateway, "realtime_target_for_slot", None)
        if not callable(acquire) or not callable(release_slot) or not callable(build):
            raise SpeechTranscriptionNotSupportedError("此 gateway 不支援 realtime transcription")
        index = await acquire(wait=wait)
        try:
            target = build(upstream_model, index, upstream_url=upstream_url)
        except BaseException:
            await release_slot(index)
            raise

        async def release() -> None:
            await release_slot(index)

        return target, release

    def realtime_target_with_key_of(
        self, leased: RealtimeUpstreamTarget, model_id: str, upstream_url: UpstreamUrl
    ) -> RealtimeUpstreamTarget | None:
        """The target of one more session on a key that is leased. None: another provider has the model."""
        provider_name, upstream_model = parse_model_id(model_id, self._known_providers())
        if provider_name != leased.provider_name:
            return None
        upstream_model = self._normalize_upstream_model(provider_name, upstream_model)
        base_url = self.gateways[provider_name].provider.base_url
        return replace(leased, upstream_model=upstream_model, ws_url=upstream_url(base_url, upstream_model))

    def resolve_realtime(self, model_id: str) -> RealtimeUpstreamTarget:
        provider_name, upstream_model = parse_model_id(model_id, self._known_providers())
        upstream_model = self._normalize_upstream_model(provider_name, upstream_model)
        gateway = self.gateways[provider_name]
        provider = getattr(gateway, "provider", None)
        if provider is None or not getattr(provider, "base_url", ""):
            raise ServiceUnavailableError(f"{provider_name} unavailable: missing base_url")
        keys = resolve_provider_api_keys(provider)
        if not keys:
            raise ServiceUnavailableError(f"{provider_name} unavailable: missing api key")
        return RealtimeUpstreamTarget(
            provider_name=provider_name,
            upstream_model=upstream_model,
            ws_url=http_base_to_realtime_ws_url(provider.base_url),
            api_key=keys[0],
        )

    def _known_providers(self) -> set[str]:
        return set(self.gateways.keys())

    def _resolve_chat_request(self, req: ChatCompletionRequest) -> tuple[LLMGatewayPort, ChatCompletionRequest]:
        provider_name, upstream_model = parse_model_id(req.model, self._known_providers())
        gateway = self.gateways[provider_name]
        upstream_model = self._normalize_upstream_model(provider_name, upstream_model)
        return gateway, replace(req, model=upstream_model, extra=_without_models_field(req.extra))

    def _resolve_responses_body(self, body: dict[str, Any]) -> tuple[LLMGatewayPort, dict[str, Any]]:
        provider_name, upstream_model = parse_model_id(str(body.get("model", "")), self._known_providers())
        payload = _without_models_field(body)
        payload["model"] = self._normalize_upstream_model(provider_name, upstream_model)
        return self.gateways[provider_name], payload

    def _resolve_model_only_body(self, body: dict[str, Any]) -> tuple[LLMGatewayPort, dict[str, Any]]:
        """The provider gateway and a copy of body whose only change is the upstream model."""
        provider_name, upstream_model = parse_model_id(str(body.get("model", "")), self._known_providers())
        payload = dict(body)
        payload["model"] = self._normalize_upstream_model(provider_name, upstream_model)
        return self.gateways[provider_name], payload

    def _resolve_audio_transcriptions_fields(
        self,
        fields: dict[str, Any],
    ) -> tuple[LLMGatewayPort, dict[str, Any]]:
        provider_name, upstream_model = parse_model_id(str(fields.get("model", "")), self._known_providers())
        payload = dict(fields)
        payload["model"] = self._normalize_upstream_model(provider_name, upstream_model)
        return self.gateways[provider_name], payload

    def _normalize_upstream_model(self, provider_name: str, upstream_model: str) -> str:
        if provider_name == _OLLAMA_CLOUD_PROVIDER:
            return to_ollama_cloud_inference_id(upstream_model)
        return upstream_model
