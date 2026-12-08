# Teacher Classes lists every Class Session with its status

Status: accepted. Amends ADR 0101 (each Class listed only its Class Sessions in progress).

`POST /internal/teacher-classes` still lists only the Classes in progress (ADR 0101, ADR 0103). Each Class now lists all its Class Sessions in `class_sessions`, each with `id`, `name`, `session_at`, and `status`. The `status` is one of:

- `upcoming`: not in progress, and its start is still ahead (未開始).
- `in_progress`: in progress by the one In Progress rule.
- `ended`: neither of the two.

The status comes from the same rule as the Portal tag (`sessionStatusAt` in `portal.html`). The list is ordered by `session_at`.

A teacher usually creates a Class Session in the Portal before the class starts and wants to prepare for it in club-booking-board. A list with only the Class Sessions in progress hid it until the start. The teacher also wants to look back at the last sitting.

Class Session Status (ADR 0102) also answers this `status`, from the same rule. Its `in_progress` field does not change. A Class Session that does not exist is answered `ended`, with no Class id, so the answer still does not tell whether the id exists. club-booking-board uses it to tell an upcoming Class Session in a Class that is not the teacher's from an ended one (its ADR 0008).

The Class Sessions of a Class come from one query for all the listed Classes, not one query per Class.

## Considered Options

- **Count 未開始 as in progress**: rejected again, for the reason in ADR 0101. 未開始 is not in progress. The list carries the status instead, and the In Progress rule does not change.
- **List 未開始 and in progress only, without ended**: rejected. club-booking-board copies a 堂課 from the previous Class Session and shows an ended sitting read-only, so it needs the ended ones too.
- **Let the Partner Service compute the status from the times**: rejected. It would keep a second copy of the rule (ADR 0101).

## Consequences

- club-booking-board decides what a teacher may do from `status` (its ADR 0008).
- road-test also calls Teacher Classes, but it does not read `class_sessions`, so this change does not affect it.
- The answer grows with the number of sittings of a Class.
