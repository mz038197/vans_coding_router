from typing import Any, AsyncGenerator

import pytest

from src.domain.entities.chat import ChatCompletionRequest, ChatMessage
from src.domain.errors import InvalidModelIdError
from src.infrastructure.config import CAPABILITY_AUDIO_SPEECH, CAPABILITY_AUDIO_TRANSCRIPTION, ProviderSettings
from src.infrastructure.gateways.routing_gateway import RoutingGateway


class FakeGateway:
    def __init__(self, name: str, capabilities: tuple[str, ...] = ()):
        self.name = name
        self.provider = ProviderSettings(name=name, capabilities=capabilities)
        self.requests: list[str] = []
        self.last_chat_req: ChatCompletionRequest | None = None
        self.last_decision_body: dict[str, Any] | None = None
        self.decision_error: Exception | None = None
        self.decision_response: dict[str, Any] = {
            "id": "gen-dec-fake",
            "model": "typesafe/jev-1.13",
            "answers": {},
            "usage": {"input_tokens": 1, "output_tokens": 1, "cost": 0},
        }

    async def startup(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def health(self) -> dict[str, Any]:
        return {"ok": True}

    async def models(self, *, output_modalities: str | None = None) -> dict[str, Any]:
        self.last_output_modalities = output_modalities
        if self.name == "openrouter" and output_modalities == "image":
            return {"object": "list", "data": [{"id": "flux.2-pro", "object": "model"}]}
        if self.name == "openrouter":
            return {"object": "list", "data": [{"id": "anthropic/claude-sonnet", "object": "model"}]}
        return {"object": "list", "data": [{"id": "qwen3-coder-next", "object": "model"}]}

    async def chat_completions_nonstream(self, req: ChatCompletionRequest) -> dict[str, Any]:
        self.requests.append(req.model)
        self.last_chat_req = req
        return {"provider": self.name}

    async def chat_completions_stream(self, req: ChatCompletionRequest) -> AsyncGenerator[bytes, None]:
        self.requests.append(req.model)
        self.last_chat_req = req
        yield b"data: [DONE]\n\n"

    async def responses_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(str(body.get("model")))
        self.last_responses_body = body
        return {"provider": self.name}

    async def responses_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        self.requests.append(str(body.get("model")))
        yield b"data: [DONE]\n\n"

    async def images_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(str(body.get("model")))
        return {"provider": self.name}

    async def images_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        self.requests.append(str(body.get("model")))
        yield b"data: [DONE]\n\n"

    async def images_models(self) -> dict[str, Any]:
        return {"object": "list", "data": [{"id": "flux.2-pro"}]}

    async def embeddings_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.last_embeddings_body = body
        return {
            "object": "list",
            "model": "openai/text-embedding-3-small",
            "data": [{"object": "embedding", "index": 0, "embedding": [0.25, -0.5]}],
            "usage": {"prompt_tokens": 2, "total_tokens": 2},
        }

    async def embeddings_models(self) -> dict[str, Any]:
        return {"object": "list", "data": [{"id": "openai/text-embedding-3-small"}]}

    async def audio_speech_create_stream(self, body: dict[str, Any]) -> AsyncGenerator[bytes, None]:
        self.requests.append(str(body.get("model")))
        yield b"\x00\x01"

    async def audio_transcriptions_create(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> dict[str, Any]:
        self.requests.append(str(fields.get("model")))
        self.last_transcription_fields = fields
        self.last_transcription_file = file
        return {"text": "ok", "provider": self.name}

    async def audio_transcriptions_create_stream(
        self,
        fields: dict[str, Any],
        file: tuple[str, bytes, str | None],
    ) -> AsyncGenerator[bytes, None]:
        self.requests.append(str(fields.get("model")))
        self.last_transcription_fields = fields
        self.last_transcription_file = file
        yield b"data: [DONE]\n\n"

    async def decisions_create(self, body: dict[str, Any]) -> dict[str, Any]:
        self.last_decision_body = body
        self.requests.append(str(body.get("model")))
        if self.decision_error is not None:
            raise self.decision_error
        return self.decision_response


@pytest.fixture
def gateway() -> RoutingGateway:
    return RoutingGateway(
        {
            "openrouter": FakeGateway("openrouter"),
            "ollama_cloud": FakeGateway("ollama_cloud"),
        }
    )


@pytest.fixture
def audio_gateway() -> RoutingGateway:
    return RoutingGateway(
        {
            "openrouter": FakeGateway("openrouter"),
            "ollama_cloud": FakeGateway("ollama_cloud"),
            "openai": FakeGateway("openai", (CAPABILITY_AUDIO_SPEECH, CAPABILITY_AUDIO_TRANSCRIPTION)),
        }
    )


@pytest.mark.asyncio
async def test_routing_gateway_routes_openrouter_at_model(gateway: RoutingGateway):
    openrouter = gateway.gateways["openrouter"]
    ollama_cloud = gateway.gateways["ollama_cloud"]

    response = await gateway.chat_completions_nonstream(
        ChatCompletionRequest(
            model="openrouter@anthropic/claude-sonnet",
            messages=[ChatMessage(role="user", content="hi")],
        )
    )

    assert response == {"provider": "openrouter"}
    assert openrouter.requests == ["anthropic/claude-sonnet"]
    assert ollama_cloud.requests == []


@pytest.mark.asyncio
async def test_routing_gateway_routes_openrouter_slug_with_colon_suffix(gateway: RoutingGateway):
    openrouter = gateway.gateways["openrouter"]

    await gateway.responses_create({"model": "openrouter@openai/gpt-oss-120b:free", "input": "hi"})

    assert openrouter.requests == ["openai/gpt-oss-120b:free"]


@pytest.mark.asyncio
async def test_routing_gateway_routes_ollama_at_model(gateway: RoutingGateway):
    ollama_cloud = gateway.gateways["ollama_cloud"]

    response = await gateway.responses_create({"model": "ollama_cloud@qwen3-coder-next", "input": "hi"})

    assert response == {"provider": "ollama_cloud"}
    assert ollama_cloud.requests == ["qwen3-coder-next:cloud"]


@pytest.mark.asyncio
async def test_routing_gateway_ollama_responses_adds_cloud_suffix(gateway: RoutingGateway):
    ollama_cloud = gateway.gateways["ollama_cloud"]

    await gateway.responses_create({"model": "ollama_cloud@minimax-m3", "input": "hi"})

    assert ollama_cloud.requests == ["minimax-m3:cloud"]


@pytest.mark.asyncio
async def test_routing_gateway_ollama_tagged_model_uses_dash_cloud(gateway: RoutingGateway):
    ollama = gateway.gateways["ollama_cloud"]

    await gateway.responses_create({"model": "ollama_cloud@gpt-oss:20b", "input": "hi"})

    assert ollama.requests == ["gpt-oss:20b-cloud"]


@pytest.mark.asyncio
async def test_routing_gateway_ollama_cloud_suffix_idempotent(gateway: RoutingGateway):
    ollama_cloud = gateway.gateways["ollama_cloud"]

    await gateway.responses_create({"model": "ollama_cloud@minimax-m3:cloud", "input": "hi"})

    assert ollama_cloud.requests == ["minimax-m3:cloud"]


@pytest.mark.asyncio
async def test_routing_gateway_rejects_bare_model(gateway: RoutingGateway):
    with pytest.raises(InvalidModelIdError):
        await gateway.responses_create({"model": "qwen3-coder-next", "input": "hi"})


@pytest.mark.asyncio
async def test_routing_gateway_models_return_prefixed_ids(gateway: RoutingGateway):
    models = await gateway.models()

    assert models["object"] == "list"
    ids = {item["id"] for item in models["data"]}
    assert ids == {"openrouter@anthropic/claude-sonnet", "ollama_cloud@qwen3-coder-next:cloud"}
    assert {item["provider"] for item in models["data"]} == {"openrouter", "ollama_cloud"}


@pytest.mark.asyncio
async def test_routing_gateway_images_create_strips_provider_prefix(gateway: RoutingGateway):
    openrouter = gateway.gateways["openrouter"]

    response = await gateway.images_create(
        {"model": "openrouter@black-forest-labs/flux.2-pro", "prompt": "cat"}
    )

    assert response == {"provider": "openrouter"}
    assert openrouter.requests == ["black-forest-labs/flux.2-pro"]


@pytest.mark.asyncio
async def test_routing_gateway_decisions_only_rewrites_the_model(gateway: RoutingGateway):
    openrouter = gateway.gateways["openrouter"]
    body = {"model": "openrouter@typesafe/jev-1.13", "state": "s", "questions": {}, "user": "u"}

    await gateway.decisions_create(body)

    assert openrouter.last_decision_body == {
        "model": "typesafe/jev-1.13",
        "state": "s",
        "questions": {},
        "user": "u",
    }
    assert body["model"] == "openrouter@typesafe/jev-1.13"


@pytest.mark.asyncio
async def test_routing_gateway_images_models_prefix_ids(gateway: RoutingGateway):
    models = await gateway.images_models()

    assert models["data"][0]["id"] == "openrouter@flux.2-pro"
    assert models["data"][0]["provider"] == "openrouter"


@pytest.mark.asyncio
async def test_routing_gateway_audio_speech_strips_provider_prefix(audio_gateway: RoutingGateway):
    openai = audio_gateway.gateways["openai"]

    chunks = []
    async for chunk in audio_gateway.audio_speech_create_stream(
        {
            "model": "openai@gpt-4o-mini-tts",
            "input": "hello",
            "voice": "nova",
            "response_format": "pcm",
        }
    ):
        chunks.append(chunk)

    assert chunks == [b"\x00\x01"]
    assert openai.requests == ["gpt-4o-mini-tts"]


@pytest.mark.asyncio
async def test_routing_gateway_audio_speech_forwards_any_provider(audio_gateway: RoutingGateway):
    openrouter = audio_gateway.gateways["openrouter"]
    chunks = []
    async for chunk in audio_gateway.audio_speech_create_stream(
        {"model": "openrouter@gpt-4o-mini-tts", "input": "hello", "voice": "nova"}
    ):
        chunks.append(chunk)
    assert chunks == [b"\x00\x01"]
    assert openrouter.requests == ["gpt-4o-mini-tts"]


@pytest.mark.asyncio
async def test_routing_gateway_audio_transcriptions_strips_provider_prefix(audio_gateway: RoutingGateway):
    openai = audio_gateway.gateways["openai"]
    response = await audio_gateway.audio_transcriptions_create(
        {"model": "openai@gpt-transcribe"},
        ("speech.wav", b"RIFF", "audio/wav"),
    )
    assert response["provider"] == "openai"
    assert openai.requests == ["gpt-transcribe"]
    assert openai.last_transcription_file == ("speech.wav", b"RIFF", "audio/wav")


@pytest.mark.asyncio
async def test_routing_gateway_audio_transcriptions_forwards_any_provider(
    audio_gateway: RoutingGateway,
):
    openrouter = audio_gateway.gateways["openrouter"]
    response = await audio_gateway.audio_transcriptions_create(
        {"model": "openrouter@gpt-transcribe"},
        ("speech.wav", b"RIFF", "audio/wav"),
    )
    assert response["provider"] == "openrouter"
    assert openrouter.requests == ["gpt-transcribe"]


def test_routing_gateway_resolve_realtime(monkeypatch, audio_gateway: RoutingGateway):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    openai = audio_gateway.gateways["openai"]
    openai.provider = ProviderSettings(
        name="openai",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        capabilities=(CAPABILITY_AUDIO_SPEECH, CAPABILITY_AUDIO_TRANSCRIPTION),
    )
    target = audio_gateway.resolve_realtime("openai@gpt-live-transcribe")
    assert target.upstream_model == "gpt-live-transcribe"
    assert target.ws_url == "wss://api.openai.com/v1/realtime?model=gpt-live-transcribe"
    assert target.api_key == "sk-from-env"


def test_routing_gateway_pool_status_lists_every_provider_with_keys(monkeypatch):
    monkeypatch.setenv("K1", "fake-ollama-key-a")
    monkeypatch.setenv("K2", "fake-ollama-key-b")
    monkeypatch.setenv("FAKE_OPENAI_KEY", "fake-openai-key")
    monkeypatch.delenv("FAKE_MISSING_KEY", raising=False)
    from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway

    limited = OpenAICompatibleGateway(
        ProviderSettings(
            name="ollama_cloud",
            type="openai_compatible",
            base_url="https://ollama.com/v1",
            api_key_envs=("K1", "K2"),
            max_concurrent_per_key=3,
        ),
        timeout=30.0,
    )
    uncapped = OpenAICompatibleGateway(
        ProviderSettings(
            name="openai",
            type="openai_compatible",
            base_url="https://api.openai.com/v1",
            api_key_envs=("FAKE_OPENAI_KEY",),
            max_concurrent_per_key=0,
        ),
        timeout=30.0,
    )
    keyless = OpenAICompatibleGateway(
        ProviderSettings(
            name="openrouter",
            type="openai_compatible",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="FAKE_MISSING_KEY",
            max_concurrent_per_key=0,
        ),
        timeout=30.0,
    )
    gateway = RoutingGateway({"ollama_cloud": limited, "openai": uncapped, "openrouter": keyless})
    status = gateway.pool_status()
    assert set(status["providers"]) == {"ollama_cloud", "openai"}
    pool = status["providers"]["ollama_cloud"]["pool"]
    assert pool["keys"][0]["label"] == "OLLAMA_CLOUD 1"
    assert pool["keys"][1]["label"] == "OLLAMA_CLOUD 2"
    openai_pool = status["providers"]["openai"]["pool"]
    assert openai_pool["capacity"] is None
    assert [item["index"] for item in openai_pool["keys"]] == [0]
    assert openai_pool["keys"][0]["cap"] is None
    dumped = str(status)
    assert "fake-ollama-key" not in dumped
    assert "fake-openai-key" not in dumped

    assert gateway.is_key_quarantined("ollama_cloud", 0) is False
    assert limited._pool is not None
    limited._pool.quarantine(0, "extra usage balance is empty")
    assert gateway.is_key_quarantined("ollama_cloud", 0) is True
    assert gateway.is_key_quarantined("ollama_cloud", 1) is False


@pytest.mark.asyncio
async def test_routing_gateway_models_lists_the_rest_when_one_provider_fails(gateway: RoutingGateway):
    async def down(*, output_modalities: str | None = None) -> dict[str, Any]:
        raise RuntimeError("ollama down")

    gateway.gateways["ollama_cloud"].models = down

    listed = await gateway.models()

    assert listed["provider_errors"] == {"ollama_cloud": "ollama down"}
    assert {item["provider"] for item in listed["data"]} == {"openrouter"}


@pytest.mark.asyncio
async def test_routing_gateway_provider_models_raises_the_upstream_failure(gateway: RoutingGateway):
    async def down(*, output_modalities: str | None = None) -> dict[str, Any]:
        raise RuntimeError("ollama down")

    gateway.gateways["ollama_cloud"].models = down

    with pytest.raises(RuntimeError, match="ollama down"):
        await gateway.provider_models("ollama_cloud")
