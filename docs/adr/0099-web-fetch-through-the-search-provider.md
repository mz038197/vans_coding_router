# Web Fetch reads named pages through the search provider, and search and fetch are logged like Decision

Status: accepted and implemented on 2026-12-01. Design settled with the owner on 2026-12-01. This ADR supersedes two parts of ADR-0036: "Open pages for the caller: not now" and "A search writes no Prompt Log".

MiTAC Agent Builder now reaches the router through vans-mcp-server tools. An agent there has no shell, so search excerpts are all it can read; it cannot open the page that a search found. The router gains Web Fetch: the caller names one to three addresses, and the router asks Tavily Extract to open them and return the readable text of each page. The router itself never connects to a named address, so ADR-0036's concern, "the router would fetch any address a student names", does not apply: Tavily does the fetch.

## Decision

- **Call.** `POST /v1/fetch` with one to three addresses and an optional `query`. The router always asks for `basic` depth and Markdown. With a `query`, Tavily answers with the three most relevant chunks of each page (about 800 characters each). The router cuts each page at 20,000 characters and marks the cut. The cut applies with a `query` too, but the chunks seldom reach it. A page that Tavily cannot open is reported for that page; the call still answers.
- **Request limits.** Each address has a maximum of 2,048 characters. It is an `http` or `https` address with a host. A bad address list gets 400 `invalid_urls`. A `query` has 1 to 1,000 characters, and a bad `query` gets 400 `invalid_query`. When both are bad, the router refuses the addresses.
- **Own refusal codes.** Fetch refuses with its own codes: 403 `web_fetch_disabled` when the switch is off, and 503 `web_fetch_unavailable` when no search key is configured. The same handlers as search answer them, in the same shapes.
- **Timeout.** The router waits 60 seconds for Tavily Extract. A search waits 30 seconds, because opening pages takes longer than a search.
- **Switch.** Web Fetch is a separate concept from Web Search, but the same Class Session switch governs both. Portal renames the switch to 網路搜尋與讀取. The stored column stays `web_search_enabled`. A Personal API Key may always fetch, as it may always search.
- **No per-minute limit on fetch.** Search keeps its limit of ten a minute per key. The owner chose to watch real use before limiting fetch.
- **Logging follows Decision.** A search or a fetch that answered adds one Token Usage record with no tokens, whether or not prompt logging is on, so a teacher can see who searched and read how much. When prompt logging is on, it also stores one Prompt Log under the fixed model name `web-search` or `web-fetch`. A search log holds its queries and the titles and links it found. A fetch log holds the addresses and the outcome and length of each page. Neither stores excerpts or page text: that text belongs to third parties and is long. The provider's name is not the model name, because the provider is the operator's choice (ADR-0036).

## Considered Options

- **vans-mcp-server fetches pages itself**: rejected. That service would then have to refuse private and internal addresses on its own, which is the risk ADR-0036 declined.
- **Let the agent fetch through the student's shell**: rejected for Agent Builder, which has no shell. It is also the path that cost about a million input tokens in ADR-0036, because raw HTML is long.
- **A second teacher switch for fetch**: rejected by the owner. A teacher who opens search expects the agent to be able to read what it found.
- **Share the search limit, or give fetch its own limit**: rejected for now. An agent usually searches once and then reads two or three pages, so a shared limit runs out fast.
- **Keep search unlogged while fetch is logged**: rejected. One switch governs both, so a teacher should see both the same way.

## Consequences

- With no fetch limit, a runaway agent can spend Tavily credits quickly. Extract costs 1 credit for every 5 pages it opens, and failed pages are free. The free plan holds 1,000 credits a month. Token Usage is how a teacher or the owner sees it.
- Tavily's documents do not say whether every public address opens, whether a page without a `query` is ever cut, or what rate limit applies to Extract. The router's own 20,000-character cut does not depend on the answer.
- VansPod is not changed. Its glossary already says that a coding agent reading a known address on the student's own computer is not Web Search and is not governed by the switch.
