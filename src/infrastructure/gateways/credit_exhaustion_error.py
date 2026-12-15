"""Credit Exhaustion error shared by gateways whose upstream has no 402 marker (Anthropic, OpenAI)."""

from __future__ import annotations

import json
from typing import Any

from src.domain.errors import UpstreamServiceError


def default_credit_exhaustion_message(provider_label: str) -> str:
    return f"{provider_label} credit is exhausted or a spend limit was reached"


def credit_exhaustion_error(message: str, *, backend: str, upstream: Any = None) -> UpstreamServiceError:
    # These upstreams send no OpenRouter or Ollama marker, so the router's provider-agnostic
    # checks (vcr-auto, operator alerts) would miss them. Re-shape them as a 402 Credit
    # Exhaustion; the student still reads the upstream's own message.
    body: dict[str, Any] = {"error": {"type": "payment_required", "message": message}}
    if upstream is not None:
        body["upstream"] = json_or_text(upstream)
    return UpstreamServiceError(status_code=402, backend=backend, body=body)


def json_or_text(value: Any) -> Any:
    """Parse a JSON body; keep text that is not JSON as text. Other values pass unchanged."""
    if isinstance(value, (bytes, str)):
        try:
            return json.loads(value)
        except ValueError:
            return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
    return value
