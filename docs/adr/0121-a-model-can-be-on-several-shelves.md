# A model can be on several shelves, and each shelf keeps its own order

Status: accepted (VC-552). Amends ADR 0022, ADR 0023, ADR 0025, ADR 0027, ADR 0029, ADR 0030, ADR 0035, ADR 0037, ADR 0115, ADR 0118 and ADR 0119.

A Model ID belonged to one shelf at most (ADR 0025). `openai@gpt-transcribe` can give both 語音轉文字 and 即時字幕, but a teacher had to choose one. The document also had one order for all its models, so a model could not be first for one feature and last for another one. The owner wants a page for each feature, with its own models and its own order.

## Decisions

- **A Model ID can be on more than one shelf.** Each shelf has its own order. A model that leaves one shelf stays on the others.
- **No other shelf can refuse a call.** Only the shelf of the call counts, and the Classroom Model Choice still applies (ADR 0029). Under Picked Models, a chat call accepts each model of the text shelf, and the student chat list names each one, also when it is on another shelf.
- **Captions**: with `intent=transcription`, the router refuses a named model of the realtime shelf with a reason of its own (ADR 0119). It does so only when that model is not on the realtime-transcription shelf.
- **The document gets the field `shelves`**, beside `autoTiers` and `selectorShelf`:

  ```json
  "shelves": {
    "textShelf": ["ollama_cloud@kimi-k3:cloud"],
    "speechTranscriptionShelf": ["openai@gpt-transcribe"],
    "realtimeTranscriptionShelf": ["openai@gpt-live-transcribe", "openai@gpt-transcribe"]
  }
  ```

  - `models` has one entry for each Model ID, with its name, its token limits and its Auto Tier.
  - When a document has `shelves`, only `shelves` decides the shelves and their order. When the router reads a document, it ignores an id in `shelves` that has no entry in `models`. It refuses a save with such an id.
  - When a document has no `shelves`, the shelf flags of each model decide, in document order. A model with no flag is on the text shelf. This is the rule from before this ADR.
  - `shelves` is a router-only field. The new version puts it in no list for students or for VS Code.
- **There is no change of stored data.** The router reads both forms. A Class Session or a Router Model Template gets the new form when a teacher saves it on the new page. An old page and a change with `model_allowlist` keep the old form. A new Class Session copies the form of the template.
- **A save also writes the old flags**, for an old version of the router that runs during a deploy or after a rollback:
  - A model of the text shelf gets no flag. The old version then uses it for chat only.
  - A model that is not on the text shelf gets the flag of each of its shelves.
  - A model that is on no shelf is removed from `models`, because the old version would use it for chat.
  - The entries in `models` have the order of the text shelf first, and then the order of the other shelves.
- **A change with `model_allowlist`** removes a model only from the text shelf. The model stays on its other shelves.
- **An old page cannot remove the new fields.** A save with no `shelves` is refused when the stored document has them. The reason asks the teacher to load the page again.
- **`vcr-auto` for Embeddings uses only the first model of the shelf.** It does not try the next one. Vectors of different models cannot be compared, so a change of model gives wrong search results with no error.
- **An upload keeps the features apart**:
  - A settings file has `shelves`, a shelf flag or `selectorShelf`. It replaces the shelves, the tiers and the selector shelf of the draft. A download and then an upload gives the same settings under the same Classroom Model Choice, with these exceptions. Under Automatic Models, an empty list of Auto Tiers becomes the default tiers, as it does when the page opens. Under Automatic Models, the router refuses a file with tiers that a save refuses. A model loses an Auto Tier that is not in the list or that has no name. Under every choice, the router refuses a file in which the tiers or the selector shelf have a wrong shape.
  - Any other file has only chat models. It replaces only the text shelf. Its tiers follow ADR 0037.
  - The check of the tiers in a file follows the Classroom Model Choice, as a save does (ADR 0122).
  - The teacher must still press 儲存.
- **The start step of ADR 0119**, which moves `openai@gpt-live-transcribe`, does not change a document that has `shelves`.

## Considered Options

- **Change all the stored documents at the start**: rejected. An old version that runs at the same time would read a form that it does not know, and a rollback would need a second change.
- **Only allow more than one flag on a model**: rejected. Flags cannot say that a model is on the text shelf and on another shelf, and they give no order for each shelf.
- **One entry in `models` for each shelf**: rejected. The name and the token limits of one model could then differ, and the old version removes the second entry when it saves.
- **Keep the refusal of a chat call that names a Decision Model**: rejected. The teacher put that model on the text shelf too.
- **Let an upload change only the text shelf in all cases**: rejected. A downloaded file then loses the other features.

## Consequences

- During a deploy, the old version can read a document that the new version saved. It then sees a model of the text shelf only for chat. The other features of that model stop on the old version until the deploy ends.
- During a deploy or after a rollback, the old version leaves `shelves` in the chat list of Picked Models and in the template list of the Portal. It holds only Model IDs.
- The old version can also save such a document when no model has more than one flag. A save of the whole document removes `shelves`, and the flags decide again. A model of the text shelf then loses its other shelves, and the teacher must add them again.
- The old version has one order for all shelves. The order of a model that is on two shelves can thus be different there, and `vcr-auto` can start with a different model.
- The old version refuses `intent=transcription` for a named model that is on the realtime shelf and also on the realtime-transcription shelf.
- A change with `model_allowlist` on the old version keeps `shelves`, but it deletes the entry of a model that it removes. The model then leaves all its shelves.
- The old version refuses to save a document in which a model has more than one flag. The teacher must remove that model, which takes it off all its shelves, and can then add it to one shelf.
- The old version also refuses to save a document with a vcr-auto Selector and a chat model with no tier. ADR 0122 permits that document under Picked Models and with no choice stored.
