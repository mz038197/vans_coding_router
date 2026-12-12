# Student ID Token claims (ADR 0109)

The `id_token` of an `openid student` or `openid student key` answer is the Student ID Token.
`student-claims.json` shows its claims after the signature is verified.

- `iss`: the router's public URL. `aud`: the `client_id` of the client.
- `sub`: the student id, as a string. A Partner Service sends it as the integer `student_id` of the
  Student Check.
- `iat`: when the token was made. `exp`: the end of the Class Session at sign-in.
- `name`: the Display Name at sign-in, for display only.
- `class_id`, `class_name`, `class_session_id`, `session_name`: the Class and the Class Session.
- `login_method`: `nickname` or `google`, the way the student joined the Class Session.
- `nonce`: only when the authorization request sent one. A refresh gives a new token without it.

The token has no email, no Google subject, no Invite Code and no key.
