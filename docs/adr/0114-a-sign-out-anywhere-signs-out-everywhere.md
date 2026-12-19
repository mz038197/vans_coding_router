# A sign-out anywhere signs out everywhere within 60 seconds

Status: proposed (VC-227, includes VC-203). Builds on ADR 0113. Replaces the "Logout" item of ADR 0108 ("Origin checks stay with each service"). Amends ADR 0109 (the Student Check and Teacher Classes also check the Router Sign-in) and ADR 0111 (Partner Services follow the two-hour limit). Amended by VC-325 (a sign-out no longer signs out of Google, and a website sign-out returns to the website) and by VC-279 (the Portal no longer has a list to revoke from, ADR 0111).

A teacher pressed 登出 on club-booking-board, then 登入 again, and the router at once offered 「以 Vans Tsai 繼續」. club-booking-board cleared only its own cookie. A sign-out on the router also left every website signed in: each kept its own teacher cookie for 12 hours. The router had no logout endpoint, and the Student Check and Teacher Classes did not look at any router sign-in. So the 60-second checks that club-booking-board, road-test, and vans_quizzes_system (its ADR 0018) already make kept saying yes after a sign-out.

## The rule

Every website sign-in hangs from one Router Sign-in. When the Router Sign-in ends, for any reason, every website that it signed in ends its own sign-in within 60 seconds. A website sign-out ends the Router Sign-in, so the rest follow.

## Decisions

- **`sid` in the ID token**: every ID token, the Student ID Token and the teacher ID token, carries `sid`, the id of the Router Sign-in that made it. A program that asks for `openid student key` also gets it and may ignore it.
- **The website keeps `sid`**: a Partner Service keeps `sid` in its own signed identity cookie, next to the user id.
- **The checks also check the Router Sign-in**: the Student Check and Teacher Classes take a required `sid`. The router refuses with the new cause `signed_out` when that Router Sign-in has ended, or when it belongs to another user. Otherwise it answers as before. One call per minute answers both questions, so no new endpoint is added.
- **Any end counts**: a sign-out, "not me" on the Authorization Page (ADR 0113), a sign-in as another user, a role change, a suspended user, and the two-hour limit all end the Router Sign-in. Partner Services do not tell them apart. A closed browser loses the cookie, but the router cannot see it, so the row stays until one of the ends above.
- **A refusal clears the website's cookie**: on any refusal that is not an outage, the Partner Service clears its sign-in cookie, as road-test already does for students. An outage keeps the cookie, as today. The 60-second cache of a passing answer stays, so 60 seconds is the longest delay.
- **Website cookies close with the browser**: a Partner Service sign-in cookie has no `Max-Age`. The Router Sign-in sets the real limit.
- **A logout endpoint on the router**: `GET /oauth/logout`, listed as `end_session_endpoint` in discovery. It takes `client_id` and `post_logout_redirect_uri` and needs no `id_token_hint`. It ends the Router Sign-in of that browser, deletes its cookie, and returns the browser to the website. It does not sign the browser out of Google (VC-325, ADR 0111).
- **Where the logout endpoint returns (VC-325)**: it goes to `post_logout_redirect_uri` only when that address is the home page of the website that `client_id` names. The client must be a Configured Client. The address must be exactly the origin of one of its registered `http` or `https` redirect URIs, plus `/`. So no new setting is necessary, and the endpoint is not an open redirect. In every other case (no parameters, an unknown client, a Registered Client, or another address), it goes to the Portal's signed-out screen at `/portal`. The router ends the Router Sign-in in every case.
- **The website's 登出 goes to the router**: a Partner Service clears its own cookie and then sends the browser to the router's logout endpoint with a 303.
- **Programs stay connected**: a sign-out ends only browser sign-ins. A Classroom API Key and its refresh token (ADR 0096) work until the sitting ends. Lobby participants never signed in, so they are not affected.
- **No confirmation page**: a link to the logout endpoint can sign a person out without asking. The harm is one more sign-in.

