# An admin works in every Class as its owner does

Status: proposed (VC-702). Amends ADR 0041.

Other teachers now use this router (VC-702). An admin can already read and change the Class Sessions of any Class, but 我的課程 lists only the admin's own Classes. The admin list in 系統管理 shows a reduced view, and only the owner can add a Class Session, read the Classroom Prompt Logs, or read the Token Usage. The owner of the router wants an admin to see the Classes of other teachers and to change them as if they were the admin's own.

## Decisions

- **The admin Standing gives the rights of the owner in every Class.** An admin can add a Class Session, read the Classroom Prompt Logs, and read the Token Usage of any Class. The server makes this decision. A teacher who is not an admin still gets only their own Classes.
- **The admin first chooses a teacher.** A teacher list is at the top of 我的課程 and of Prompt 監控. Only an admin sees it, and the two pages share its value. Each time the Portal opens, the admin is chosen (`我自己` in the list), unless the address opens a Class Session of another teacher. The two pages then show only the Classes and Class Sessions of the chosen teacher.
- **The teacher list holds every teacher, also one with no Class yet.** Without that, an admin could not create the first Class of a new teacher. A user who owns a Class but has no teacher or admin Standing now is also in the list, so that every Class can be opened. An admin cannot create a new Class for that user.
- **The page shows whose Classes these are.** On both pages, the teacher list stays visible as the admin scrolls. Its border turns yellow for another teacher. The list keeps its size. It shows 我自己 for the admin. When the teacher list is loaded, it shows the name of another teacher, or the Email if there is no name. If more than one person in the list has that name, it shows the name and the Email. While the name is not loaded, the page shows `這位老師`. This prevents a change to the Class of the wrong teacher.
- **A new Class belongs to the chosen teacher.** ＋ 課程 creates the Class for the teacher in the list. The server refuses a Class for another teacher when the user is not an admin.
- **The Class stays with its teacher.** A Class Session that an admin adds belongs to that Class and copies the Router Model Template of the Class owner. The router stores the admin as the user who created the Class Session.
- **One place to edit a Class Session.** The course table in 系統管理 stays and lists every Class. Its 課堂 button opens 我的課程 with the teacher and the Class chosen. The reduced view there goes away.
- **An admin does not see or change the Router Model Template of another teacher.** The template is also the model list of that teacher's Personal API Key, so a change would reach the teacher's own programs. The admin opens their own template from 個人 API Key.
- **An admin can reopen an ended Class in the Portal.** The server already allowed it, but the Portal had no button for it. The 重新開啟 button shows for an admin on every ended Class, also on the admin's own. It does not change the end date of the Class.
- **A Personal Prompt Log stays with its holder.** ADR 0107 does not change.

## Considered Options

- **A switch between 我的課程 and 所有老師, with every Class in one list**: rejected by the owner of the router. To choose the teacher first is clearer, and ＋ 課程 then has one meaning.
- **A field for the owner in the ＋ 課程 form**: rejected by the owner of the router, for the same reason.
- **Complete the reduced view in 系統管理**: rejected. The Portal would keep two places to edit the same Class Session.
- **Let an admin change the settings but not read the Classroom Prompt Logs**: rejected by the owner of the router.

## Consequences

- An admin can read the Classroom Prompt Logs of every teacher's students, until they are archived or deleted. The Portal does not tell the teacher or the students about it.
- The router does not record who changed a Class Session on the pages of the Portal. It records the user only for a change through WebMCP (ADR 0007). The Portal does not tell the teacher about a change by an admin.
- WebMCP uses the same authorization (ADR 0006). For an admin, a tool can also add a Class Session to the Class of another teacher and read its usage. When the tool names no Class, it uses the Class that is chosen on the page, also when that Class belongs to another teacher. For an admin, on the model settings page of a Class Session, it uses the Class of that page. The list of Classes that WebMCP gives stays the admin's own.
