# Only the holder reads a Personal Prompt Log

Status: accepted (VC-139).

A Personal API Key call has always stored a Prompt Log with no Class and no Class Session. Nobody could read it, because both read queries joined `classes`. The glossary also defined a Prompt Log as a student call for a Class. VC-139 lets the holder read these logs in Portal. A Prompt Log is now a Classroom Prompt Log or a Personal Prompt Log.

## Decisions

- **Only the holder reads the content.** `GET /me/prompt-logs` and `GET /me/prompt-logs/{log_id}` return a row only when `user_id` is the caller and `session_id` is NULL. The queries do not join `classes`. The list takes `keyword`, `start_at`, `end_at`, and `resource_type`. The keyword does not match the user name or email.
- **Filter by Resource Type (VC-200).** `resource_type` keeps only the rows whose endpoint belongs to that Resource Type, as `src/domain/log_resource_type.py` defines it. The filter runs in the query, before the row limit, and it counts as a filter for the limit. An unknown `resource_type` returns 400. An older row with no stored endpoint belongs to no type, so it shows only when no type is given. `GET /me/log-resource-types` returns the types and their Portal labels to a signed-in user. The class list takes the same `resource_type`.
- **An admin does not read another holder's content.** An admin keeps the usage count and the delete action. No admin endpoint returns the content of a Personal Prompt Log.
- **One 404 for every miss.** The detail endpoint returns 404 when the log does not exist, belongs to another user, or has a session. A caller cannot learn that another log exists.
- **No role check.** The endpoints need a signed-in user. A user with no Personal API Key has no such rows and gets an empty list.
- **No schema change.** Archived rows have left `prompt_logs`, so they do not appear, as in the class list.

## Considered Options

- **Let an admin read all Personal Prompt Logs**: rejected. A Personal Prompt Log holds a teacher's own work. An admin can already count and delete these rows, which is enough to run the service.
- **Show Personal Prompt Logs in the class list**: rejected. They have no Class, and the class list must stay unchanged.

## Consequences

- An admin cannot audit what a teacher sent through a Personal API Key. A misuse case needs the holder's help.
- Personal Prompt Logs younger than Archive Age appear as soon as this ships.
- Glossary: `GLOSSARY.md` (Prompt Log, Personal API Key, Resource Type).
