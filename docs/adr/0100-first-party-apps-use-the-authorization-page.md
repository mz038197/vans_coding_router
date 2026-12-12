# First-party apps use the Authorization Page

Status: accepted. Amends ADR 0094 and ADR 0004 (Nickname Redeem is no longer in the extension, and Sign-in Handoff is gone). Amended by ADR 0109 (`openid classroom` is now `openid student key`).

VansPod and the Vans VS Code extension each had their own way to join a sitting: a nickname form that called `/extension/sessions/nickname-redeem`, and Google login with a Sign-in Handoff through `vscode://` or a paste code. Each app had to copy the redeem rules and its error messages. They now join through the Authorization Page, like every other OAuth Client. The student types the Invite Code on that page and picks Nickname Redeem or Google there.

## Decisions

- **Scope `openid classroom`**: it returns the Classroom API Key, as `classroom` does, and also a Student ID Token. A client that asks only for `classroom` gets the same answer as before.
- **Student ID Token**: a JWT signed with the same keys as the teacher ID token. Its claims are `sub`, `name` (the Display Name), `class_id`, `class_name`, `class_session_id`, `session_name`, and `login_method` (`nickname` or `google`), plus `iss`, `aud`, `iat`, and `exp`. When the authorization request has a `nonce`, the token from the code exchange echoes it, as the teacher ID token does. A refreshed token has no `nonce`. It lasts until the sitting's expiry. It carries no email, Google subject, Invite Code, or key. It is for display only. It never proves that the key still works.
- **Two public clients**: `vanspod` and `vans-classroom-extension`. They have no client secret, because an app on a student's computer cannot keep one. PKCE protects the code. Both may ask only for `openid classroom`.
- **Loopback redirect URIs match any port**: a registered `http://127.0.0.1/...` or `http://localhost/...` redirect URI matches the same URI on any port (RFC 8252). VansPod's port can change. All other redirect URIs still match exactly.
- **Removed**: Sign-in Handoff, `/auth/extension/complete`, the `extension` Google login client, `POST /extension/sessions/redeem`, and `POST /extension/sessions/nickname-redeem`. No student has installed an app that uses them, so there is no transition period.

## Considered Options

- **Put the fields in the token response**: rejected. The response would no longer be standard OAuth, and only the moment of login would have the data.
- **A userinfo endpoint**: rejected for now. It costs one more call after each login. The Student ID Token gives the same data in the same response.
- **Make the access token a JWT**: rejected for the same reasons as `vcr_at_` in ADR 0094. The key is also the model API key and the Key Check input.
- **Move the Portal to the Authorization Page**: rejected. The Portal is on the same server, and it needs its Portal Session cookie anyway.

## Consequences

- Google login stays in the router. The Authorization Page uses it for its Google choice, and the Portal uses it for its own login.
- `pegasi_router` keeps Sign-in Handoff. The Pegasi extension must not take the upstream change that removes it.
