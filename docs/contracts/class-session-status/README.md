# Class Session Status contract (ADR 0102)

A Partner Service asks whether one Class Session is in progress. club-booking-board asks this
when a share link opens, so the link stops working when its Class Session ends (its ADR 0007).

Request: `POST {ROUTER_URL}/internal/class-session-status`
  headers `Authorization: Bearer <Service Credential>`, `Content-Type: application/json`
  body `{"class_session_id": 301}`

- 200 `in-progress.json`: the Class Session is in progress. `class_id` is the Class it belongs to.
- 200 `not-in-progress.json`: the Class Session is not in progress: before its start (未開始),
  at or after its end, or its Class has ended. A Class Session that does not exist gets the same
  answer, so the answer does not tell whether the id exists. This answer has no `class_id`.
- 400 `bad-request.json`: the body is not a JSON object with an integer `class_session_id`.
- 401 `unauthorized.json`: the Service Credential is missing or wrong, the same answer Teacher
  Classes and the Key Check give.

In progress uses the one rule of ADR 0101 and ADR 0103: the Class status is not `ended`, the Class
`ends_at`, if it has one, has not passed, and now is at or after the Class Session's `session_at`
and before its `expires_at`. Teacher Classes gives a Class Session `status: "in_progress"` exactly when
this endpoint answers `in_progress: true` for it.

This is not the Key Check verdict. The Key Check uses the same Class rule, but it also looks at the
key and its user. A Partner Service that needs the key verdict asks the Key Check.

The call is not counted by the Key Check rate limit. The answer carries no name, no email, and no key.
