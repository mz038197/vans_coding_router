# A browser sign-in gives only an identity; a program brings its key on each call

Status: accepted (VC-177). Amends ADR 0094 and ADR 0100 (`classroom` and `openid classroom` are gone), ADR 0106 (a Registered Client asks for `student key`) and ADR 0108 (every scope with `student` sets a Classroom Sign-in). Adds `POST /internal/student-check`. Amended by ADR 0113 (`student` sets a Router Sign-in, not a Classroom Sign-in) and ADR 0114 (the Student Check and Teacher Classes take `sid`). Amended by ADR 0128 (a submission program uses only an identity).

road-test kept each student's Classroom API Key in a cookie (road-test ADR 0003). A stolen cookie gave the thief that student on road-test and a key that calls models until the sitting ends. Every other website already kept only an identity. This ADR makes one rule for every website, so that a new one follows it. The old scope `classroom` meant two things at once, "take a student" and "hand out the key", so a website could not ask for the first without the second. Each scope token now means one thing.

## The rule

"Website" means a service that serves pages or an API: club-booking-board, road-test, vans_quizzes_system, vans-mcp-server, and the router. "Program" means the side that calls an API with a key: Agent Builder, VansPod, the Vans VS Code extension, and the MCP client in VS Code.

| Who calls | Entry | What it brings | What the website keeps |
|---|---|---|---|
| A person in a browser | Web sign-in | An ID token, once, at sign-in | Its own signed identity cookie. It asks the router with its Service Credential whether the identity still holds, and keeps the answer for 60 seconds. |
| A program | API | A Classroom API Key in `Authorization: Bearer` on every request | Nothing. It asks the Key Check each time and keeps the answer for 60 seconds. |

A website never stores a key, so a website never asks for `key`.

## Decisions

- **Four scope tokens, one meaning each**:
  - `openid`: hand back an ID token.
  - `student`: take the person as a student: an Invite Code, then Nickname Redeem or Google, or a Classroom Sign-in. The student takes a seat, and the router issues that student's Classroom API Key for the sitting, which stays in the router unless `key` asks for it.
  - `teacher`: take the person as a teacher: Google or a teacher's Portal Session, a teacher or an admin only.
  - `key`: hand back the student's Classroom API Key as the access token, with a refresh token that lasts the sitting (ADR 0096).
- **Four allowed requests**; every other set is `invalid_scope`:

  | Scope | Who asks | Answer |
  |---|---|---|
  | `openid student` | A website's student sign-in (road-test) | Student ID Token only |
  | `openid teacher` | A website's teacher sign-in (club-booking-board, road-test, vans_quizzes_system) | Teacher ID token only |
  | `student key` | Agent Builder, the MCP client in VS Code | Classroom API Key and refresh token |
  | `openid student key` | VansPod, the Vans VS Code extension | Classroom API Key, refresh token, and Student ID Token |

  `key` comes only with `student`. A teacher never gets a key here.
- **`openid student` answer**: shaped like `openid teacher`: `id_token`, `token_type`, `expires_in` up to the sitting's expiry, and `scope`, with no `access_token` and no `refresh_token`. The Student ID Token has the same claims as before. At the exchange the router checks the student's key by the Key Check rule and answers `invalid_grant` when it fails. The Authorization Page says 「{client}」要確認你是哪一位學生、在哪一堂課。 When the request has `key`, the page keeps saying that the client gets the student's Classroom API Key.
- **Registered Client**: it may ask only for `student key`, and a request with no scope gets `student key`.
- **Classroom Sign-in (ADR 0108)**: every request with `student` sets it, offers it, and confirms it as before. A teacher's Portal Session is never a student identity.
- **Student Check**: `POST /internal/student-check` with a Service Credential and `{"student_id", "class_session_id"}`. It applies the Key Check rule to that student's Classroom API Key for the sitting, the same check that the refresh token and the Classroom Sign-in already use. So a student gets one verdict on the router, Agent Builder, and every website. An accepted answer matches the Key Check answer for a Classroom API Key. A refusal has the same causes (`invalid`, `disabled`, `expired`, `not_started`) and the same notices. A student who never joined that sitting is refused as `invalid`. The contract is `docs/contracts/student-check/`.
- **Any Partner Service may ask about any student**, as with Teacher Classes. Service Credentials go only to our own services.
- **The Student Check counts toward the Key Check rate limit**: one shared per-minute limit for each Partner Service. Student ids are consecutive integers and the answer names the student, so it must not be free to walk.

