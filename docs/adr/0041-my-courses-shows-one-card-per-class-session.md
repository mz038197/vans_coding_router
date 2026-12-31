# 我的課程 shows one card per Class Session

Status: amended by ADR 0043 (upstream status moves to a sticky left rail; the 收合成一行 toggle is gone). Amended 2026-11-10: the card header also acts on the sitting, as described under Header actions. Amended by ADR 0125: the admin 課堂 list goes away, and an admin opens the Classes of every teacher in 我的課程, after the choice of the teacher.

我的課程 is laid out as prototype variant F (課堂卡・卡內左右). The course column starts with a sticky toolbar. The totals precede the Class Session cards. An active Class also has the new Class Session form there. A card's header shows the sitting's name, status (未開始 / 進行中 / 已結束), time, seats and Token Usage. An open card holds the full session settings on its left half, rendered by the same code as before. Its right half lists each student's Token Usage for that sitting and its latest Prompt Logs in compact form. Clicking a student filters that card's logs, using the existing prompt-logs query with the sitting plus keyword = the student's Gmail. A log whose prompt mentions that Gmail can also match, and we accept that. When the sitting's prompt logging is off, the card still shows usage and says 「此課堂未記錄 Prompt 內容」 where the logs would be. On a narrow card the two halves stack.

The toolbar has the admin's teacher list, the Class list, 結束課程 and ＋ 課程 in that order, subject to permissions. On an ended Class, only an admin sees 重新開啟 in place of 結束課程. The Class list shows the name and member count. It opens with active Classes and a count of ended Classes. Expand 已結束的課程 to see ended Classes, the most recently ended first. Long lists scroll inside the menu.

Several cards may be open at once. By default the in-progress sittings are open. When none is in progress, the most recent sitting that has already started opens (latest `session_at`, or created time when unscheduled, at or before now), not an upcoming one; when none has started yet, the top card opens. The set saved in localStorage is merged in, and a newly created sitting opens. Open, in-progress cards refresh every 10 seconds, and pause while an input, select or textarea has focus. Other cards load once when opened. One usage fetch per course feeds every card and the totals row.

## Header actions

The card header is a row, not one toggle button. Next to the name is a pencil that renames the sitting in place, whether the card is open or collapsed. The status tag is also the end / reopen control: 未開始 and 進行中 end the sitting after a confirm, 已結束 opens the time-window editor, and once the course has ended the tag is plain text. The rest of the row (time, seats, Token Usage, chevron) is the toggle button, and a click on empty row space toggles too, except while a rename is open. Because the header already shows the name and status, an open card's settings leave them out. While 我的課程 is visible, the 10-second timer also updates each header's status tag when a sitting starts or ends on its own.

The prototype and its variants A to E are kept on the `prototype/usage-view` branch, page `/portal/prototype/usage-view?variant=F`.

## Considered Options

- **Keep the list + inspector and add usage to the inspector.** Rejected. Only one sitting is visible at a time, so a teacher cannot compare sittings. The inspector already holds a long column of settings, and usage and logs would push them off screen or need another tab inside the inspector.
- **A separate monitor page, as Prompt 監控 is today.** Rejected. A teacher in class switches between two pages: one to change a setting, the other to see whether students are using the router. That switch is the problem this change fixes.
- **Variants A to E** (inspector tabs, a course heat map with a drawer, a right-hand rail, two full-height columns, session tabs with a settings drawer). Rejected. Each either hides settings behind a tab or drawer, or splits a sitting's settings and usage into different parts of the page. F keeps both for one sitting inside one card.

## Consequences

The Prompt 監控 page is unchanged and remains the place for full log search, the prompt detail view and the course-wide student table. A card shows no prompt detail and no link out to Prompt 監控.

An open card fetches its own latest logs. A course with many open, in-progress sittings sends one usage request plus one prompt-logs request per such card every 10 seconds while 我的課程 is visible.
