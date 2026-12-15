# A Portal Session lasts two hours

Status: accepted (VC-204). Amends ADR 0108: the Portal Session that gives "以 王老師 繼續" on the Authorization Page now lasts two hours. Amended by ADR 0113 (the Portal Session becomes the Router Sign-in, with the same rule) and ADR 0114 (Partner Services end their sign-ins with it). Amended by VC-261 (after a 401, the Portal goes to the Sign-in Page at once).

A teacher often signs in on a shared computer in a classroom, such as the computer at the teacher's desk. Before this ADR, each Portal Session lasted 7 days, and it stopped after 12 hours with no activity. A teacher who did not sign out left the teacher's identity on that computer for the rest of the day. The next person could open `/portal` with the teacher's rights, or press "以 王老師 繼續" on the Authorization Page and give a Partner Service a teacher ID token. The 12-hour limit did not help: the Portal polls the router every 10 seconds while its Class tab is visible, so an open Portal tab kept the Portal Session alive.

A Classroom Sign-in has a smaller risk, because it lasts at most until the sitting ends. This ADR does not change it.

## Decisions

- **One kind of Portal Session, with no choice**: the person does not choose between "shared computer" and "my computer". The rule applies to every Portal Session: teacher, admin, and student.
- **Two hours from the sign-in**: a Portal Session stops 2 hours after the sign-in. Activity does not extend it.
- **No limit for activity**: the old 12-hour limit goes away. The two-hour limit always comes first, and polls made the activity limit useless.
- **It stops when the browser closes**: the cookie has no `max_age`. The two-hour limit in the database stays the main limit, because some browsers bring back such a cookie when they open again.
- **The Portal tells the person before the end**: 5 minutes before the Portal Session stops, the Portal shows 「登入將在 5 分鐘後過期」 with a button to sign in again. The Portal gets the end time from the router.
- **The Portal leaves at once after the end (VC-261)**: before VC-261, the Portal showed 「登入已過期」 above the page after a 401. The menu, the forms, and the name of the person stayed on the screen, and they could still be pressed. Now the Portal does not show the old page after the end:
  - **When it leaves**: a page that got `/auth/me` once leaves at the first 401 from a Portal API call. When the clock passes the end time, the Portal first asks `/auth/me`, and it leaves only at a 401. A 403 does not make it leave. A page that gets 401 when it opens shows the Portal's signed-out screen, as ADR 0113 says, and it does not leave.
  - **Where it goes**: the Portal hides the page and goes to `/signin?expired=1` in place of the current page. The Sign-in Page then shows 「登入已過期，請重新登入」. `expired=1` only turns on this fixed text. It does not change where the Sign-in Page returns. The router cannot tell an end from a sign-out in another tab or a revoke, so all three show the same text.
  - **The lobby host does the same**: it goes to `/signin?expired=1` too, and the person returns to `/portal`, not to the lobby host.
  - **Back to the same tab**: before it leaves, the Portal keeps the id of the current tab in `sessionStorage` of the browser tab. After the sign-in, the Sign-in Page returns to `/portal`, as ADR 0113 says. The Portal reads the id once, deletes it, and opens that tab only if the new Standing shows it. The address holds no return place, so this is not an open redirect. The Portal keeps no other state: an unsaved draft goes away, and the warning 5 minutes before is the protection.
  - **No key stays behind**: before it leaves, the Portal deletes the API Key that the Probe tab keeps in `sessionStorage`, because the next person may sign in in the same browser tab.
- **Each sign-out also signs out of Google**: after the router revokes the Portal Session, it always sends the browser to Google's sign-out (`https://accounts.google.com/Logout`). This signs out every Google account in that browser. There is no button and no choice.
- **An open lobby host view stays open**: a lobby host WebSocket that is already open stays open after its Portal Session stops. It only shows the room. Each host action is an HTTP request that needs a valid Portal Session, so it fails and the host signs in again. A new host WebSocket needs a valid Portal Session.
- **"以 王老師 繼續" does not change**: while a valid Portal Session of a teacher or an admin is in the browser, the Authorization Page offers it as ADR 0108 says. The Portal Session already opens `/portal` with the same rights, so one more check on the Authorization Page would add no protection.
- **Existing Portal Sessions follow the new rule at deployment**: the router applies the two-hour limit to the creation time of each existing Portal Session. A Portal Session older than two hours stops at once, and each of those persons signs in again one time. No data migration is necessary.