## Considered Options

- **Keep `classroom` and `openid classroom`, add `openid student`**: rejected. `classroom` would still mean "a student" and "a key" at once, and each new combination would need one more name.
- **`openid classroom` for websites, and drop the key**: rejected. The website still receives the key and its refresh token, and one log line or bug would keep them.
- **A second rule for the Student Check ("in progress, not disabled, Class active")**: rejected. It could disagree with the Key Check, and a student would get two verdicts.
- **Answer only students who signed in through the asking service**: rejected. The router does not map OAuth Clients to Partner Services, and Teacher Classes has no such limit either.
- **Keep the key in the cookie (road-test ADR 0003)**: rejected. A stolen cookie must not give a key that calls models.

## Consequences

- A stolen road-test cookie impersonates the student on road-test only, until the sitting ends. It gives no key.
- A teacher who ends the sitting or disables the student still locks the student out of a website within one minute.
- A website cookie for a student lasts at most until the sitting's end as it was at sign-in. After the teacher extends the sitting, the student signs in again, and the Classroom Sign-in makes that one click.
- Every client that names `classroom` or `openid classroom` changes in VC-177: the router config, club-booking-board's Agent Builder settings, vans-mcp-server's resource metadata, VansPod, and the Vans VS Code extension.
- The Key Check answer keeps `"kind": "classroom"`. It names the kind of key, not a scope.
- Agent Builder takes the new scope as it is. The MiTAC Agent Builder manual (V9, page 51) says that the scopes field of an API Server with OAuth user authorization is always required and takes values separated by commas or spaces, so the field holds `student key`. The router does not fill in a scope for a request that names none from a Configured Client.
- There are three Agent Builder spaces: the test instance, 台南一中 inside the school network, and 台南一中 outside it. The router's owner changes each one by hand.
- A student who linked Agent Builder before the change does not authorize again during the switch, because the router reads that student's old `classroom` refresh token as `student key`. Only after the router removes the old names does a student who still holds an old token link again.
- Glossary: `GLOSSARY.md` (Authorization Page, Registered Client, Student Check, Student ID Token, Partner Service, Service Credential).

## Rollout

The old names stay only while clients switch, so that no client breaks during the change.

1. **The router** accepts the four new tokens and, for the switch only, the old names: `classroom` counts as `student key`, and `openid classroom` counts as `openid student key`. Discovery lists only the new tokens. Each request with an old name writes a WARNING log. A refresh token that names no scope, or names `openid classroom`, is read as the matching new request. The config gives road-test `[openid, student, teacher]`, agent-builder `[student, key]`, and vanspod and vans-classroom-extension `[openid, student, key]`. Old road-test still signs in through the old name.
2. **The clients**, each in its own PR and merged after the router: road-test (`openid student`), club-booking-board's Agent Builder settings (`student key`), vans-mcp-server's resource metadata (`["student", "key"]`), VansPod and the Vans VS Code extension (`openid student key`).
3. **Agent Builder**: the router's owner changes the scope of the API tool and the MCP Server in each of the three spaces to `student key` by hand.
4. **The router** removes the old names, the refresh-token mapping, and the WARNING log, in its own PR (VC-199). It also removes the old name `classroom` at registration: a registration request with `scope: classroom` gets `invalid_client_metadata`, and no WARNING log. It does this after three conditions hold: the new VansPod and extension are released, every Agent Builder space has the new scope, and one class week passes with no old-name request in the log. A student whose sitting is still open then authorizes again once. VC-177 closes after this step. The owner started VC-199 before the class week passed.

A Registered Client's signed `client_id` from before this ADR holds `classroom`. The router reads that value as `student key` permanently, because it is a signed value inside the `client_id`, not a scope name that a client sends. New registrations hold `student key`.
