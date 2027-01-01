# Backend proxies Ollama usage; keys never leave the server

Teachers need usage on Portal without exposing Fly env keys. The router fetches `https://ollama.com/api/usage` server-side with `OLLAMA_CLOUD_API_KEY` and optional `OLLAMA_CLOUD_API_KEY_2`, then returns only a sanitized per-key overlay on the existing teacher upstream-pools path. The displayed quantity is Included Monthly Usage (ADR 0034). The browser never receives provider keys.

## Considered Options

- **Browser calls Ollama with a teacher-visible token**: rejected. It would send keys to the client and bypass the existing teacher-only upstream pools monitor permission.
- **Separate Portal usage endpoint with its own poll**: rejected. The usage overlay belongs on the same poll cycle as in-flight and Key Quarantine so the row stays one fact.

## Consequences

- Successful usage responses may be short-TTL cached (about 30–60s). Failures must not be long-cached; the next poll may retry.
- If a usage query returns no result for a key, the router uses the last cached amount for that key until the reset time. If the cache has no amount for the current period, the router marks usage unavailable for that key. The error does not hide in-flight counts or fail the monitor page.
