# The avatar menu shows the Google photo

Status: proposed (VC-279). Builds on ADR 0113 (the Router Sign-in). The same ticket removes the Portal's list of Router Sign-ins; ADR 0111 records that decision.

The top bar of the Portal showed the name, the email, the role tags, the Theme toggle, and two buttons. It took much space, and on a phone it took two rows. Now the right side of the bar holds only a round avatar. The avatar opens a small menu with the name, the email, every role tag, the Theme choice, and 登出. The owner wants the person's Google photo in the avatar. The router did not keep a photo before this ADR.

## Decisions

- **The address, not the picture**: `users` gets one new column, `picture_url` (`TEXT`, may be `NULL`). It holds the `picture` claim of the Google ID token. The router never downloads the photo.
- **No new Google permission**: the Google login already asks for `openid email profile`, and `profile` covers the photo. No person sees a new consent screen.
- **Each Google login updates it**: the router writes the address together with the name. Google does not promise the claim, so a login without it keeps the saved address. The router keeps only an `https` address. No job refreshes it between logins: a Router Sign-in lasts two hours, so the address is seldom older than that when the person sees it.
- **The first letter is the fallback**: the avatar draws the first character of the name first, and the photo covers it when it loads. A person without an address, or with a photo that does not load, sees the letter and no broken image. A nickname student always sees the letter.
- **Only the person gets the address**: the router sends it only in the person's own `/auth/me`. It is not in the admin's user list or in the answer to an admin's change of a user. It is not in an ID token, the Key Check, the Student Check, or Teacher Classes.
- **The browser gets the photo from Google**: Google then sees the IP address and the browser of the person. The page sends no `Referer` with this request. The Portal and the lobby host already load a font from Google, so Google can already see these two facts. The new part is that the address belongs to one Google account.
- **The lobby host has the same avatar and menu**: 「回 Portal」 stays in its bar.

## Considered Options

- **Only the first letter**: no database change, and no request to Google for a photo. Rejected by the owner, who wants the photo.
- **The router downloads the photo and serves it**: Google would not see the person's browser. Rejected. The router would keep copies of photos of students, and it would need rules to refresh and delete them.
- **The router passes the photo through on each request**: rejected. It adds load and a server-side request to a stored address, for a small privacy gain on a page that already loads a Google font.
- **The address on the Router Sign-in row (`portal_sessions`)**: it would go away with the row after 30 days. Rejected. The name, which comes from the same login, is on `users`, and one person would have several copies.
- **Clear the address when the claim is missing**: rejected. Google says that the claim is never guaranteed, so a missing claim does not mean that the person removed the photo.

## Consequences

- The router adds the column by itself at the next start, on Postgres and on SQLite. Existing rows get `NULL`.
- A person who is signed in during the deployment sees the letter until the next Google login, which is at most two hours later.
- An older version of the router works with the new column: it names its columns when it writes to `users`. But it reads every column, so its answer to an admin's change of a user also holds the address. A rollback leaves the column in place.
- A person who changes the Google photo can see the old one, or the letter, until the next Google login.
- The address of a person who never signs in again stays in `users`, next to the name and the email.
- Glossary: no new term. `GLOSSARY.md` (Router Sign-in) changes because of ADR 0111.
