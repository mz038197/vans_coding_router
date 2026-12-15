# Discovery contract (ADR 0094, ADR 0114)

A Partner Service or a program reads the router's metadata here.

Request: `GET {ROUTER_URL}/.well-known/openid-configuration` or
`GET {ROUTER_URL}/.well-known/oauth-authorization-server`. Both give the same answer. No credential
is needed.

- 200 `openid-configuration.json`: the example for a router at `https://router.test`. Every address
  starts with the router's public URL.
- `end_session_endpoint`: `GET {ROUTER_URL}/oauth/logout` (ADR 0114). A website's 登出 clears its own
  cookie, then sends the browser there with a 303. Send `client_id` and `post_logout_redirect_uri`.
  No `id_token_hint` is needed, and there is no confirmation page. The router ends the browser's
  Router Sign-in, deletes its cookie, and sends the browser to Google's sign-out. It does not return
  to the website.
- `id_token_signing_alg_values_supported` has one value: the algorithm of the router signing key.
  It is `RS256` for an RSA key and `ES256` for an EC P-256 key. The example shows an RSA key.
- `claims_supported` includes `sid`, the id of the Router Sign-in that made an ID token. See
  `docs/contracts/id-token/README.md`.

The test `test_discovery_matches_the_contract_example` checks the example against the real answer.
