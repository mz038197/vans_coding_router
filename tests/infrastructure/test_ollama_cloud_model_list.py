"""The Ollama Cloud model list comes from /api/tags, because only that list has capabilities (ADR 0123)."""

import httpx
import pytest

from src.domain.errors import UpstreamServiceError
from src.infrastructure.config import ProviderSettings
from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
from src.infrastructure.gateways.routing_gateway import RoutingGateway


def _routing(monkeypatch, reply: httpx.Response, requests: list[httpx.Request]) -> RoutingGateway:
    monkeypatch.setenv("OLLAMA_LIST_KEY", "secret")
    gateway = OpenAICompatibleGateway(
        ProviderSettings(name="ollama_cloud", base_url="https://ollama.test/v1", api_key_env="OLLAMA_LIST_KEY")
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return reply

    gateway._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return RoutingGateway({"ollama_cloud": gateway})


@pytest.mark.asyncio
async def test_the_list_keeps_its_model_ids_and_gives_the_capabilities(monkeypatch):
    requests: list[httpx.Request] = []
    models = [
        {"name": "kimi-k3", "model": "kimi-k3", "capabilities": ["completion", "vision"]},
        {"name": "clef:27b", "model": "clef:27b", "capabilities": ["decision"]},
        {"name": "old:1b"},
        {"model": "no-name"},
    ]
    routing = _routing(monkeypatch, httpx.Response(200, json={"models": models}), requests)

    listed = await routing.provider_models("ollama_cloud")

    assert [str(request.url) for request in requests] == ["https://ollama.test/api/tags"]
    assert [(item["id"], item["capabilities"]) for item in listed["data"]] == [
        ("ollama_cloud@kimi-k3:cloud", ["completion", "vision"]),
        ("ollama_cloud@clef:27b-cloud", ["decision"]),
        ("ollama_cloud@old:1b-cloud", None),
    ]
    await routing.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [httpx.Response(503, text="down"), httpx.Response(200, json={"error": "no list"})])
async def test_a_reply_with_no_list_is_a_failure(monkeypatch, reply):
    routing = _routing(monkeypatch, reply, [])

    with pytest.raises(UpstreamServiceError):
        await routing.provider_models("ollama_cloud")
    await routing.shutdown()
