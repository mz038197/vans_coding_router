# The model settings have one page for each feature

Status: accepted (VC-552). Supersedes ADR 0038. Amends ADR 0012, ADR 0037 and ADR 0111.

The six-step wizard (ADR 0038) gave chat three steps of its own and put all the other features on one. The owner found it hard to understand: each feature must have its own page with its own settings. The owner tried a prototype with three layouts and chose the one that shows only the chosen models.

## Decisions

- **A full page, not a dialog.** The left side lists ten features: 文字對話, 生圖, 嵌入, 文字轉語音, 語音轉文字, 即時字幕, 語音對話, 即時對話 Live, 決策 and 即時口譯. The right side shows the settings of one feature. Each feature shows its number of models, or 關 when it has none.
- **The list of a feature shows only the chosen models.** 加入模型 opens the list of models to add. The tab 誰來判斷 is different: it also shows the models to add, below the chosen ones. The teacher can change the order on every page.
- **The Classroom Model Choice is at the top**, because all the features share it. The Router Model Template uses the same page, and its choice is always 自動選.
- **The page of the Router Model Template has a yellow frame.** The two pages look the same, and a change to the template also changes the calls of the teacher's personal API Key. The frame, the line below the title and the line beside the note use `--brand-yellow`. This is an exception to the rule of the `design-system` skill that colour means status only. The page of a Class Session has no such frame.
- **文字對話 has two more tabs**: 難度 for the Auto Tiers, and 誰來判斷 for the selector shelf. They show only under Automatic Models, with one exception: a tab also shows when its data in the draft stops a save, so that the teacher can correct it. 決策 is only for the models that the programs of students call.
- **儲存 is always at the top right.** There is no review step. A feature with a problem has an orange dot. When the page finds a problem that stops the save, it lists the reasons, and each reason opens its place. When the server refuses the save, the page shows the reason of the server with no link.
- **The difficulty check follows the Classroom Model Choice.** The Portal and the server check the tiers and the selector shelf only under Automatic Models and for a Router Model Template. Under Picked Models, and with no choice stored, they check only the shape of these fields, and the settings stay. One check runs under every choice: a new Model ID on the selector shelf must be a decision model (ADR 0123). A change to Automatic Models always checks a document: the document of the request, or the stored document when the request has none.
- **A chosen model that does not work stays, with a mark**, until the teacher removes it. The marks are 廠商清單已經沒有 and 不能做 with the name of the feature. In 誰來判斷, the second mark is 不能判斷難度. The feature gets an orange dot, and the save is still possible. The exception is a new model in 誰來判斷 that is not a decision model: it stops the save. When the router could not read the list of a provider, its models get no mark.
- **The page says what `vcr-auto` really does**: it goes from top to bottom, or by difficulty when selection runs. It takes the next model only when the quota is used up, or when the router has no free place or no usable key for that provider. For 文字轉語音 and 語音轉文字, it also skips an OpenRouter model when the Audio Capability List says that the model cannot give the `response_format` of the call. For 語音轉文字, it also skips every OpenRouter model when the call asks for `stream`. For an OpenRouter model, the router removes `speed`, `instructions` or `keywords` when that list says that the model cannot use it. It also removes `languages` when the call has more than one language for 語音轉文字. It keeps the model. For 即時字幕, 語音對話 and 即時口譯, a quota refusal that comes when the router connects to OpenAI ends the call. For these three features, `vcr-auto` also skips a model that is not from OpenAI. The page does not say this. For 嵌入, it uses only the first model. For 即時對話 Live, the page also says that the first model is used, because the quota refusal of OpenAI ends that walk. It does not skip a model that its provider removed.
- **Unsaved changes stay on the page when the sign-in ends.** This is an exception to ADR 0111, which leaves the Portal at the first 401 and loses a draft:
  - With unsaved changes, the page stays and shows 登入已經過期, with a link that opens the Sign-in Page in a new tab. With no unsaved changes, the Portal leaves as ADR 0111 says.
  - The page says each end of the sign-in one time. A new 儲存, an upload or 下載範本 says it again when it sends a request to the server.
  - A message never takes the place of a question that is open. It shows after the teacher chooses 繼續編輯. 登入已經過期 shows only if the sign-in is still ended. After 放棄修改, it does not show.
  - The Portal deletes the API Key that the Probe tab keeps, and a personal API Key that it shows after a reset. The name, the menu and the draft stay on the screen.
  - Before each save, the page reads the account of the sign-in. When it is not the account that opened the page, the page stores nothing, keeps the changes, and tells the teacher to sign in with the first account.
  - A sign-out with unsaved changes first asks the teacher to give up the changes.
- **Filters and search** show only when the catalog has three or more models for a feature. The models that the teacher already chose count too, so the filters do not go away while the teacher adds models. The models that are 還沒分類 count too.

## Considered Options

- **All on one page, with the models to add below the chosen ones**: rejected by the owner. The page becomes long when a provider has many models.
- **Two columns, to add on the left and to order on the right**: rejected by the owner. The normal view then always shows models that the class does not use.
- **Keep a review step**: rejected. The orange dots and the list of reasons show the same problems at the place where the teacher works.
- **Check the difficulty under Picked Models too**: rejected. Selection does not run there, and the check stopped a save for a setting that has no effect.
- **Remove a model that the provider removed**: rejected. A list can be wrong for a short time, and the teacher would lose a choice (ADR 0012).
- **Leave the page when the sign-in ends, also with unsaved changes**: rejected. The teacher would lose the changes, and the warning 5 minutes before does not save them.
- **Let `vcr-auto` skip a model that its provider removed**: not in this ADR. It changes the calls of all features.