## Rollout

1. **The router** ships ADR 0113 and this ADR. ID tokens carry `sid`. For the switch only, the two checks still answer a request without `sid`, as before.
2. **Each Partner Service**, in its own PR, in any order:
   - **club-booking-board**: keep `sid`, send it to Teacher Classes, clear the cookie on a refusal, drop `Max-Age`, and send 登出 to the router.
   - **road-test**: the same for the teacher and the student cookies, with the Student Check for students.
   - **vans_quizzes_system**: keep `sid`, send it to Teacher Classes, drop `Max-Age`, and send 登出 to the router. It already asks Teacher Classes on each teacher request with a 60-second cache and clears the cookie on a refusal (its ADR 0018).
   A cookie from before the change has no `sid`. Each Partner Service treats it as signed out, so each person signs in once more.
3. **The router** makes `sid` required in its own PR, after all three Partner Services ship.

## Considered Options

- **Front-channel logout**: the router's sign-out page loads each website's logout address in a hidden frame. Rejected. It works only when the sign-out happens in the browser, so the two-hour limit and a revoke from another device never reach the websites. A tab closed at once can also miss the frames, and the router must change for each new website.
- **Back-channel logout**: the router posts a logout token to each website. Rejected. No Partner Service stores a session, so each one would need a new revocation store. The router would need to know which websites each person signed in to, and to retry a failed post.
- **Shorter website cookies only, with no `sid`**: rejected. The checks would still say yes after a sign-out, because they look at the user and not at the sign-in. A sign-out would take effect only when the short cookie ends.
- **A separate "Sign-in Check" endpoint**: rejected. It doubles the calls each minute, and a website could ask one check and forget the other.
- **Follow only a sign-out, not the two-hour limit**: rejected. A teacher who forgets to sign out on a shared computer would leave club-booking-board open for 12 hours.
- **A website sign-out that does not sign out of Google and returns to the website (chosen by VC-325)**: first rejected, because on a shared computer, signing in again is only one click on the teacher's Google account. VC-325 chose it: a sign-out must not end the person's Gmail and YouTube sign-in, and the owner accepts this risk (ADR 0111, "The risk that stays").
- **Every sign-out ends on the router's Sign-in Page (VC-325)**: rejected. A sign-in there returns to `/portal`, so a person who signed out of club-booking-board and signs in again lands on the Portal and not on club-booking-board.
- **Every sign-out ends on a new router page, 「已登出」 (VC-325)**: rejected. It can tell the person that the Google account stays signed in, but it adds one page and one click to each website sign-out.
- **A confirmation page on the router's logout endpoint**: rejected. It adds one click to each sign-out and protects only against a forced sign-out.
- **A sign-out also revokes the student's refresh tokens**: rejected. A student who signs out of a website on a shared computer would also cut off VS Code on the student's own computer.

## Consequences

- After a sign-out anywhere, every website ends its sign-in within 60 seconds, and the next sign-in on any website goes through Google or the Invite Code again. Google shows the list of accounts first, and an account that is still signed in to Google needs no password (VC-325). No website offers 「以 XXX 繼續」 from the old sign-in.
- A website sign-in lasts at most two hours and ends when the browser closes, for teachers and for students. A road-test student in a sitting longer than two hours signs in again.
- A website sign-out ends on the website's home page, and the Google accounts in the browser stay signed in (VC-325).
- The number of calls to the router does not change: club-booking-board, road-test, and vans_quizzes_system already ask once a minute for each signed-in person. Only the question gets `sid`.
- A forgotten sign-in on a shared computer still stays for up to two hours, and the Google sign-in stays after that (ADR 0111, "The risk that stays").
- Contracts change: `docs/contracts/id-token/`, `docs/contracts/student-check/`, and `docs/contracts/teacher-classes/` add `sid` and the `signed_out` cause.
- Glossary: `GLOSSARY.md` (Sign-out, Router Sign-in, Student ID Token, Student Check, Teacher Classes, Partner Service).
