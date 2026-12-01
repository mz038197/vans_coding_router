from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class WebFetchPage:
    """One named page: its readable Markdown, or the reason the provider could not open it."""

    url: str
    text: str | None = None
    error: str | None = None


class WebFetchPort(Protocol):
    async def fetch(self, urls: list[str], query: str | None) -> list[WebFetchPage]:
        """Have the provider open each named page. The router never connects to the address itself.

        It answers one page for each address, in the same order. With a `query`, each page
        holds only the chunks most relevant to it.
        """
        ...
