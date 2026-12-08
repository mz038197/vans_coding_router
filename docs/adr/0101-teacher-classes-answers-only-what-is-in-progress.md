# Teacher Classes answers only what is in progress

Status: accepted. Amends ADR 0094 (Teacher Classes listed every Class, and an admin got ended Classes too). Amended by ADR 0103 (a Class ends at its end date) and ADR 0104 (each Class lists every Class Session with its status).

`POST /internal/teacher-classes` lists only the Classes in progress. An admin gets every Class in progress. Any other teacher gets the Classes in progress that the teacher owns. Each Class carries `class_sessions`: its Class Sessions in progress, each with `id` and `name`. A Class with no Class Session in progress is still listed, with an empty list. The refusal, the 400, and the 401 do not change.

One rule decides 進行中. A Class is in progress while its status is not `ended`. A Class Session is in progress while its Class is in progress, now is at or after its `session_at`, and now is before its `expires_at`. A sitting before its start (未開始, ADR 0039) is not in progress. The rule lives in `src/domain/class_session_in_progress.py`. The Portal's 進行中 tag uses `sessionInProgressAt` in `portal.html`. One case table, `tests/fixtures/class_session_in_progress_cases.json`, tests both, so the two cannot disagree.

The Personal API Key answer of the Key Check does not change. It still lists the Classes the holder may manage, ended ones included.

club-booking-board asks this to show a teacher only the Classes and Class Sessions in progress (its ADR 0007). road-test also calls this endpoint. After this change, its teachers and admins do not see ended Classes.

## Considered Options

- **A new endpoint, and the old one unchanged**: rejected. road-test will move to the same model, and two endpoints would then repeat each other.
- **Let each Partner Service filter by status and times**: rejected. Each one would keep its own copy of the rule, and it would drift from the Portal.
- **Count 未開始 as in progress, so a teacher can prepare before class**: rejected. It would disagree with the Portal tag and with the key check, which refuses a key before the start. A teacher sets the start time earlier instead.
