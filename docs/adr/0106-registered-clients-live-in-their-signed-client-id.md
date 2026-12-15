# Registered Clients live in their signed client_id

Status: accepted. Amends ADR 0094 (an OAuth Client is no longer only one that the router configuration names). Amended by ADR 0109 (a Registered Client asks for `student key`).

VS Code and other MCP clients answer a 401 with Dynamic Client Registration (RFC 7591). The router had no registration endpoint, so a student in VS Code had to paste a `vcr_sk_` key by hand. The router now serves `POST /oauth/register`, and both discovery documents name it as `registration_endpoint`. A program that registers itself this way is a Registered Client. A client that the configuration names is a Configured Client.

## Decisions

- **Only programs on the student's computer can register.** Each redirect URI must be an `http` loopback URI (`127.0.0.1` or `localhost`, any port, RFC 8252) or must match exactly one entry of a configured list. Today that list has `https://vscode.dev/redirect` and `https://insiders.vscode.dev/redirect`. Microsoft owns both hosts. VS Code desktop sends both URIs in each registration, with two loopback URIs. Before VC-136, the list did not have the `insiders` URI, and the registration of VS Code failed. Any other URI gets `invalid_redirect_uri`. The registration endpoint has no authentication, and the Authorization Page hands out a Classroom API Key, which is also a `/v1` model key. If any `https` URI were accepted, a website could register as "VansPod" and collect the keys of students.
- **Scope `classroom` only.** A request with no scope gets `classroom`. Any other scope gets `invalid_client_metadata`. A Registered Client never gets `openid teacher`.
- **Public clients only.** `token_endpoint_auth_method` must be `none` or absent, or the request gets `invalid_client_metadata`. No secret is issued. PKCE S256 applies as for every client. The refresh token of ADR 0096 is bound to the `client_id`.
- **The `client_id` is the registration.** It is `rc_` followed by an HMAC-signed payload that holds the redirect URIs, `client_name`, scope, and `client_id_issued_at`. It has no expiry. The HMAC key comes from `auth.session_secret` with the purpose label `vcr-oauth-registered-client`, as the code and refresh token keys do. `client_name` is at most 64 characters, and there are at most 5 redirect URIs. A Configured Client name must not start with `rc_`; the router checks this at start.
- **Unsupported grant and response types are ignored.** When the request has `grant_types`, it must be a list of strings that includes `authorization_code`. When the request has `response_types`, it must be a list of strings that includes `code`. If not, the request gets `invalid_client_metadata`. The router ignores all other values in these lists, as RFC 7591 §3.2.1 allows. VS Code desktop asks for the `urn:ietf:params:oauth:grant-type:device_code` grant. Before VC-135, the router refused that value, and the registration of VS Code failed.
- **The response.** `201` with `client_id`, `client_id_issued_at`, `redirect_uris`, `scope`, `token_endpoint_auth_method: none`, `grant_types: [authorization_code, refresh_token]`, and `response_types: [code]`. The response has `client_name` only when the client sent one. Other request fields, such as `logo_uri` or `software_id`, are ignored. There is no RFC 7592 management (`registration_access_token`, `registration_client_uri`).
- **No rate limit.** A registration stores nothing and costs one HMAC.
- **The Authorization Page does not trust the name.** For a Registered Client it shows the name, then a note that the program registered itself and VCRouter did not check its name. The note also tells where the program runs: on this computer (loopback) or in VS Code for the Web (`vscode.dev` or `insiders.vscode.dev`). The note shows even when the name equals the name of a Configured Client. A client with no name shows as「未命名的程式」.

## Considered Options

- **Store Registered Clients in the database**: rejected. It needs a table, a migration, cleanup of old rows, and protection against mass registration on an endpoint with no authentication. There is nothing to revoke one by one: the client is public and runs on the student's computer, and the Classroom API Key has its own ways to end.
- **Accept any `https` redirect URI, or add MiTAC Agent Builder's host**: rejected. See the first decision. Agent Builder stays a Configured Client with a secret.
- **A separate secret for signing `client_id`**: rejected. It is one more secret to manage. Rotation of `auth.session_secret` is rare, and after one, VS Code only registers again.
- **A `client_id` that expires**: rejected. VS Code keeps a `client_id` and may not register again when it stops working.

## Consequences

- Rotation of `auth.session_secret` ends every Registered Client and every pending authorization code and refresh token. Each MCP client must register again.
- Rotation of `auth.session_secret` does not end a Router Sign-in. A Router Sign-in is a random token, and the router stores only its hash (ADR 0005, ADR 0113). No key from `auth.session_secret` signs it. This ADR first said that a rotation ends every Portal Session. That was never true. The steps of a rotation and their effect on students are in `guide/DEPLOYMENT.md`.
- A single Registered Client cannot be revoked. To stop a misused key, disable the student or end the sitting, as before.
- A program on the student's computer can register under any name. The Authorization Page note is the only defense against a false name, and that program could already read what the student types.
- `client_id` values are long. They are not stored, so the length costs nothing on the router.
- Glossary: `GLOSSARY.md` (OAuth Client, Configured Client, Registered Client).
