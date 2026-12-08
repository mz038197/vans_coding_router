# Class Session Status answers whether a Class Session is in progress

Status: accepted. Amended by ADR 0104 (the answer also carries the Class Session status).

A Partner Service calls `POST /internal/class-session-status` with a Class Session id. The router answers whether that Class Session is in progress. A Class Session in progress is answered with its Class id. The call uses the Service Credential, and its 400 and 401 have the same form as Teacher Classes (ADR 0094). The contract is in `docs/contracts/class-session-status/`.

The answer uses the one 進行中 rule of ADR 0101, in `src/domain/class_session_in_progress.py`. So Teacher Classes lists a Class Session exactly when this endpoint answers that it is in progress.

A Class Session that does not exist gets the same answer as one not in progress, with no Class id. The answer does not tell a caller which ids exist.

club-booking-board asks this when a share link opens. The link stops working when its Class Session ends (its ADR 0007).

## Considered Options

- **Answer with the Key Check rule** (the Class is active and its own end has not passed): rejected. A Class Session could then be in the teacher's list and still have a dead share link, or the reverse.
- **Answer 404 for an unknown id**: rejected. It tells a caller which ids exist, and club treats both cases the same.
- **Let club read Teacher Classes for the owner instead**: rejected. A share link has no signed-in teacher, and club would need the owner id and a second rule.
