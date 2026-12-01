from typing import Any

import httpx

from src.domain.errors import ServiceUnavailableError, UpstreamServiceError
from src.domain.ports.web_fetch import WebFetchPage
from src.infrastructure.search.tavily_web_search import BACKEND_NAME, _error_body, _unreachable_reason

TAVILY_EXTRACT_URL = "https://api.tavily.com/extract"
CHUNKS_PER_PAGE = 3
NO_ANSWER_FOR_PAGE = "提供者沒有回覆這個網址"


class TavilyWebFetch:
    """Tavily Extract at basic depth, as Markdown. Tavily opens the pages; the router never does (ADR-0099)."""

    def __init__(
        self,
        api_key: str,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport

    async def fetch(self, urls: list[str], query: str | None) -> list[WebFetchPage]:
        body: dict[str, Any] = {"urls": list(urls), "extract_depth": "basic", "format": "markdown"}
        if query is not None:
            body["query"] = query
            body["chunks_per_source"] = CHUNKS_PER_PAGE
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            try:
                response = await client.post(
                    TAVILY_EXTRACT_URL,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=body,
                )
            except httpx.RequestError as exc:
                raise ServiceUnavailableError(f"{BACKEND_NAME} unavailable: {_unreachable_reason(exc)}") from exc
        if response.status_code >= 400:
            raise UpstreamServiceError(
                status_code=response.status_code,
                backend=BACKEND_NAME,
                body=_error_body(response),
            )
        opened, failed = _read_reply(response)
        return _pages_in_request_order(urls, opened, failed)


def _read_reply(response: httpx.Response) -> tuple[list[WebFetchPage], list[WebFetchPage]]:
    try:
        reply = response.json()
        results = reply["results"]
        failed_results = reply.get("failed_results") or []
    except (ValueError, KeyError, TypeError, AttributeError):
        results = failed_results = None
    if not isinstance(results, list) or not isinstance(failed_results, list):
        raise UpstreamServiceError(
            status_code=502,
            backend=BACKEND_NAME,
            body={"error": "Tavily returned an unreadable extract reply"},
        )
    opened = [
        WebFetchPage(url=str(item.get("url") or ""), text=str(item.get("raw_content") or ""))
        for item in results
        if isinstance(item, dict)
    ]
    failed = [
        WebFetchPage(url=str(item.get("url") or ""), error=str(item.get("error") or NO_ANSWER_FOR_PAGE))
        for item in failed_results
        if isinstance(item, dict)
    ]
    return opened, failed


def _pages_in_request_order(
    urls: list[str], opened: list[WebFetchPage], failed: list[WebFetchPage]
) -> list[WebFetchPage]:
    """One page per named address, in the caller's order, under the caller's spelling.

    Tavily may answer under another spelling of an address (a trailing slash, a redirect).
    A page that matches no address exactly goes to the next address still without an answer.
    """
    pending = opened + failed
    answers: dict[int, WebFetchPage] = {}
    for index, url in enumerate(urls):
        match = next((page for page in pending if page.url == url), None)
        if match is not None:
            pending.remove(match)
            answers[index] = match
    for index in range(len(urls)):
        if index not in answers and pending:
            answers[index] = pending.pop(0)
    return [
        WebFetchPage(url=url, text=answers[index].text, error=answers[index].error)
        if index in answers
        else WebFetchPage(url=url, error=NO_ANSWER_FOR_PAGE)
        for index, url in enumerate(urls)
    ]
