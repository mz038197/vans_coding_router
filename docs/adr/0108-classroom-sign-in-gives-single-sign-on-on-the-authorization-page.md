# Classroom Sign-in gives single sign-on on the Authorization Page

Status: accepted (VC-112). Amends ADR 0094: the Authorization Page no longer always asks for an Invite Code or sends the person to Google. Amended by ADR 0109 (every scope with `student` sets a Classroom Sign-in) and by ADR 0111 (a Portal Session lasts two hours). Partly superseded by ADR 0113 (the Classroom Sign-in and the Portal Session become one Router Sign-in) and ADR 0114 (the "Logout" item: a sign-out anywhere signs out everywhere).

A student who joined a sitting through one OAuth Client typed the Invite Code and the nickname again in the next one, because the router forgot the student after each redeem. A teacher went through Google again for each Partner Service, although the router already held that teacher's Portal Session. The router now remembers both, and only on its own host, so each service still learns who the person is only through the Authorization Page.

## Decisions

- **Classroom Sign-in**: after a `classroom` or `openid classroom` redeem succeeds on the Authorization Page, by Nickname Redeem or by Google, the router sets a Classroom Sign-in in that browser. It names the student and the Class Session by integer id and the join method (`nickname` or `google`). It never carries a key, an email, or an Invite Code. A Portal web redeem does not set one.
- **A signed cookie, not a stored row**: the cookie is host-only on the router (`__Host-` prefix), HttpOnly and SameSite=Lax. Nothing is stored, as with the refresh token of ADR 0096. Each time it is used, the router checks it with the Key Check rules: the sitting is in progress, the student is not disabled, the Class is active, and that student's key for the sitting still works. When a check fails, the router does not offer it and deletes it. The only exception is `not_started`: after a teacher moves the start later (ADR 0091), the router does not offer it but keeps it, so the student continues without the Invite Code once the new start comes. The browser expiry is the sitting's end when the cookie is written, and the router writes it again at each use, so an extended sitting takes effect at the next use.
- **Scope is one sitting**: a Classroom Sign-in is good only for its own Class Session. An Invite Code for another sitting takes the normal path. A browser can hold more than one.
- **Confirm before continuing**: when the browser holds a valid Classroom Sign-in, the Authorization Page shows one button for each, such as "以 小明 繼續（302 班・第 3 堂）", names the OAuth Client that asks, and offers "不是我／用邀請碼加入其他課堂". That choice removes every Classroom Sign-in from the browser and shows the Invite Code form. It is the router's "forget me". Portal logout also removes them.
- **A Registered Client always confirms**: whatever the shared-computer choice becomes, a Registered Client never gets a key without the confirmation page, and the page labels its self-given name as unverified.
- **Teachers use the Portal Session**: for `openid teacher`, a valid Portal Session of a teacher or an admin in that browser takes the place of a new Google login. The confirmation follows the same rule as for students. For a `classroom` request, a teacher's Portal Session is never offered as a student identity. A teacher who wants to join as a student types the Invite Code.
- **Both join methods work the same**: a Google student gets a Classroom Sign-in too, even though the Google login also set a Portal Session. The Portal Session keeps its own rules.

## Origin checks stay with each service

Single sign-on decides who the person is. An Origin check decides which page sent a write. Once one identity opens every service, a compromised subdomain can do more, so every Origin check stays:

1. **Partner Service write APIs**: club-booking-board (`requireSameOrigin`, VC-75), vans_quizzes_system (`origin_is_own`), and the router Portal (`_enforce_portal_origin`) keep accepting only their own origin. road-test has no Origin check today; VC-170 adds one.
2. **Callback**: the Authorization Page already returns to a web client with a GET redirect carrying `code`. The router never posts a form to a client, so no callback has to allow the router's origin.
3. **Logout**: this change adds only the router's "forget me". It does not sign the person out of each Partner Service; each one keeps its own cookie until it expires. A single logout across services would need redirects or server-to-server calls, never a router page writing to another origin, and it is left to a later ticket.
4. **Writes between services**: no Partner Service page writes to another service's API today. When one must, that service replaces its single allowed origin with a list of trusted origins (for example `ALLOWED_ORIGINS`), never with a wildcard.

## Considered Options

- **No confirmation, continue at once; the cookie ends when the browser closes**: rejected. It saves one click, but a school computer can change hands during a sitting, and the next student on it would continue as the previous one. The confirmation page costs one click and also gives "not me" a place.
- **Remember only Google students**: rejected for now. Nickname Redeem is the default way to join, so most students would get nothing.
- **A cookie on `.vanscoding.com` that every service reads**: rejected. The identity, and anything put next to it, would reach every subdomain, and each service would need its own way to check it instead of the Authorization Page.
- **Use the Portal Session as the student's identity**: rejected. A nickname student has no Portal Session, and a teacher's Portal Session would then pass as a student.
- **A Classroom Sign-in stored in the database**: rejected. Every check it needs already runs against the key, so a stored row would add a revocation list that nothing uses.
- **Give the student Agent the same identity**: out of scope. Agent Builder already gets a per-student key through the Authorization Page (ADR 0094, ADR 0096), so it gets the same Classroom Sign-in. A shared Agent identity belongs to VC-140.

## Consequences

- Single sign-on helps only the clients that send students to the Authorization Page in the same browser: road-test, VansPod, Agent Builder, and VS Code. club-booking-board and vans_quizzes_system have no student sign-in, so they gain nothing until they adopt one.
- On a shared computer, the confirmation page is the only thing that stops the next student from continuing as the previous one.
- Glossary: `GLOSSARY.md` (Classroom Sign-in, Authorization Page).
