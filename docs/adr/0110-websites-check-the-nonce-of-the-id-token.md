# A Partner Service that signs a person in checks the nonce of the ID token

Status: accepted (VC-206). Adds to ADR 0094 and ADR 0109. The full check is in
`docs/contracts/id-token/README.md`.

Three Partner Services sign a person in with `openid student` or `openid teacher`: club-booking-board,
road-test and vans_quizzes_system. Each one checked the ID token in a different way. Only
vans_quizzes_system sent and checked a `nonce`. club-booking-board took the expected issuer from
discovery and did not compare it with its configuration. One rule now applies to all of them, so that
a new Partner Service follows the same rule.

## Decisions

- **The nonce is necessary.** For each sign-in, the Partner Service sends a new random `nonce` and
  refuses an ID token whose `nonce` is missing or different. The router does enforce PKCE S256, but
  a Partner Service cannot see that from its side. The Partner Service checks the `nonce` itself, so
  the token is bound to its own sign-in even if the router changes.
- **The router does not enforce the nonce.** It still accepts a request without `nonce`. `student key`
  gives no ID token, and VansPod and the Vans VS Code extension are programs, not Partner Services.
  The router code does not change.
- **The configuration gives the expected issuer.** Discovery does not. When a Partner Service reads
  discovery, the discovery `issuer` must be equal to the configured router URL.
- **The other checks are also the same for each Partner Service**: RS256 or ES256 only, a `kid` that
  is in the router JWKS with the same `alg`, the necessary claims, and a clock skew allowance of a
  maximum of 60 seconds.

## Considered Options

- **PKCE only, no nonce**: rejected. RFC 9700 accepts PKCE alone against code injection. But the
  Partner Service then trusts the router to enforce PKCE, and it cannot check that.
- **Check the nonce only when the Partner Service sent one**: rejected. The three Partner Services
  would stay different, and a new one would not know which to copy.
- **The router refuses an `openid` request without a nonce**: rejected. That protects only a Partner
  Service that already sends a nonce, and it would break programs that ask for `openid student key`
  without one.

## Consequences

- club-booking-board compares the issuer with `ROUTER_URL`, sends and checks a `nonce`, and makes
  `iat`, `kid` and the JWKS `alg` necessary.
- road-test sends and checks a `nonce`, and makes `iat` necessary.
- vans_quizzes_system makes `kid` and `iat` necessary.
- One spec holds the three changes, each one in its own repository. They can merge in any order,
  because the router does not change.
