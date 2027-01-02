# A submission to 凡思島 needs only the student's identity

Status: accepted (VC-882). This decision adds one exception to ADR 0109.

凡思島 needs to know which student submits the work and for which Class Session.
The program needs no access to models, so it must receive no Classroom API Key.

## One client for submissions

The program and the submission endpoint on 凡思島 will share one Configured Client.
Its `client_id` is for Island Submissions only.
The client may request only `openid student`. The router will refuse requests for `key`.
This decision adds no scope. The public client has no secret.
It will use S256 PKCE and a loopback redirect (ADR 0100).
Other clients and the rule for other API calls stay unchanged.

With a Router Sign-in and an eligible student Standing, select 「以 … 繼續」 once without another Invite Code.
「不是我」 ends that Router Sign-in and opens the Sign-in Page.
After a new sign-in, use the new student's identity.
The `openid student` response includes a Student ID Token and omits both the Classroom API Key and the refresh token.

## One check per submission

1. Have 凡思島 issue a fresh, single-use `nonce` for each submission.
2. Bind the `nonce` to the work for that submission.
3. Include that `nonce` in the authorization request.
4. Send the Student ID Token with the work to 凡思島.

On 凡思島, apply the token checks in ADR 0110 and `docs/contracts/id-token/README.md`.

1. Verify the router's signature.
2. Require `iss` to match the configured router URL.
3. Require `aud` to equal the submission client's `client_id`.
4. Reject the proof at `exp` or two minutes after `iat`, whichever comes first.
5. Match the signed `nonce` to the one for this submission.
6. Verify that the work matches the content bound to the `nonce`.
7. Consume the `nonce` only once.
8. Call Student Check for every submission with the Service Credential of 凡思島.
9. Send `sub` as the integer `student_id`, along with `class_session_id` and `sid` from the verified token (ADR 0114).
10. Accept the work only if Student Check confirms the student, the Class Session and the Router Sign-in.
11. If the router cannot answer, ask the student to try again later.

The two-minute limit applies only to submissions. It does not change the Student ID Token's expiry.
Student Check refuses a student after the teacher ends the sitting or disables the student.

## Known limits

The proof cannot establish whether the official `submit.py` ran.
It cannot establish who selected 「以 … 繼續」 in a browser that already had a Router Sign-in.
