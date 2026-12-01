"""What the Tavily search and extract adapters share: the backend name and how a failure reads."""

from typing import Any

import httpx

BACKEND_NAME = "tavily"


def unreachable_reason(exc: httpx.RequestError) -> str:
    # httpx timeouts usually carry no message of their own.
    if isinstance(exc, httpx.TimeoutException):
        return "request timed out"
    return str(exc) or type(exc).__name__


def error_body(response: httpx.Response) -> Any:
    # Tavily reports errors as {"detail": {"error": "..."}}; flatten that into what the upstream-failure shape reads.
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return response.text
    if isinstance(detail, dict) and isinstance(detail.get("error"), str):
        return {"error": detail["error"]}
    if isinstance(detail, str):
        return {"error": detail}
    return response.text
