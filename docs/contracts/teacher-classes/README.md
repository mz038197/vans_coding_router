# Teacher Classes contract (ADR 0094)

A Partner Service asks which Classes a user may manage, answered the way the Key Check answers a
Personal API Key. A teacher surface signs in with `openid teacher`, learns the user id from the ID
token, and asks this instead of holding the teacher's key.

Request: `POST {ROUTER_URL}/internal/teacher-classes`
  headers `Authorization: Bearer <Service Credential>`, `Content-Type: application/json`
  body `{"user_id": 42}`

- 200 `accepted.json`: the user holds the teacher or admin role (role table, ADR 0078) and is active.
  `classes` lists only the Classes in progress (ADR 0101). `is_admin: true` lists every Class in
  progress; otherwise the Classes in progress that the user owns. An ended Class is never listed.
  Each Class has `class_sessions`: only its Class Sessions in progress, each with `id` and `name`,
  ordered by `id`. A Class with no Class Session in progress has `class_sessions: []`.
  In progress: the Class status is not `ended`, the Class `ends_at`, if it has one, has not passed
  (ADR 0103), and now is at or after the Class Session's `session_at` and before its `expires_at`. A Class Session before its start (未開始) is not in
  progress. The Portal 進行中 tag uses the same rule.
- 200 `refused.json`: the user is unknown, disabled, or holds neither the teacher nor the admin role.
- 400 `bad-request.json`: the body is not a JSON object with an integer `user_id`.
- 401 `unauthorized.json`: the Service Credential is missing or wrong, the same answer the Key Check gives.

The answer carries no email, no Google subject, and no key.
