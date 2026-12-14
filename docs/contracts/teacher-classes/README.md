# Teacher Classes contract (ADR 0094)

A Partner Service asks which Classes a user may manage, answered the way the Key Check answers a
Personal API Key. A teacher surface signs in with `openid teacher`, learns the user id from the ID
token, and asks this instead of holding the teacher's key.

Request: `POST {ROUTER_URL}/internal/teacher-classes`
  headers `Authorization: Bearer <Service Credential>`, `Content-Type: application/json`
  body `{"user_id": 42, "sid": 9001}`

`sid` is the `sid` claim of the teacher ID token: the id of the Router Sign-in that made the token
(ADR 0114). The website keeps it in its signed cookie next to the user id. The router first checks
the Router Sign-in. When it has ended (a sign-out, a revoke, a switch to another user, a role
change, a suspension, or the two-hour limit), or when it belongs to another user, the answer is
`signed-out.json`. For the switch only (ADR 0114, Rollout), `sid` is optional: a request without
`sid` gets the answer as before. A later router change makes `sid` required.

- 200 `accepted.json`: the user holds the teacher or admin role (role table, ADR 0078) and is active.
  `classes` lists only the Classes in progress (ADR 0101). `is_admin: true` lists every Class in
  progress; otherwise the Classes in progress that the user owns. An ended Class is never listed.
  Each Class has `class_sessions`: all its Class Sessions, ordered by `session_at` (ADR 0104).
  Each has `id`, `name`, `session_at` (ISO 8601), and `status`:
  - `in_progress`: in progress. The Class status is not `ended`, the Class `ends_at`, if it has one,
    has not passed (ADR 0103), and now is at or after `session_at` and before `expires_at`.
  - `upcoming` (未開始): not in progress, the Class is in progress, and its `session_at` parses and
    is still ahead.
  - `ended`: neither of the two.
  The Portal tag (`sessionStatusAt`) uses the same rule. A Class with no Class Session has
  `class_sessions: []`. The Class Sessions of all listed Classes come from one query.
- 200 `refused.json`: the user is unknown, disabled, or holds neither the teacher nor the admin role.
- 200 `signed-out.json`: the Router Sign-in that `sid` names has ended, or it belongs to another
  user. `reason` is `signed_out`. The format is the same as `refused.json`. Clear the website's
  sign-in cookie.
- 400 `bad-request.json`: the body is not a JSON object with an integer `user_id`, or it has a `sid`
  that is not an integer.
- 401 `unauthorized.json`: the Service Credential is missing or wrong, the same answer the Key Check gives.

The answer carries no email, no Google subject, and no key.
