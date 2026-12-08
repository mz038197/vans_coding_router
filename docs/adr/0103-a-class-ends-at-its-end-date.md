# A Class ends at its end date

Status: accepted. Amends ADR 0101 (the In Progress rule looked only at the Class status).

A Class is in progress while its status is not `ended` and its `ends_at`, if it has one, has not passed. The one In Progress rule in `src/domain/class_session_in_progress.py` checks both. The Portal's `sessionInProgressAt` checks both too. The shared case table `tests/fixtures/class_session_in_progress_cases.json` gets cases with `ends_at`.

The Key Check uses the same Class rule for a Classroom API Key. Before this, it refused a key when the Class status was not `active` or `ends_at` had passed, and the In Progress rule only checked "status is not `ended`". Teacher Classes then listed a Class whose students the Key Check already refused.

## Considered Options

- **Keep the status as the only signal, and let the teacher set it to ended**: rejected. A teacher who forgets sees the Class in club-booking-board while every student key is refused.
- **Make the Key Check ignore `ends_at`**: rejected. The end date is what a teacher sets when the Class is created; it should stop the keys.

## Consequences

- Teacher Classes and Class Session Status stop listing a Class after its end date, with no change to its status. road-test also calls Teacher Classes, so its teachers no longer see a Class after its end date.
- A Class status other than `active` and `ended` now counts as in progress for the Key Check as well. Today there is no such status.
