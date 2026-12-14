# ID tokens (ADR 0109, ADR 0110)

The router signs two kinds of ID token. Each example file shows the claims after the signature is
verified. The router puts `nonce` in an ID token only when the authorization request sent one. A
refresh gives a new token without it.

## Student ID Token

The `id_token` of an `openid student` or `openid student key` answer. See `student-claims.json`.

- `iss`: the router's public URL. `aud`: the `client_id` of the client.
- `sub`: the student id, as a string. A Partner Service sends it as the integer `student_id` of the
  Student Check.
- `iat`: when the token was made. `exp`: the end of the Class Session at sign-in.
- `name`: the Display Name at sign-in, for display only.
- `class_id`, `class_name`, `class_session_id`, `session_name`: the Class and the Class Session.
- `login_method`: `nickname` or `google`, the way the student joined the Class Session.
- `sid`: the id of the Router Sign-in that made the token, as an integer (ADR 0114). Keep it in the
  website's signed cookie and send it with the Student Check. A refreshed token of `openid student
  key` keeps the same `sid`. A program may ignore it.
- `nonce`: the `nonce` of the authorization request.

The token has no email, no Google subject, no Invite Code and no key.

## Teacher ID token

The `id_token` of an `openid teacher` answer. See `teacher-claims.json`.

- `iss`, `aud`, `iat` and `nonce`: as in the Student ID Token.
- `sub`: the user id of the teacher or the admin, as a string. A Partner Service sends it as the
  integer `user_id` of Teacher Classes.
- `name`: the Display Name at sign-in, for display only.
- `exp`: 5 minutes after `iat`. A Partner Service reads the token once, at sign-in.
- `sid`: the id of the Router Sign-in that made the token, as an integer (ADR 0114). Keep it in the
  website's signed cookie and send it with Teacher Classes.

The token has no email, no Google subject, no role and no key.

## How a Partner Service checks an ID token

These rules apply to a Partner Service that signs a person in, in a browser, with `openid student`
or `openid teacher`. Today these are club-booking-board, road-test and vans_quizzes_system. They do
not apply to a program, such as VansPod or the Vans VS Code extension. ADR 0110 gives the reasons for
the `nonce` rule.

### Sign-in

1. Make a new `state`, a new PKCE `code_verifier` and a new `nonce` for each sign-in.
2. Make `state` and `nonce` from at least 128 random bits each.
3. Keep `state`, `code_verifier` and `nonce` together in one pending sign-in record.
4. Send `state`, `code_challenge`, `code_challenge_method=S256` and `nonce` in the authorization
   request.
5. At the callback, use the pending sign-in record once, then delete it.
6. Refuse the sign-in when the callback `state` is not equal to the recorded `state`.
7. Exchange the code at the token endpoint with the recorded `code_verifier`.

### The ID token

Refuse the sign-in when one of these checks fails:

- **Algorithm**: the header `alg` is `RS256` or `ES256`. All other values are refused, `none` and
  `HS256` included.
- **Key**: the header has a `kid`. The key is the router JWKS key with the same `kid`, and that key's
  `alg` is equal to the header `alg`. For an unknown `kid`, get the JWKS again, but not more than one
  time each minute for the same `kid`.
- **Signature**: the signature is valid for that key.
- **Issuer**: `iss` is equal to the router URL in the Partner Service configuration, without a
  trailing `/`. The configuration gives the expected issuer, not discovery. When the Partner Service
  reads discovery, the discovery `issuer` must also be equal to that URL.
- **Audience**: `aud` is equal to the Partner Service's own `client_id`.
- **Claims**: `iss`, `aud`, `sub`, `iat`, `exp` and `nonce` are all present.
- **Time**: `exp` is in the future and `iat` is not in the future. The clock skew allowance is a
  maximum of 60 seconds.
- **Nonce**: `nonce` is equal to the recorded `nonce`.
- **Subject**: `sub` is a string of decimal digits.
- **Student**: in a Student ID Token, `class_id` and `class_session_id` are integers.

### A failure

- When a check fails, refuse the sign-in and show a general failure notice.
- Log the cause. Do not log the token, the code, the `code_verifier` or the `nonce`.
- When the router or its JWKS does not answer, show that sign-in is unavailable. Do not show a
  refusal.

### After the sign-in

Do not keep the ID token. Keep only the identity and `sid` in the Partner Service's own signed
cookie, and ask the Student Check or Teacher Classes, with `sid`, whether the identity still holds
(ADR 0109, ADR 0114). On the refusal `signed_out`, clear the cookie. A cookie with no `sid` counts as
signed out.
