# Agent Builder redirect URIs stay http as a known risk

Status: accepted (VC-202). Records a known risk of ADR 0094. Changes no config.

The Configured Client `agent-builder` has six redirect URIs in `config/router.prod.yaml`. Each one is `http://` on a school or VPN address. The six Agent Builder hosts cannot be set up for https, so the redirect URIs stay http.

## The risk

The Authorization Page returns the authorization code to Agent Builder in the redirect URL. On http, that URL travels in plain text. A person on the same network can see the code.

The code alone does not get a token. At `/oauth/token`, the router also requires these items:

1. **The client secret**: `agent-builder` has `client_secret_sha256`, so the router refuses a token request without the correct secret (`invalid_client`, 401).
2. **The PKCE verifier**: every authorization request must carry an S256 `code_challenge`. The token request must carry the `code_verifier` that matches it. Without one, the router refuses with `invalid_request`. With one that does not match, it refuses with `invalid_grant`.

These limits also apply to the code:

- It lives for 60 seconds.
- It works one time only.
- It works only for the client that asked for it, with the same `redirect_uri`.

The secret stays on the Agent Builder server. The verifier never leaves the Agent Builder side. A person who sees only the redirect URL cannot exchange the code. So this is a known risk, not a direct hole.

## Considered Options

- **Change the six redirect URIs to https**: rejected. The hosts cannot be set up for https.
- **Remove the http redirect URIs**: rejected. Agent Builder sign-in would stop on those hosts.

## Consequences

- The risk stays small only while both checks stay. If `agent-builder` loses its secret, or the router no longer requires PKCE for it, open this decision again.
- An Agent Builder host that gets https should change its redirect URIs to https at that time.
- The Agent Builder pages on these hosts also use http. That traffic belongs to the platform operator, not to the router. This ADR does not cover it.
- Tests: `test_client_with_a_secret_must_authenticate`, `test_pkce_s256_is_required`, `test_missing_verifier_is_invalid_request`, and `test_pkce_verifier_mismatch_is_invalid_grant` in `tests/presentation/fastapi/test_oauth_authorization_server.py`.