## The risk that stays

Google does not let the router require the password again. It supports only the `prompt` values `none`, `consent`, and `select_account`. It does not document `prompt=login` or `max_age`. After a Portal Session stops, the next person on that computer goes through Google. When the teacher is still signed in to Google there, that person selects the teacher's account and gets a new Portal Session.

The automatic Google sign-out closes this gap only when the teacher signs out of the router. It does not protect a teacher who forgets to sign out: that teacher's Portal Session stays for up to two hours, and the Google sign-in stays after that. The teacher can still revoke that Portal Session from another device, on the Portal's list of Portal Sessions.

## Considered Options

- **Two kinds of Portal Session, "shared computer" (one hour) and "my computer" (7 days), chosen before the Google login**: rejected. A teacher should not have to choose a mode at each sign-in.
- **A different absolute limit**:
  - **60 minutes**: rejected. A forgotten Portal Session reaches at most into the start of the next period, so the risk window is smaller. But every person signs in again each hour, and a teacher with two periods in a row signs in again in the middle of them.
  - **8 hours, or until the end of the day (for example 23:59 Taiwan time)**: rejected. A teacher signs in once a day. But a teacher who forgets to sign out in the first period leaves every later period of that day open. This is not much better than the old 12-hour limit.
  - **2 hours (chosen)**: a teacher with two periods in a row does not sign in again during them. A school period is 50 minutes, with 10 minutes between periods, so a forgotten Portal Session can stay for all of the next period.
- **Google sign-out at sign-out**:
  - **A button after sign-out, 「也登出 Google（共用電腦請按）」**: rejected. A teacher's own computer is not affected. But the teacher must decide at each sign-out, and a teacher who does not press it on a shared computer leaves the Google sign-in there.
  - **Never sign out of Google**: rejected. It is the simplest choice, but the Google sign-in stays on the shared computer, and that is the largest gap.
  - **Always send the browser to Google's sign-out (chosen)**: one sign-out ends both sign-ins on a shared computer, and no one decides anything. On a teacher's own computer, a Portal sign-out also signs out of Gmail and of every other Google account.
- **Keep a short activity limit that counts only actions of the person, not polls (for example 15 minutes)**: rejected. It needs changes to the Portal page and to the API, and a new poll in the future would break it without a warning.
- **Ask for a new Google login before "以 王老師 繼續"**: rejected as the main protection. On a shared computer where the teacher is still signed in to Google, the new login is one click on the teacher's account.
- **Let existing Portal Sessions stop under the old rules**: rejected. A Portal Session that a teacher left on a classroom computer would stay for up to 7 more days.
- **Close the open lobby host view when its Portal Session stops**: rejected. The projected view would stop during an activity, although the view cannot change anything.
- **A factor that the router owns, such as a teacher PIN or a passkey (WebAuthn)**: not now. It is the only option that does not depend on the Google sign-in state of the browser. It has a much larger scope. Open a new ticket if the risk that stays is not acceptable.

## Consequences

- On a shared computer, a forgotten Portal Session stays for at most two hours after the sign-in, or until the browser closes, unless the teacher is still signed in to Google there (see "The risk that stays").
- Every person who uses the Portal for more than two hours signs in again, also on the person's own computer.
- Every sign-out from the Portal also signs the browser out of all Google accounts, also on the person's own computer.
- A Google student gets the same two-hour Portal Session. The student's Classroom Sign-in keeps its own rules (ADR 0108).
- After an open lobby host view loses its Portal Session, it still shows the room, but the host signs in again before the next host action.
- `https://accounts.google.com/Logout` is not a documented Google API. If Google changes it, the router's sign-out still revokes the Portal Session, but the Google sign-out may stop.
- Partner Services are not in this ADR. club-booking-board, vans_quizzes_system, and road-test keep their own teacher cookie after they get a teacher ID token, with their own lifetime. A shorter Portal Session does not make those cookies shorter. Each of these services needs its own ticket to make its teacher cookie shorter.
- Glossary: `GLOSSARY.md` (Portal Session).
