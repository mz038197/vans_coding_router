# OAuth token contract for `openid student` (ADR 0109)

A website signs a student in with `openid student`. It exchanges the authorization code at the
token endpoint and gets only an identity, never a Classroom API Key.

Request: `POST {ROUTER_URL}/oauth/token`
  form body `grant_type=authorization_code`, `code`, `redirect_uri`, `code_verifier`, and the client
  authentication of that Configured Client.

- 200 `student-accepted.json`: the student passes the Key Check rule. The answer has `id_token`,
  `token_type`, `expires_in` and `scope`, and nothing else: no `access_token` and no
  `refresh_token`.
  - `id_token` is the Student ID Token. The router signs it with RS256 when its signing key is an
    RSA key, and with ES256 when its signing key is an EC P-256 key. The header `alg` tells which.
    Verify it with `{ROUTER_URL}/oauth/jwks`.
    Its claims are in `docs/contracts/id-token/student-claims.json`.
  - `expires_in` is the number of seconds until the Class Session ends.
  - `scope` is `openid student`.
- 400 `invalid_grant`: the student fails the Key Check rule (disabled, or the Class Session ended),
  or the code is not good.

The test `test_openid_student_token_and_claims_match_the_contract_examples` checks both examples
against the real answer.
