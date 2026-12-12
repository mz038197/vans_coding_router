# Student Check contract (ADR 0109)

A Partner Service asks whether one student is still a student of one Class Session. A website signs
a student in with `openid student`, keeps the `sub` (student id) and the `class_session_id` of the
Student ID Token in its own signed cookie, and asks this instead of holding the student's key.

Request: `POST {ROUTER_URL}/internal/student-check`
  headers `Authorization: Bearer <Service Credential>`, `Content-Type: application/json`
  body `{"student_id": 1234, "class_session_id": 789}`

The router applies the Key Check rule to that student's Classroom API Key for that Class Session.
The verdict is the one the Key Check gives for that key.

- 200 `accepted.json`: the key passes. The fields are the fields of the Key Check answer for a
  Classroom API Key (`docs/contracts/key-check/classroom-accepted.json`). `display_name` is the
  Display Name now, for display only.
- 200 `refused.json`: the key does not pass. `reason` is one of the Key Check causes, and `message`
  is the notice for that cause:
  - `invalid`: the student never joined that Class Session, or the ids do not exist.
  - `disabled`: the teacher disabled the student.
  - `expired`: the Class Session ended, or its Class is not active or past its end.
  - `not_started`: the teacher moved the start later, and it is still ahead.
- 400 `bad-request.json`: the body is not a JSON object with an integer `student_id` and an integer
  `class_session_id`.
- 401 `unauthorized.json`: the Service Credential is missing or wrong, the same answer the Key Check
  gives.
- 429 `rate-limited.json`: this Partner Service went over its per-minute limit. The Student Check and
  the Key Check share one limit. Each refused call sends an ERROR Signal.

Any Partner Service may ask about any student. The answer carries no email, no Google subject, and
no key.
