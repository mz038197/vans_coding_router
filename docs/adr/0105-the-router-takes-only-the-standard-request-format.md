# The router takes only the standard request format

Status: accepted. Narrows ADR 0092 (what the Anthropic translation accepts).

The router has one interface for every client: the standard Responses and chat completions requests, with tools as top-level `function` tools. The router does not know the private formats of a client, such as Codex. A client that sends its own formats goes through VansPod, and VansPod changes those formats into the standard ones before the request reaches the router (VansPod ADR 0004).

The router still translates a standard request into the format of each provider, for example the Anthropic Messages API (ADR 0092). That translation is a provider concern, so it stays in the router.

An item or a tool that is not in the standard format is a client concern. The router does not add a rule for it. It refuses the request with a clear error, or drops a tool that the provider cannot use, as before.

The first case was the Codex `configuration_update` input item. A rule that skipped it in the Anthropic translation was added and then removed. VansPod drops the item (VansPod 0.5.9). The second case was a Codex tool `namespace` group. The Anthropic translation dropped it, so Claude got no tools. VansPod now flattens the group into top-level `function` tools.

## Considered Options

- **Teach the router each client format**: rejected. Each client would add rules to the router, and the same format would be handled in two places.
- **Pass a client format through to the provider**: rejected. Only some providers know a client format, so a request would work on one model and fail on another.

## Consequences

- A Codex student must use a VansPod version that converts the format. With an older version, the router refuses the request.
- A fix for a client format goes into VansPod and reaches the students with a VansPod release, not with a router deploy.
