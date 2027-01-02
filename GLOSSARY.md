# Vans Coding Router

OpenAI-compatible cloud provider router for Vans Coding classes. Students call the router with a classroom API key; the router forwards to teacher-configured upstream providers.

## Language

**Model ID**:
A request identity of the form `provider@upstream_model` (for example `ollama_cloud@kimi-k3:cloud`). The router uses the provider segment for routing and forwards the upstream segment to that provider.
_Avoid_: Bare model name, display name

**vcr-auto**:
The request Model ID `vcr-auto` on a Classroom API Key or a Personal API Key. It stands for the ordered Model IDs on that call's shelf — text for chat and Responses, otherwise the decision, image, embeddings, speech, speech-transcription, realtime-transcription, realtime-translation, live, or realtime shelf — tried from the top. For Embeddings, only the first Model ID is tried. For the other calls, except Live, the next Model ID is tried when Key Failover on the current one still ends in Extra Usage Exhaustion or Credit Exhaustion, when that provider's key pool has no free concurrency slot, or when that pool has no selectable key. On Live, the refusal of OpenAI for a used-up quota ends the walk. On Realtime Transcription, a Realtime Translation and a Voice Conversation, the walk ends when a key pool slot is taken, so a later refusal of OpenAI ends the call. On Speech and File Transcription, a Model ID that cannot give the result format that the request names is left out of the walk. On File Transcription, so is a Model ID that cannot give the streamed output that the request asks for. For Realtime Transcription, for a Realtime Translation and for a Voice Conversation, so is a Model ID that is not one of OpenAI. When no Model ID is left, the call is refused. On `/v1/realtime`, only the address decides what a call asks for, with `vcr-auto` and with a named Model ID. With `intent=transcription` it asks for Realtime Transcription, which uses the realtime-transcription shelf. Without it, the call asks for a Voice Conversation, which uses the realtime shelf. When that shelf is empty, the call is refused. A tuning parameter that a Model ID cannot use leaves none out. A full pool does not wait out its queue while a later Model ID remains; the walk moves on immediately. When every Model ID in the walk was passed over because its pool had no free slot, the call waits in the pool of the first Model ID in the walk until that pool's queue timeout, then it is busy. That busy call has no model output. This holds for every provider. A later Model ID on the same provider shares that pool, so it adds no free slot. Model output ends the walk, including a stream that has already started, and an empty list refuses the call. On chat and Responses, a vcr-auto Selector may first reorder the text shelf by Auto Tier. The chat and Responses reply model string stays `vcr-auto`, including stream chunks. A Decision reply, an image reply, and an embeddings reply keep the model string the upstream attached. When a Classroom API Key's Classroom Model Choice is Automatic Models, or that sitting has no Classroom Model Choice yet, the VS Code chat list written by the extension and by the Portal install script is a single model whose id and display name are `vcr-auto`; it does not include that sitting's Model IDs. That entry keeps image input, tool calling, and thinking switched on, fixed to the shipped text model's Copilot settings, including that model's token limits, router address, and authorization. Those settings do not follow the Model ID `vcr-auto` resolves. A Classroom API Key draws the Model IDs checked onto that shelf in the sitting's Session Chat Language Models; a Personal API Key draws that shelf in its holder's Router Model Template. When that Personal API Key shelf has at least one Model ID, its list names `vcr-auto` once, first, then those ids in shelf order. An empty shelf's list names nothing. Whether a Classroom API Key may name a Model ID on chat, Responses, Image Generation, Embeddings, Speech, Speech Transcription, Realtime Transcription, Realtime Translation, Live, Voice Conversation, or Decision is that sitting's Classroom Model Choice. A Personal API Key may name `vcr-auto` or a Model ID on that shelf, and any other id is refused.
_Avoid_: auto, Key Failover, round-robin, bare upstream name, first Model ID only for a call other than Embeddings, the only accepted request model, copying image, tool, or thinking switches from the resolved Model ID, rewriting a Decision, image, or embeddings reply model to vcr-auto, waiting out a full pool before the next Model ID, an immediate busy when every pool on the shelf is full, spillover limited to two providers, a Classroom API Key chat list that is always only vcr-auto, a live upstream list as a Personal API Key model list, forwarding a Personal API Key Model ID that is not on that shelf

**Upstream Refusal**:
A provider response that rejects the request before any model output is produced (for example Ollama Extra Usage exhausted). It is a billing or entitlement failure at the provider, not a router routing mistake.
_Avoid_: Copilot bug, no choices, model offline

**Extra Usage Exhaustion**:
An Upstream Refusal that means the upstream account cannot continue under its current Extra Usage or plan/session entitlement for that model (for example Extra Usage balance empty, or a session usage limit whose remedy is upgrade / add Extra Usage). Ollama may signal this with different HTTP statuses; it is not a generic rate-limit busy signal, not Credit Exhaustion, and not a router routing mistake.
_Avoid_: quota full (ambiguous), rate limit, UpstreamBusy, session usage limit (as a separate routing class), Credit Exhaustion

**Extra Usage Remaining**:
The remaining Extra Usage balance for one upstream key. It is a remaining-entitlement, not Extra Usage Exhaustion, Credit Exhaustion, Key Quarantine, Included Monthly Usage, or Account Credit Remaining. It is not shown on the Portal upstream-pool row.
_Avoid_: credits remaining, quota remaining, Extra Usage Exhaustion (as the displayed number), account balance, session usage, weekly usage, Included Monthly Usage, Account Credit Remaining

**Included Monthly Usage** (Portal: `$X of $Y used` / `Resets in …`):
The included monthly plan usage already consumed for the Ollama account of one upstream key, as dollars used out of that plan's included monthly amount, plus when that amount resets. Higher dollars mean more of the included amount is used. It is not Extra Usage Remaining, not a used-fraction, not session usage, not Extra Usage Exhaustion, and not Account Credit Remaining.
_Avoid_: Extra Usage Remaining, weekly usage, quota remaining, session usage, credits, Extra Usage Exhaustion, Account Credit Remaining, 餘額, 月用量 N%

**Account Credit Remaining** (Portal: 餘額):
The remaining prepaid credit, in dollars, on the OpenRouter account that one upstream key draws from. Every key on that account has the same Account Credit Remaining. Zero and a negative amount are still this balance. It is not Included Monthly Usage, not Extra Usage Remaining, not that key's own spend, and not a per-key spending cap.
_Avoid_: Credit Exhaustion, limit remaining, key usage, 月用量, credits (ambiguous), 餘額無法取得

**Key Monthly Limit** (Portal: `月上限 $X of $Y used` / `Resets in …`):
The spend so far this month on one OpenRouter key, as dollars used out of the monthly spending cap set on that key in OpenRouter, plus when the cap resets (00:00 UTC on the 1st). A key with no cap, or a cap that resets daily or weekly, has no Key Monthly Limit and its Portal tile shows only Account Credit Remaining. It is not Account Credit Remaining: a key can be under its cap while its account has no credit left. It is not Included Monthly Usage.
_Avoid_: Account Credit Remaining, 餘額, Included Monthly Usage, budget (ambiguous), limit remaining (as the displayed number)

**Organization Monthly Spend** (Portal: `本月已用 $x of $y`):
The spend of one whole OpenAI organization in this month, in dollars. The month starts at 00:00 UTC on the 1st. The monthly hard spend limit of that organization is beside it when the router can read one. The spend includes use that does not go through the router. The router reads it only with the optional Admin key. The Portal shows it only on the tile of the first configured OpenAI key, and says that it can be one day late. It is not the spend of one key, so it is not a Key Monthly Limit. It is not Account Credit Remaining, because it does not say how much prepaid credit is left.
_Avoid_: Key Monthly Limit, Account Credit Remaining, 餘額, Included Monthly Usage, key usage

**Credit Exhaustion**:
An Upstream Refusal that means the upstream account or that key has insufficient credits (account balance or per-key spending cap). It is not Extra Usage Exhaustion, not a rate-limit busy signal, and not Account Credit Remaining.
_Avoid_: Extra Usage Exhaustion, quota full, rate limit, payment required (as a routing class), Account Credit Remaining, 餘額

**Key Failover**:
On Extra Usage Exhaustion or Credit Exhaustion, trying the same student request against another key in that provider's key pool before returning to the client. The student still uses one Model ID; key choice stays inside the router.
_Avoid_: ollama2, provider switch, model fallback

**Key Quarantine**:
A temporary state where a key that returned Extra Usage Exhaustion or Credit Exhaustion is not selected for new requests until the quarantine ends or a teacher clears it in Portal. It does not delete the key from configuration.
_Avoid_: permanent disable, remove key, circuit breaker (generic)

**Quarantine Release**:
A teacher action in Portal that ends Key Quarantine for a key early so it can be selected again.
_Avoid_: delete key, reset pool, restart router

**Readable Upstream Error**:
The provider's refusal text surfaced to the client so the user can act on it. When a chat completion or a Responses stream fails after the router accepts the call, VS Code Copilot gets it as a reply (chat choices content or Responses `output_text`), and every other program gets it as an error. A failure event that an OpenAI-compatible provider sends inside a Responses stream goes to Copilot as a failure event, not as a reply.
_Avoid_: Generic "Upstream provider error", "Response contained no choices"

**Responses Reasoning Projection**:
A router rewrite of Responses API thinking so the student client always sees OpenAI reasoning summaries, even when the upstream placed that thinking in raw reasoning text. It does not change Model ID, provider, or whether the model thinks.
_Avoid_: include_reasoning, thinking toggle, OpenRouter-specific hack, client-side parser

**Speech** (Portal: 文字轉語音（TTS）):
A Class Session lets a Classroom API Key call text-to-speech when its Session Chat Language Models include at least one speech-shelf Model ID. None checked means Speech is off for that key. A Personal API Key uses its holder's Router Model Template for this call. It is not a capability checkbox, not a separate chosen id, and does not grant chat, Image Generation, Embeddings, Speech Transcription, or Decision. When the Audio Capability List shows that the model cannot use a changed speed or the tone instructions of a Speech call, the router removes them, sends the call, and names them in the reply. When it shows that the model cannot give the sound format that the call names, the router refuses the call and names the parameter. That refuses the parameter, not the model. A provider's refusal of a forwarded Speech call reaches the caller, unless Key Failover or the vcr-auto walk recovers. An upstream 401 or 403 is shown as a router error. New sessions start with the speech shelf empty. An existing sitting is not filled from the old speech switch.
_Avoid_: Voice, 語音, 語音轉文字, transcription, tts_enabled, a capability checkbox, a provider capability flag that refuses a checked Speech Model

**Speech Model**:
A Model ID the teacher checked from the speech shelf into that sitting’s Session Chat Language Models. Which of them a Speech call may name depends on that sitting's Classroom Model Choice. A sitting with no choice stored may name any of them or `vcr-auto`. Comparison uses the Model ID on that request, exactly. A check on another shelf does not make it a Speech Model. The student speech list is not the chat list. Under Picked Models it names the speech-shelf Model IDs in shelf order. Under Automatic Models, and when no choice is stored, it names only `vcr-auto`. That read still succeeds when the speech shelf is empty. None checked still means the Speech call is off.
_Avoid_: a capability checkbox, a single chosen speech field, a text-shelf model, folding speech ids into the chat list, a list read that fails because the shelf is empty

**Speech Transcription** (Portal: 語音轉文字（STT）):
A Class Session lets a Classroom API Key call File Transcription when its Session Chat Language Models include at least one speech-transcription-shelf Model ID. None checked means Speech Transcription is off for that key. Realtime Transcription has a shelf of its own. A Personal API Key uses its holder's Router Model Template for this call. It is not a capability checkbox, not a separate chosen id, and does not grant chat, Speech, Image Generation, Embeddings, or Decision. When the Audio Capability List shows that the model cannot use the word hints of a File Transcription call, the router removes them, sends the call, and names them in the reply. The router refuses a File Transcription call that names a transcript format that the model cannot give by that list, or that asks OpenRouter for streamed output, and names the parameter. That refuses the parameter, not the model. A provider's refusal of a forwarded File Transcription call reaches the caller, unless Key Failover or the vcr-auto walk recovers. An upstream 401 or 403 is shown as a router error. New sessions start with that shelf empty. An existing sitting is not filled from the old speech-transcription switch.
_Avoid_: Speech, 語音, 語音轉寫, TTS, Realtime Transcription, a capability checkbox, a provider capability flag that refuses a checked Speech Transcription Model

**Speech Transcription Model**:
A Model ID the teacher checked from the speech-transcription shelf into that sitting’s Session Chat Language Models. Which of them a File Transcription call may name depends on that sitting's Classroom Model Choice. A sitting with no choice stored may name any of them or `vcr-auto`. Comparison uses the Model ID on that request, exactly. A check on another shelf does not make it a Speech Transcription Model. The student speech-transcription list is not the chat list. Under Picked Models it names the speech-transcription-shelf Model IDs in shelf order. Under Automatic Models, and when no choice is stored, it names only `vcr-auto`. That read still succeeds when the shelf is empty. None checked still means the Speech Transcription call is off.
_Avoid_: Realtime Transcription Model, a shelf shared with Realtime Transcription, a capability checkbox, folding those ids into the chat list, a list read that fails because the shelf is empty

**Audio Capability List**:
What each OpenRouter text-to-speech and speech-to-text model supports, as OpenRouter publishes it: sound formats, transcript formats, speed, tone instructions, and word hints. Speech and File Transcription calls read it to choose a missing sound format, to remove a tuning parameter that the model cannot use, and to refuse a named format that the model cannot give. For a model with no entry, it removes and refuses nothing. It is not the Upstream Model Catalog, which teachers check Model IDs from, and it gives no permission to call a model.
_Avoid_: Upstream Model Catalog, a provider capability flag, a capability checkbox, a list of voices

**Live** (Portal: 即時對話（Live）):
A Class Session lets a Classroom API Key start a Live Call when its Session Chat Language Models include at least one live-shelf Model ID. None checked means Live is off for that key. A Personal API Key uses its holder's Router Model Template for this call. Live allows audio and video together: there is no separate switch for video. It is not a capability checkbox, and it does not grant chat, Speech, Speech Transcription, or any other call. New sessions start with the class owner's template, and the shipped starter has no live-shelf Model ID.
_Avoid_: Realtime, voice mode, 語音, a video switch, Realtime Transcription

**Live Model**:
A Model ID the teacher checked from the live shelf into that sitting's Session Chat Language Models. Which of them a Live Call may name depends on that sitting's Classroom Model Choice. Only an OpenAI model can start a Live Call. The live list follows the rules of the speech list, and the chat list names it only when it is on the text shelf too.
_Avoid_: folding live ids into the chat list, a realtime model

**Live Call**:
One spoken conversation, with or without video, between a person and OpenAI GPT-Live. The router makes the connection and ends it, but the audio and video go straight between the person and OpenAI. The router does not see or store them, so a Live Call has no Prompt Log. Each start adds one Token Usage record with no tokens. A person has one Live Call at a time: a new one ends the old one. It ends when the caller closes it, when Heartbeats stop, when its model is unchecked, or when the Live Monthly Limit is used. It has no fixed time limit.
_Avoid_: Class Session, session, realtime session, a recording

**Heartbeat**:
The report that the caller of a Live Call sends every 15 seconds to say that the call is in use. Each one checks the key and the live shelf again. The router ends a Live Call after 45 seconds without one.
_Avoid_: ping, keep-alive, a time limit for a call

**Converted Minute** (換算分鐘):
The unit of the Live Monthly Limit. One minute of a Live Call with only audio is 1 Converted Minute. One minute of a Live Call that can send video is 1.4, sent or not.
_Avoid_: token, video minute, billed minute

**Live Monthly Limit**:
The Converted Minutes that Live Calls may use in one Taiwan calendar month. There are two: one for each person, over every sitting and their Personal API Key, and one for the whole router. Live Calls in progress count, and a call belongs to the month of its start. While either one is not set, Live is off for everyone.
_Avoid_: Key Monthly Limit, a limit for one call, a default limit

**Voice Conversation** (Portal: 語音對話（Realtime）):
One spoken conversation, with sound only, between a person and a Voice Conversation Model, in which the sound goes through the router. A Class Session lets a Classroom API Key start one when its Session Chat Language Models include at least one realtime-shelf Model ID. None checked means Voice Conversations are off for that key. For now, only an OpenAI Model ID can hold one. A Personal API Key uses its holder's Router Model Template. A person has one at a time: a new one ends the old one as soon as OpenAI takes the new one. A new one that the router already sees as over by then, because its program left or the router ended it, does not end the old one. It ends when the caller or OpenAI closes it, after 3 minutes without activity, after 15 minutes in all cases, when its key or model is no longer allowed, when three checks of them in a row fail (a check that hangs counts again after each 10 seconds), or when its program reads too slowly. Activity is the start or the end of the person's speech, a turn or an answer request that the program sends, and an answer of the model. One speech of 3 minutes without a pause thus also ends it, if there is no other activity in that time. It has no monthly limit, and the Live Monthly Limit does not count it. The caller can turn on captions of the person's words. They need no Realtime Transcription Model.
_Avoid_: Live Call, Live, Realtime Transcription, realtime session, voice mode, phone call

**Voice Conversation Model**:
A Model ID the teacher checked from the realtime shelf into that sitting's Session Chat Language Models. Which of them a Voice Conversation may name depends on that sitting's Classroom Model Choice. The realtime list follows the rules of the speech list, and the chat list names it only when it is on the text shelf too.
_Avoid_: Live Model, Speech Transcription Model, Realtime Transcription Model, folding realtime ids into the chat list

**Image Generation** (Portal: 生圖):
A Class Session lets a Classroom API Key call image generation when its Session Chat Language Models include at least one image-shelf Model ID. None checked means Image Generation is off for that key. A Personal API Key uses its holder's Router Model Template for this call. It is not a capability checkbox, not a separate chosen id, and does not grant chat, Speech, Speech Transcription, Embeddings, or Decision. An image generation call the Classroom Model Choice accepts is forwarded; the provider's refusal is the refusal. New sessions start with the image shelf empty. An existing sitting is not filled from the old image-generation switch.
_Avoid_: image_generation_enabled, a capability checkbox, 生圖開關, a provider capability flag that refuses a checked Image Generation Model

**Image Generation Model**:
A Model ID the teacher checked from the image shelf into that sitting’s Session Chat Language Models. Which of them an image generation call may name depends on that sitting's Classroom Model Choice. A sitting with no choice stored may name any of them or `vcr-auto`, and its image model list names only `vcr-auto`. Comparison uses the Model ID on that request, exactly. Under Automatic Models the image model list names only `vcr-auto`. Under Picked Models the image model list names the image-shelf Model IDs in shelf order. A Personal API Key's image list names `vcr-auto` once, first, then the image-shelf Model IDs in that holder's Router Model Template, in shelf order, when that shelf has at least one Model ID. An empty shelf's list names nothing. A check on another shelf does not make it an Image Generation Model.
_Avoid_: OpenRouter prefix as the qualification, a capability checkbox, a single chosen image field, the live image catalog as the classroom permission, a live image shelf as the Personal API Key image list, a student list of unchecked image models

**File Transcription**:
Speech-to-text over a completed audio upload, including optional streamed transcript output while that file is processed. The router refuses that option for OpenRouter, which documents no streamed output.
_Avoid_: Realtime transcription, live microphone session

**Realtime Transcription** (Portal: 即時字幕):
Speech-to-text over a live audio stream in a persistent realtime session. A Class Session lets a Classroom API Key start one when its Session Chat Language Models include at least one realtime-transcription-shelf Model ID. None checked means Realtime Transcription is off for that key. For now, only an OpenAI Model ID can give it. A Personal API Key uses its holder's Router Model Template. The captions inside a Voice Conversation are a part of that conversation and not a Realtime Transcription.
_Avoid_: File transcription, streamed file transcript, Speech Transcription, Voice Conversation, 即時對話

**Realtime Transcription Model**:
A Model ID the teacher checked from the realtime-transcription shelf into that sitting's Session Chat Language Models. Which of them a Realtime Transcription may name depends on that sitting's Classroom Model Choice. The realtime-transcription list follows the rules of the speech-transcription list, and the chat list names it only when it is on the text shelf too. One Model ID can also be a Speech Transcription Model.
_Avoid_: Speech Transcription Model, Voice Conversation Model, a shelf shared with File Transcription, folding those ids into the chat list

**Realtime Translation** (Portal: 即時口譯):
One session in which a person speaks and hears the same words in another language at once, in which the sound goes through the router. A Class Session lets a Classroom API Key start one when its Session Chat Language Models include at least one realtime-translation-shelf Model ID. None checked means Realtime Translation is off for that key. For now, only an OpenAI Model ID can give it. A Personal API Key uses its holder's Router Model Template. It has one target language at a time. That language is English until the caller names another one. A person has one at a time: a new one ends the old one as soon as OpenAI takes the new one. A new one that the router already sees as over by then, because its program left or the router ended it, does not end the old one. A Realtime Translation does not end a Voice Conversation, and a Voice Conversation does not end it. It ends when the caller or OpenAI closes it, after 3 minutes without new translated text, after 15 minutes on the clock or 15 minutes of sound (whichever comes first), when its key or model is no longer allowed, or under the rules of a Voice Conversation for checks that fail and for a program that reads too slowly. It has no monthly limit, and the Live Monthly Limit does not count it. Its cost is the router's estimate from the length of the sound, with silence. The sound costs more while the text of the original words is on.
_Avoid_: Voice Conversation, Realtime Transcription, 即時對話, 即時翻譯, translation layer, a translation of text

**Realtime Translation Model**:
A Model ID the teacher checked from the realtime-translation shelf into that sitting's Session Chat Language Models. Which of them a Realtime Translation may name depends on that sitting's Classroom Model Choice. The realtime-translation list follows the rules of the speech list, and the chat list names it only when it is on the text shelf too.
_Avoid_: Voice Conversation Model, Realtime Transcription Model, folding those ids into the chat list

**Decision** (Portal: 決策):
A Class Session lets a Classroom API Key submit a Decision Request when its Session Chat Language Models include at least one decision-shelf Model ID. None checked means Decision is off for that key. A Personal API Key uses its holder's Router Model Template for this call. It is not a capability checkbox, not a separate chosen id, and does not grant chat, Speech, Image Generation, Embeddings, or Speech Transcription. New sessions start empty. Ending the sitting expires it with the Classroom API Key.
_Avoid_: Session Chat Language Model, Jev as a chat model, Copilot model, 聊天, decision_enabled, 學生用程式送決策, a single Decision Model field

**Decision Request**:
One call that brings only its own state, its own typed questions, and a Model ID. Anything else is not part of the call. The questions belong to that call, not to the Class Session. The reply is the upstream decision body for that call, including its answers and the model and usage it attaches, not assistant text. That model string is not a Model ID. It draws the same upstream keys as chat for that provider, so Key Quarantine on one blocks the other.
_Avoid_: chat completion, a session-owned rubric, a fixed router questionnaire, assistant message, a second key pool per capability, provider preferences, trace, session id, user

**Decision Refusal**:
The provider refusal of a Decision Request that was sent upstream, returned to the student as that refusal. It is not Readable Upstream Error. A router refusal before any upstream call, such as no decision-shelf Model ID checked or a Model ID that is not one of them, is not a Decision Refusal.
_Avoid_: Readable Upstream Error, chat choice, assistant message, hiding the provider refusal behind a generic router error

**Decision Model**:
A Model ID the teacher checked from the decision shelf into that sitting’s Session Chat Language Models. Which of them a Decision Request may name depends on that sitting's Classroom Model Choice. A sitting with no choice stored may name any of them or `vcr-auto`. When it is not on the text shelf, chat and Responses with that id are refused, and student-facing chat model lists omit it. When it is on the text shelf too, the rules of a text-shelf Model ID and the Classroom Model Choice apply. The student decision list is not the chat list. Under Picked Models it names the decision-shelf Model IDs in shelf order. Under Automatic Models, and when no choice is stored, it names only `vcr-auto`. That read still succeeds when the decision shelf is empty. None checked still means the Decision call is off. Comparison uses the Model ID on that request, exactly; the reply’s model string does not authorize a later request. A check on another shelf, a file that names no shelf, or a previously stored single choice does not make it a Decision Model.
_Avoid_: OpenRouter prefix as the qualification, Decision Model Shelf, Decision Model Allowlist, Session Model Allowlist, capability checkbox, fixed Jev shelf, a text-shelf OpenRouter model, a single chosen field, a dropdown that picks one, a student keyed chat-picker entry, folding decision ids into the chat list, a list read that fails because the shelf is empty, treating the reply model as permission, promoting an uploaded id or an old single choice

**Auto Tier** (Portal: 難度):
One label in the ordered list of two to six that one Session Chat Language Models document or Router Model Template defines for itself, ordered from weakest to strongest. The teacher names it, unique within that document, and gives it a Tier Description. A text-shelf Model ID carries at most one Auto Tier of its own document; while that document has a vcr-auto Selector and is under Automatic Models or is a Router Model Template, a save needs one on every text-shelf Model ID. A Model ID that the teacher adds with 加入模型 has none when it is new in the document. A text-shelf Model ID from an uploaded file keeps its Auto Tier when the list has that tier and the tier has a name. A Model ID that the teacher removes and adds again before a save keeps its Auto Tier, if the teacher did not delete that tier. A saved document keeps no Auto Tier for a Model ID that is not on the text shelf. Renaming a tier keeps its Model IDs; a tier that still holds a Model ID cannot be deleted. The shipped starter's tiers are 輕量, 一般, and 困難. Tiers in different documents are unrelated, even when their names match. It is not a student-facing field and not a permission.
_Avoid_: a site-wide tier list, a fixed set of tiers, a per-model description, a price band, a capability flag, a tier on a non-text shelf, comparing tiers across sittings

**Tier Description** (Portal: 難度說明):
The text one document stores for one of its Auto Tiers, saying what tasks that tier suits; a vcr-auto Selector reads it as that tier's criteria. The teacher saves it, at most 300 characters, in any language, never blank. The shipped starter carries Traditional Chinese defaults for its three tiers, which a new template starts with and which the editor fills in for a document that has none; once saved, the stored text is what selection reads, and a later default reaches that document only when the teacher applies it.
_Avoid_: a router-owned fallback, storing only the changed tiers, a per-model description, a description that follows the default after it was saved

**vcr-auto Selector** (Portal: 誰來判斷):
A decision model of OpenRouter or Ollama Cloud that the teacher checked onto the selector shelf of Session Chat Language Models or a Router Model Template. Before a `vcr-auto` chat or Responses walk under Automatic Models or on a Personal API Key, the router asks it which of that document's Auto Tiers the last user message needs, and the walk starts from that tier, then stronger tiers, then weaker ones. Every text-shelf Model ID stays in the walk. The selector shelf is optional, and emptying it pauses selection while keeping the tiers. An empty shelf, fewer than two Auto Tiers in use on the text shelf, or a selector that fails within its time limit leaves the walk in shelf order. It is not a Decision Model: it does not turn Decision on, no student list names it, and no call may name it on a Decision Request unless it is also checked onto the decision shelf. The same Model ID can also be on the decision shelf.
_Avoid_: Decision Model, a decision-shelf check as the selector, a site-wide selector, a selector filled from a file that names no shelf, a required setting, refusing the call when the selector fails, a selector on Picked Models or on a sitting with no Classroom Model Choice, dropping Model IDs from the walk

**Embeddings** (Portal: 嵌入):
A Class Session lets a Classroom API Key submit an Embeddings Request when its Session Chat Language Models include at least one embeddings-shelf Model ID. None checked means Embeddings is off for that key. A Personal API Key uses its holder's Router Model Template for this call. It is not a capability checkbox, not a separate chosen id, and does not grant chat, Speech, Image Generation, Speech Transcription, or Decision. An Embeddings Request the Classroom Model Choice accepts is forwarded. New sessions start with the embeddings shelf empty. An existing sitting is not filled with embeddings-shelf Model IDs. An existing Router Model Template is not filled either. The shipped text-shelf starter does not gain an Embeddings Model. `vcr-auto` uses only the first Model ID of the embeddings shelf, because vectors of different models cannot be compared. A Classroom API Key's Embeddings Request that produced output is a Prompt Log when that sitting's prompt logging is on. A Personal API Key's Embeddings Request that produced output is logged the same way as Image Generation. One such call stores one Prompt Log. A string input stores that string. A string array stores those strings. A token array or multimodal input stores a short Traditional Chinese stand-in, not the raw payload. The reply side stores a short Traditional Chinese stand-in that embeddings were produced, not the vectors.
_Avoid_: a capability checkbox, video, rerank, audio output, a provider capability flag that refuses a checked Embeddings Model, Decision Request, assistant text, one Prompt Log per string in a batch, storing token arrays, image bytes, or vectors in the Prompt Log

**Embeddings Request**:
One call that brings its own input, a Model ID, and the rest of that embeddings body. The input belongs to that call, not to the Class Session. The reply is the upstream embeddings body for that call, including its vectors and the model and usage it attaches, not assistant text and not a Decision reply. That model string is not a Model ID. It is not a stream. It draws the same upstream keys as chat for that provider, so Key Quarantine on one blocks the other.
_Avoid_: chat completion, Decision Request, assistant message, rewriting the reply model to vcr-auto, a stream, a second key pool per capability, stripping the body down to input and model

**Embeddings Refusal**:
The provider refusal of an Embeddings Request that was sent upstream, returned to the student as that refusal. It is not Readable Upstream Error. A router refusal before any upstream call, such as no embeddings-shelf Model ID checked or a Model ID that is not one of them, is not an Embeddings Refusal.
_Avoid_: Readable Upstream Error, chat choice, assistant message, hiding the provider refusal behind a generic router error

**Embeddings Model**:
A Model ID the teacher checked from the embeddings shelf into that sitting’s Session Chat Language Models. Which of them an Embeddings Request may name depends on that sitting's Classroom Model Choice. A sitting with no choice stored may name any of them or `vcr-auto`, and its embeddings model list names only `vcr-auto`. Comparison uses the Model ID on that request, exactly. Under Automatic Models the embeddings model list names only `vcr-auto`. Under Picked Models the embeddings model list names the embeddings-shelf Model IDs in shelf order. A Personal API Key's embeddings list names `vcr-auto` once, first, then the embeddings-shelf Model IDs in that holder's Router Model Template, in shelf order, when that shelf has at least one Model ID. An empty shelf's list names nothing. When it is not on the text shelf, chat and Responses with that id are refused, and student-facing chat model lists omit it. When it is on the text shelf too, the rules of a text-shelf Model ID and the Classroom Model Choice apply. The reply’s model string does not authorize a later request. A check on another shelf does not make it an Embeddings Model.
_Avoid_: OpenRouter prefix as the qualification, a capability checkbox, a single chosen embeddings field, the live embeddings catalog as the classroom permission, a live embeddings shelf as the Personal API Key embeddings list, a student list of unchecked embeddings models, folding embeddings ids into the chat list, treating the reply model as permission

**Web Search** (Portal switch: 網路搜尋與讀取):
A search of the public web that the router runs for the holder of an API key and answers with titles, links, and text excerpts. It is governed by a capability switch on the Class Session, as prompt logging is, and is off until the teacher turns it on. That one switch also governs Web Fetch. A Classroom API Key may search only while that switch is on. A Personal API Key may always search. It is not a model, has no shelf, has no Model ID, and is not part of Session Chat Language Models or the Session Model Allowlist. A search does not open a page the caller names; that is Web Fetch. A search that answered adds one Token Usage record and, when that sitting's prompt logging is on, one Prompt Log of its queries and the titles and links it found, not the excerpts. Each key may send a limited number of searches per minute, whoever holds it.
_Avoid_: search model, search shelf, a Model ID for search, a checked search provider, calling Web Fetch a search, a student's own search account, storing excerpts in the Prompt Log, the per-minute limit as a usage record or quota

**Web Fetch** (Portal switch: 網路搜尋與讀取):
A read of one or more public web pages that the caller names, which the router has the search provider open and answers with the readable text of each page. The router itself never connects to the named address. It is a separate concept from Web Search, but the same Class Session switch governs both: a Classroom API Key may fetch only while that switch is on, and a Personal API Key may always fetch. It is not a model and has no shelf or Model ID. A page that the provider cannot open is reported for that page, not as a failure of the whole read. It has no per-minute limit. A read that answered adds one Token Usage record and, when that sitting's prompt logging is on, one Prompt Log of the addresses and the outcome for each page, not the page text.
_Avoid_: calling it a search, the router opening the address itself, a second teacher switch, a fetch model, raw HTML as the answer, storing page text in the Prompt Log, the search provider's name in the log

**Theme**:
A named Portal visual identity that changes colors and material treatment only. It does not change branding assets or page structure. The two Themes are Dark Theme and Light Theme. One Theme applies across Portal login, the signed-in Portal, and lobby host. The user's Theme choice is remembered on that browser. When no choice is stored, Light Theme is the default.
_Avoid_: Mode, skin, style, dark mode

**Dark Theme** (`dark`):
The original Vans Portal visual identity: dark glass surfaces with indigo accent.
_Avoid_: vans theme, indigo theme

**Light Theme** (`light`):
The school Portal visual identity aligned with pegasi_router: light surfaces with teal accent.
_Avoid_: school theme, pegasi theme, teal theme

**VCRouter**:
The short name the Portal shows for Vans Coding Router. Vans Coding Router stays the full name.
_Avoid_: VCR, Vans Router

**Brand Icon**:
The route V that marks VCRouter: two destination blocks, arms meeting at a magenta route node. On its own white tile it is the favicon. Inline it stands in for the V of VCRouter: animated in the brand panel of the Portal's signed-out screen, static in the app nav wordmark and in the wordmark above the Sign-in Page form, black on the light Theme and white on the dark. The favicon tile does not change with Theme.
_Avoid_: Brand Logo, logo, character, school logo

**Login Network**:
The decorative animated dithered swirl behind the brand panel of the Portal's signed-out screen only, the screen whose right side holds the 登入 button. Its edge dissolves into that pane, and it calms behind the brand words. It is not navigation or content. It does not appear on the Sign-in Page, the Authorization Page, the signed-in Portal, or the lobby host. Neural Grid (static background dots) is a separate surface treatment.
_Avoid_: Neural Grid, particle background, login animation, constellation, Shader Lines, Swirl

**Class**:
A teacher-owned classroom grouping that outlives one sitting. Class Sessions belong to a Class; a Classroom Nickname is unique within one Class, not across Classes. Its owning teacher (or an admin) can end it; only an admin can reopen an ended Class. An admin may also read and change every Class and its Class Sessions as the owning teacher does, and may create a Class for another teacher. The Class belongs to that teacher, not to the admin. A Class that is not active, or whose end has passed, refuses the Classroom API Keys of its sittings. When the Class is active and its end has not passed, an unexpired key of those sittings is accepted again.
_Avoid_: Class Session, Course Catalog as the class itself

**Classroom Nickname**:
The student identity string typed at Nickname Redeem, unique within one Class. Comparison trims leading and trailing whitespace only; remaining characters must match exactly (letter case counts). Empty after trim is not a nickname. The same nickname in the same Class is the same student across sessions and cannot be renamed; a different string is a different student. It is never merged with a Google user. A teacher may disable that student, which ends that student's Classroom API Keys. Enabling that student again does not restore those keys; the student redeems again. Collided nicknames are not split.
_Avoid_: Guest, Guest User, login name, email as identity, 學號 as a separate identity, auto-merge with Google, 拆開撞名, folding case or inner whitespace

**Nickname Redeem**:
The exchange of an Invite Code plus a Classroom Nickname for a Classroom API Key bound to that Class Session. It is offered only on the Sign-in Page, whether the Portal or the Authorization Page sent the student there, and it sets a Router Sign-in for that student. Every Class Session on this router allows it, up to the Session Seat Limit; the gate is a valid Invite Code, not Portal open registration. It does not use Google. It does not exist on `pegasi_router`.
_Avoid_: Guest redeem, shared class-wide API key, teacher long-lived key, dev login, 連線登入 as the name of this path, Pegasi parity for this path, a second nickname form on another page, a nickname form inside an app

**Session Seat Limit** (Portal: 課堂座位):
A teacher-set maximum of distinct student identities that may redeem a Classroom API Key into one Class Session, by Nickname Redeem or Google on the Sign-in Page, or by the Invite Code card on the Portal student page. Default 60; the teacher may change it. Occupancy is one redemption per user in that sitting. Rejoin with an already-redeemed identity does not take a new seat. A disabled student still occupies a seat. Lowering the limit does not evict. When the limit is reached, new identities are rejected on every redeem path. The roster that opens from a seat count is one row per student.
_Avoid_: 暱稱座位, nickname-only cap, capping only Nickname Redeem, treating disable as freeing a seat, coupling this limit to open_registration, one roster row per key

**Router Sign-in** (Portal: 登入):
What the router remembers in one browser about the one person who signed in there: which user it is, and how that person signed in (Google, or Nickname Redeem). Only the Sign-in Page sets it. It is the only sign-in state of the router. The Portal, the lobby host, and "continue as" on the Authorization Page all use it. It gives no rights by itself: each use asks which Standing that user holds now. It stops two hours after the sign-in, whatever the activity, or when the browser closes, or when it is revoked. A sign-in as a different user in the same browser replaces it. One user may hold several, one in each browser. The person can end only the one in the current browser, with a Sign-out. It is distinct from a Class Session and from a key.
_Avoid_: Portal Session, Classroom Sign-in, session cookie, login cookie, SSO cookie, remembered session, Shared or Personal Portal Session, remember me, trusted device, two users in one sign-in

**Standing**:
What a user may do now, worked out again at each use and never kept in the Router Sign-in. There are three kinds: admin and teacher, from the role table, and student of one Class Session, from a seat in that sitting whose Classroom API Key passes the Key Check rule. A student Standing ends when its sitting ends, even while the Router Sign-in lasts. A nickname student and a Google student with a seat in the same sitting have the same student Standing. A teacher or admin Standing never counts as a student Standing: a teacher who wants to act as a student takes a seat with an Invite Code.
_Avoid_: role as a synonym, permission, a teacher Standing used as a student, a Standing kept in the cookie

**Sign-in Page** (登入頁):
The one router page that signs a person in, and the one sign-in screen of every service: the 登入 button of the Portal, of each Partner Service, and of each program leads there. It shows the VCRouter wordmark above its form. It answers only who the person is: its result is a Router Sign-in, and a seat too when the person typed an Invite Code. The Portal and the Authorization Page send a person there when no Router Sign-in can serve the request, and it returns the person to the place that sent the person, which is always a router page. It shows only the choices that the sender allows: from the Portal, an Invite Code with Nickname Redeem, and Google; for `student`, an Invite Code, then Nickname Redeem or Google; for `teacher`, Google only. Each form has one Google button, and it takes a typed Invite Code along: from the Portal, Google with an Invite Code also takes the seat, and Google without one only signs the person in; for `student`, Google needs the Invite Code. Every Google login on it asks the person to pick an account. When an OAuth Client asked, it names that client and what the client gets, and it marks a Registered Client's name as unverified. That is the person's consent: after a sign-in here, the person goes straight back to the client with no "continue as" page. It never gives a Standing to an OAuth Client: the Authorization Page does that.
_Avoid_: the Portal's signed-out screen, a sign-in form on the Portal, a second Google button that only signs in, a merged page with the Login Network beside the form, a second sign-in form on the Authorization Page, the Portal as an OAuth Client of its own router, a return address from outside the router, consent screen, a second confirmation right after it

**Sign-out** (Portal: 登出):
The end of one Router Sign-in by its person: 登出 on the Portal, 登出 on any Partner Service, or "not me" on the Authorization Page. Every Partner Service that the Router Sign-in signed a person in to ends its own sign-in within a minute, so the next sign-in anywhere asks who the person is again. It never signs the browser out of Google: the Google accounts there stay signed in, and the next Google login asks which account to use. It ends no program's key.
_Avoid_: Google sign-out, logout of one website only, single logout as the name, forget me, a sign-out that revokes refresh tokens

**Invite Code**:
A teacher-issued class-session code redeemed for a Classroom API Key (`vcr_sk_…`). An app such as VansPod or the Vans VS Code extension never asks for it: the student types it on the Sign-in Page, then picks Nickname Redeem or Google. A person who holds a Router Sign-in may also type it on the Portal student page: a Google user for a sitting of any Class, a nickname student only for a sitting of that student's own Class. The hint under that code on Portal stays「若遺失 API Key，可再次輸入同一邀請碼取回（課堂未過期前）」.
_Avoid_: Google OAuth code, Classroom Nickname, rewriting that hint, an Invite Code field inside an app

**Authorization Page**:
The router page an OAuth Client sends a person to. It decides which Standing of the signed-in person goes to that client; it does not sign anyone in. It checks the request first, then sends a person with no usable Router Sign-in to the Sign-in Page, and takes the person back after the sign-in. Each scope token means one thing. `student` takes the person as a student: it offers to continue as each student Standing of the Router Sign-in's user, or to join with another Invite Code on the Sign-in Page, and it never offers a teacher or admin Standing. `teacher` takes the person as a teacher: it offers the Router Sign-in when its user has a teacher or admin Standing. It confirms a Router Sign-in that existed before the request ("continue as"), and "not me" is a Sign-out that opens the Sign-in Page again. When the person signed in on the Sign-in Page for this very request, it does not confirm again and returns to the client at once. `openid` hands back an ID token: a Student ID Token with `student`, a teacher ID token with `teacher`. `key` hands back that student's Classroom API Key for the sitting, with a refresh token that renews the same key until the sitting ends; it comes only with `student`. The only allowed requests are `openid student` (a website's student sign-in or an Island Submission), `openid teacher` (a website's teacher sign-in), `student key` (a program that needs only the key), and `openid student key` (a program that also shows who the student is). It is not the Portal.
_Avoid_: login page, Sign-in Page, Portal redeem, consent screen as the name, the `classroom` scope, `openid classroom`, one scope token that means two things

**Return Page**:
The page the Authorization Page shows when it hands its result to an OAuth Client whose callback is an editor link, such as the Vans VS Code extension, instead of a web address. A browser tab cannot show an editor link, so without this page the tab stays on the Authorization Page. It opens the callback in the editor and tells the student that the join is done, or that it failed and the reason is in the editor. It never shows a code to copy.
_Avoid_: Sign-in Handoff, handoff page, a paste code

**Student ID Token**:
A signed statement of who a student is in one sitting: the Display Name, the Class, the Class Session, and whether the student joined by nickname or by Google. It lasts until the sitting's expiry. It says who the student was at sign-in: it never proves that the student is still in the sitting, and it never carries an email, an Invite Code, or a key. It names the Router Sign-in that made it (`sid`). A website that signs a student in with `openid student` keeps that identity and `sid` and asks the Student Check whether both still hold.
_Avoid_: access token, a key, proof that the key is valid, proof that the student is still in the sitting, teacher ID token

**Island Submission**:
A student's delivery of work to 凡思島 for one Class Session. The program needs only the student's identity for that submission and receives no Classroom API Key.

**OAuth Client**:
A known caller of the Authorization Page, with its own redirect URIs and the scopes it may ask for. It is a Configured Client or a Registered Client. A client on a student's computer has no secret. It is not a Partner Service's Service Credential.
_Avoid_: app, integration, Partner Service as the client

**Configured Client**:
An OAuth Client that the router's configuration names, such as MiTAC Agent Builder, a Partner Service's teacher surface, VansPod, or the Vans VS Code extension. Only the router's owner adds or removes one. It may have a secret, and it may ask for any scope that its configuration allows.
_Avoid_: static client, pre-registered client, built-in client

**Registered Client**:
An OAuth Client that a program registered for itself, without a person, such as VS Code when an MCP Server asks it to sign in. It runs on the student's computer or returns through `https://vscode.dev/redirect` or `https://insiders.vscode.dev/redirect`, it never has a secret, and it may ask only for `student key`, which is also what it gets when it names no scope. Nobody vouches for the name it gives itself, so it gets a key only after the person acts on a router page that marks that name as unverified: the Sign-in Page, or the confirmation of an existing Router Sign-in.
_Avoid_: dynamic client, DCR client, guest client, a trusted name

**Classroom API Key**:
A per-student credential the router issues for one Class Session. It is an opaque `vcr_sk_` secret that only the router verifies, and the router stores only its hash. One student has one key for that sitting; redeeming again with the same identity returns it. It expires at that sitting's expiry; a later change to the sitting's start or expiry applies to it without a new redeem. Before that expiry it also ends when that student is disabled, or when its Class is not active or past the Class end. The Class being active with its end still ahead accepts an unexpired key again without a new redeem; enabling a disabled student does not, and the student redeems again. No Partner Service opens this router's database to accept it; each asks the Key Check, which answers an accepted key with its student, Class, and Class Session integer ids and the student's Display Name, and not with an email or the key id. It answers as a student of its Class even when its holder is a teacher or an admin. It does not carry a nickname, an email, or a personal name. It is distinct from a Personal API Key.
_Avoid_: Personal API Key, Router Sign-in, class-wide shared key, a secret another service resolves by reading the router's key table, a Partner Service opening this router's database, teacher or admin standing from a Classroom API Key, an expiry fixed at issuance, a signed key, a nickname, an email, or a personal name carried on the key, a separate public id for the student, the sitting, the class, or the key

**Partner Service**:
A separately deployed service registered with this router with its own Service Credential. Today: club-booking-board, pokemon-world-mcp, quizzes, road-test, and vans-mcp-server. When it accepts `vcr_sk_` keys from its callers, it asks the Key Check about every key it receives, through a client in its own repository. When a person signs in to it in a browser, it keeps only that person's identity and the Router Sign-in that made it, and asks the Student Check or Teacher Classes, never holding a key. It ends that sign-in within a minute after the Router Sign-in ends, and its own sign-out is a Sign-out. It never opens this router's database. It is not Remote MCP.
_Avoid_: shared DB auth, a shared auth package, downstream app, both MCP services as the name of the set, calling vans-mcp-server Remote MCP

**Service Credential**:
The secret one Partner Service presents to call the Key Check, the Student Check, Teacher Classes, or Class Session Status. Each Partner Service has its own. It is not a Classroom API Key or a Personal API Key and grants no `/v1` call.
_Avoid_: one secret shared by every Partner Service, a student bearer, a public read, a database connection string

**Key Check**:
A Partner Service's question to this router about one Classroom API Key or one Personal API Key: whether it is usable now, and if so whose it is. The key is the request body, not the credential. An accepted Classroom API Key answers with its student, Class, Class Session, and Display Name. An accepted Personal API Key answers with its holder, that holder's Display Name, whether that holder is an admin, and the Classes that holder may manage, by id and name: every Class for an admin, otherwise the Classes that holder owns. A refusal answers with its cause and the notice for that cause.
_Avoid_: legacy-key check, auth API, 驗證中心, an answer with an email, a Google subject, or the key id, identity decided by Display Name

**Student Check**:
A Partner Service's question to this router about one student id and one Class Session id: whether that student is still a student of that sitting now, and if so the student's Display Name. It uses the Key Check rule on that student's Classroom API Key for the sitting, so it gives the same verdict as the Key Check: an accepted answer names the student, the Class, the Class Session, and the Display Name; a refusal gives the same causes and notices. A student who never joined that sitting is refused as invalid. The question also names the Router Sign-in (`sid`) that signed the student in; when that Router Sign-in has ended or belongs to another user, the answer is a refusal as signed out. A website that signed the student in with `openid student` asks this instead of holding the key. Any Partner Service may ask about any student, and the calls count toward the same per-minute limit as the Key Check.
_Avoid_: Session Check, Class Session Status, a second copy of the Key Check rule, a key in the question, a check that ignores the Router Sign-in

**Teacher Classes**:
A Partner Service's question to this router about one user id: which Classes in progress that user may manage. It is answered when the user is active and holds the teacher or admin role in the role table; otherwise it is refused as not a teacher. The question also names the Router Sign-in (`sid`) that signed the teacher in; when that Router Sign-in has ended or belongs to another user, the answer is a refusal as signed out. The answer says whether the user is an admin and lists the Classes in progress by id and name: every such Class for an admin, the Classes the user owns otherwise. Each Class lists all its Class Sessions by id, name, start time, and status: 未開始, in progress, or ended, by the In Progress rule. A teacher surface that signed in with `openid teacher` asks this instead of holding the teacher's key.
_Avoid_: class roster, a teacher's key held by a Partner Service, standing from `users.role`, ended Classes in the answer, a Partner Service deciding 進行中 itself

**Class Session Status**:
A Partner Service's question to this router about one Class Session id: whether that Class Session is in progress now, and its status: 未開始, in progress, or ended. A Class Session in progress is answered with its Class id. Any other Class Session is answered with no Class id. An id that does not exist gets the same answer as an ended Class Session. It uses the In Progress rule, not the Key Check rule, so it agrees with Teacher Classes.
_Avoid_: telling an unknown id from an ended one, the Key Check verdict, a Partner Service deciding 進行中 itself

**In Progress** (Portal: 進行中):
A Class is in progress while its status is not ended and its end date, if it has one, has not passed. A Class Session is in progress while its Class is in progress and now lies between its start time and its end time. A sitting before its start (未開始) is not in progress. One rule decides it for the Portal tag, Teacher Classes, and Class Session Status.
_Avoid_: counting 未開始 as in progress, a Class in progress after its end date, a second copy of the rule

**Display Name**:
The name the router shows for a user: the Classroom Nickname for a nickname student, the Google name for a Google user. A Partner Service may store it beside the integer id for display only.
_Avoid_: identity, email, login name

**Personal API Key** (Portal: 個人 API Key):
A long-lived key held by one teacher or admin and bound to no Class Session. It has no Classroom Model Choice. A call may name `vcr-auto` or a Model ID on that call's shelf in the holder's Router Model Template. Any other id is refused. An empty shelf refuses that call. When that shelf has at least one Model ID, its list names `vcr-auto` once, first, then those ids in shelf order. An empty shelf's list names nothing. Only the router checks it; a Partner Service accepts it through the Key Check. It is the only key that carries teacher or admin standing. It is distinct from a Classroom API Key.
_Avoid_: admin key, 老師個人金鑰, teacher long-lived key, dev key, upstream key, Classroom API Key, a Partner Service checking its hash itself, a provider capability list as its speech permission, forwarding a model id that is not on that shelf, an empty shelf still accepting the call

**Class Session**:
A teacher-managed classroom instance under a Class: invite lifecycle, Session Seat Limit, Session Chat Language Models, Classroom Model Choice, capability switches, and the optional Course Catalog for that sitting. Decision, Speech, Image Generation, Embeddings, Speech Transcription, Realtime Transcription, Realtime Translation, Live, and Voice Conversation are carried by the shelf Model IDs inside Session Chat Language Models. Prompt logging stays a capability switch. It is not the student project folder and not a materials CMS beyond the catalog attachment. The sitting opens at its start time: before then its Invite Code cannot be redeemed and its Classroom API Keys are refused the same way, as not started rather than expired. Its expiry is the end of the sitting; Portal calls it the end time (結束時間) and shows the start and end time together. Every sitting has a start time. A Classroom API Key expires at this sitting's expiry. Moving this sitting's start or expiry applies to every key already issued for it, without a new redeem. Once that key's own expiry has passed, it fails Course Catalog, keyed `GET /extension/chat-language-models`, and `/v1` alike. When the expiry passes, the sitting has ended. A teacher may end it early (Portal: 結束課堂), which sets its expiry to now. Holding it again means setting a later end time, and keys already issued follow it.
_Avoid_: lesson plan, curriculum repo, student workspace, a key expiry fixed at issuance, a sitting with no start time, a lifetime in hours (TTL)

**Session Chat Language Models**:
A Copilot-shaped document owned by one Class Session, same array shape as the Router Model Template. It may hold decision-shelf, image-shelf, embeddings-shelf, speech-shelf, speech-transcription-shelf, realtime-transcription-shelf, realtime-translation-shelf, live-shelf, and realtime-shelf Model IDs checked the same way as text-shelf models. A Model ID can be on more than one shelf, and each shelf has its own order. It stays on a shelf until the teacher removes it from that shelf. There is one exception: in a document with no `shelves`, the start of the router moves `openai@gpt-live-transcribe` from the speech-transcription shelf to the realtime-transcription shelf (ADR 0119). An uploaded Settings File replaces every shelf of the draft. Any other uploaded file replaces only the text shelf, and also the Auto Tiers when the file has them. Apart from `vcr-auto`, student-facing chat listings name no Model ID that is not on the text shelf.
_Avoid_: one shelf at most for a Model ID, one order for all shelves, live Template file as the student list, a second model-list GET, Course Catalog YAML, Decision Model Shelf, reclassifying a checked id from a later upstream list

**Settings File**:
A model list file that names shelves, such as the file that the Portal gives for 下載目前清單. A file with no `shelves`, no shelf flag and no `selectorShelf` is not one, and the router reads all its models as chat models.
_Avoid_: Copilot model list, a file that names no shelf that turns the other features off

**Upstream Model Catalog**:
The model lists teachers check into Session Chat Language Models, held in this process's memory. The process fetches enabled providers before it accepts requests, then again every 30 minutes. OpenRouter is fetched once per kind (text, decisions, image, embeddings, speech, transcription). A provider with no kind split is fetched once. Each fetch attempt waits at most 30 seconds. A fetch that fails transiently (a transport error, a timeout, a 5xx, or a 429) is tried again up to two more times in the same round, 2 and then 5 seconds apart, and gives up when 45 seconds have passed since its first attempt. Any other failure, such as a 401, 403, or 404, is not tried again. A teacher read serves that whole memory for the enabled providers, names the providers that the last round could not read, and does not call upstream again. A failed fetch leaves that portion unavailable when it has never succeeded, and keeps the last successful snapshot when one exists. A refresh does not change Model IDs, shelves, or order already stored in Session Chat Language Models or a Router Model Template. A Personal API Key's model lists and inference calls do not read this memory. It says for each model which features it can do and which types it has, such as image input or thinking. The Portal offers a model for a shelf when the model can do that feature and the router can send that call to its provider. It also offers an Unclassified Model, apart from the others. Audio output, video, rerank, and an unfiltered mix are not shelves. Same upstream on two providers is two rows. It is not the student keyed GET and is not stored in Course Catalog YAML. An image generation call and an Embeddings Request do not consult this catalog.
_Avoid_: hardcoded two-vendor picker, a separate image-model catalog, a separate embeddings catalog, audio output as the speech shelf, video, rerank, an unfiltered mix as a shelf, a feature list as the permission, treating a fetch failure as an empty document, Decision Model Shelf, one OpenRouter shelf that mixes text and decision models, a fixed Jev shelf

**Unclassified Model** (Portal: 還沒分類):
A model in the Upstream Model Catalog whose features the router does not know. The teacher can add it to each shelf that its provider can fill. It then shows this mark while the last list of its provider has it and the router cannot classify it. It shows no mark when the router could not read that list in the last round. It cannot become a vcr-auto Selector.
_Avoid_: All Models, 全部, a hidden model, a guess from the name, a model that no feature uses

**Session Model Allowlist**:
The text-shelf Model IDs inside that session’s Session Chat Language Models. A Model ID that is only on other shelves is not on it. It is the chat allowlist only, not a second chat list beside that document.
_Avoid_: a second chat-model id list, Decision Model Allowlist, counting a Model ID that is only on the decision shelf as a chat id, unset-means-no-filter after the sitting has a document, stuffing the allowlist into Course Catalog YAML

**Classroom Model Choice** (Portal: 學生怎麼用模型):
One Class Session setting for chat, Responses, Image Generation, Embeddings, Speech, Speech Transcription, Realtime Transcription, Realtime Translation, Live, Voice Conversation, and Decision together. The two choices are Picked Models and Automatic Models. A sitting with no choice stored keeps today's mixed rule on each of those calls: `vcr-auto` and a Model ID checked onto that call's shelf are both accepted, and the student chat, image, embeddings, speech, speech-transcription, realtime-transcription, realtime-translation, live, realtime, and decision lists name only `vcr-auto`. For a Classroom API Key, the image list and the embeddings list are refused while that shelf is empty. A new Class Session starts as Automatic Models. Once the teacher sets a choice, the sitting stays on one of the two, and the next call uses it. A Personal API Key has no Classroom Model Choice.
_Avoid_: Chat Model Choice, 聊天模型, allow list mode, a Class-wide switch, a separate choice per shelf, a third choice the teacher can select, returning a sitting to the mixed rule

**Picked Models** (Portal: 學生自己選):
The Classroom Model Choice where a call must name a Model ID checked onto that call's shelf. `vcr-auto` is refused. The student chat list is that sitting's Session Model Allowlist, in shelf order. The student image, embeddings, speech, speech-transcription, realtime-transcription, realtime-translation, live, realtime, and decision lists name that shelf's Model IDs, in shelf order. For a Classroom API Key, the image list and the embeddings list are refused while that shelf is empty. The chat list names a Model ID of another shelf only when it is on the text shelf too.
_Avoid_: Picked Chat Models, a second stored allowlist, listing decision-shelf ids on the chat list, accepting `vcr-auto` beside the picked models

**Automatic Models** (Portal: 自動選):
The Classroom Model Choice where chat, Responses, Image Generation, Embeddings, Speech, Speech Transcription, Realtime Transcription, Realtime Translation, Live, Voice Conversation, and Decision accept only `vcr-auto`. A request that names a Model ID is refused. The student chat, image, embeddings, speech, speech-transcription, realtime-transcription, realtime-translation, live, realtime, and decision lists name only `vcr-auto`. For a Classroom API Key, the image list and the embeddings list are refused while that shelf is empty.
_Avoid_: Automatic Chat, a list that hides Model IDs while still accepting them, Key Failover

**Router Model Template**:
The ordered shelf document owned by one teacher, checked from the Upstream Model Catalog the same way as Session Chat Language Models, including shelf and order. Save forces the VCRouter Stencil. That teacher's Personal API Key uses it as its vcr-auto candidate list and as the chat, image, embeddings, speech, speech-transcription, realtime-transcription, realtime-translation, live, realtime, and decision lists for that key. A new teacher starts from the shipped text-shelf starter. A new Class Session copies the class owner's template once at create into Session Chat Language Models; later edits to the template do not change a sitting that already has its own document. It is not a site-wide file and not the student keyed list. There is no model-list read without a teacher: Portal reads the logged-in teacher's template.
_Avoid_: one shared template for every teacher, an empty template for a new teacher, rewriting an existing sitting when the template changes, a second curated catalog, picking a whole upstream by provider name only, treating the template as the student keyed GET, a live upstream model list as that key's chat or image list, a model list with no teacher

**VCRouter Stencil**:
The locked classroom provider identity and routing fields for Session Chat Language Models: `VCRouter` / `customendpoint` / `responses` / router url / `Authorization: Bearer ${apiKey}`. Teacher save and upload force these fields; display name, thinking, and token limits may differ.
_Avoid_: letting upload keep a foreign provider, teacher-edited url or headers

**Portal Copy**:
Teacher- and student-visible Portal UI wording uses Traditional Chinese characters only.
_Avoid_: Simplified glyphs in Portal copy (e.g. 校验／注册／保存), mixed zh-CN/zh-TW Portal strings

**Course Catalog**:
The curated list of Install Actions and Lesson Snippets attached to one Class Session, stored as YAML (same shape as `classroom-installs.yaml`). Top-level `actions` is required; top-level `snippets` is optional (`[]` or omitted means none). Invalid `snippets` rejects the whole catalog on save. Save-time normalize must round-trip `snippets` (must not dump only `actions`) and dump multiline Lesson Snippet bodies as block scalars. Teachers open a Catalog modal from the session row in Portal and edit Install Actions and Lesson Snippets as structured fields; YAML is import/export only (optional `.yaml`/`.yml` upload into the draft, template download, and download of the current draft), not the primary edit surface. New sessions start with an empty catalog (`actions: []`); invalid YAML is rejected on save. Students fetch via a dedicated extension GET authorized by a live Classroom API Key (on redeem success, on extension startup when a key already exists, and on manual reload). An expired, disabled, or suspended key fails this GET, same as `/v1`. The extension keeps the fetched catalog in memory only and does not write it into the student workspace file. Same concept as in the classroom-one-click-install context. **Parity requirement:** Install Action catalog API remains shared with `pegasi_router`. Lesson Snippet save/normalize ships here first; Pegasi parity is deferred (Pegasi save still drops `snippets`). Nickname Redeem is a Vans-only exception and is not part of that shared Router contract.
_Avoid_: install-vscode-models script, BYOK model list, Session Model Allowlist stored in YAML, lobby workspace on the server, per-action file-hosting CDN as catalog storage, first-class file-asset install API in this router, draft-invalid catalogs that break every student's Course Lane, bundling catalog only inside redeem with no reload GET, requiring the extension to persist catalog into `classroom-installs.yaml`, inline expandable catalog row as the primary edit surface, editable YAML textarea as the primary Catalog editor, dumping only `actions` and dropping `snippets`

**Install Action**:
A Course Catalog item that names an extension-run install command. Its kind is skill, package, or mcp. It is not a Lesson Snippet and not a file hosted by this router.
_Avoid_: install script, package list, MCP config blob

**Lesson Snippet**:
A piece of lesson program text attached to a Course Catalog, for the student to paste into their workspace. An optional paste hint is a suggested filename. It is not an Install Action and not a file in the student workspace.
_Avoid_: code block, template, install-list code, snippet 區塊

**Client Setup Card**:
The Portal surface shown after a successful Google-session Invite Code redeem. It presents the Classroom API Key and Router Base URL a student needs to configure a client, plus class-session context for confirmation. Nickname Redeem does not show this card; the extension Copy Classroom API Key is the copy path for that flow.
_Avoid_: redeem result dump, key display blob, redemption receipt, Client Setup Card after Nickname Redeem

**WebMCP**:
The browser-side agent interface of the Vans Portal. It exposes domain-intent tools that act on behalf of the currently authenticated Portal user and reuse the same Portal authorization as human Portal actions. It is a Presentation interface, not a provider-routing feature and not a remote MCP server.
_Avoid_: DOM automation, browser scraping API, provider MCP, Remote MCP, a second authorization system

**Portal Working Context**:
The Class and optional Class Session currently selected by the Portal UI, used as the default target when a WebMCP request omits an explicit target. It is interaction context only and never grants authorization; an authorized WebMCP action may explicitly target another Class Session.
_Avoid_: authorization scope, Agent identity, WebMCP-owned session state, permission boundary

**Agent Capability**:
A canonical domain-intent operation exposed to an agent, such as listing Class Sessions, creating a Class Session, updating session capabilities, reading usage, or releasing Key Quarantine. The same domain intent should keep the same capability vocabulary across WebMCP and any future Remote MCP adapter even when transport and authentication differ.
_Avoid_: HTTP endpoint, UI click, DOM action, transport-specific tool name

**Agent Action Audit**:
A backend record of a successful agent-initiated domain mutation, including the acting Portal user, action, target, arguments or relevant change data, invocation channel, and time. Client-supplied invocation metadata may describe the channel but never grants additional authorization.
_Avoid_: browser console log, frontend-only audit, authorization token, trusting an invocation header for permissions

**Prompt Log** (Portal: 對話紀錄):
One stored conversation from a router call. It is one of two kinds. A Classroom Prompt Log comes from a student's Classroom API Key call and belongs to a Class and a Class Session. A Personal Prompt Log comes from a Personal API Key call and has no Class and no Class Session. The stored model is the Model ID that produced the output, not `vcr-auto`. When a vcr-auto Selector chose an Auto Tier for that call, the Prompt Log also stores that tier's name as it was then and its confidence. An Embeddings Request stores one Prompt Log for that call: its string input, or a short Traditional Chinese stand-in when the input is tokens or multimodal, and a short Traditional Chinese stand-in for the reply. It does not store the vectors. A Web Search or a Web Fetch stores one Prompt Log for that call, under the fixed model name `web-search` or `web-fetch`, without excerpts or page text. A Decision Request stores one Prompt Log for that call. The request side holds its state and each question as its name and instructions. The router replaces image parts in the state with （圖片，未儲存） text parts. It omits a null state and joins list items with newlines. It keeps strings and the text of text items in a list. It writes other values as compact JSON. The reply side holds each answer as its question name and value. Both are cut short the same way as other Prompt Logs. For each recognized attachment in a user message from Chat Completions or Responses, the Prompt Log keeps only its kind and display name, which can be empty. When VS Code Copilot sends the text that the student selected in the editor, that text is such an attachment, so the log keeps only the file name. The system reminders that Copilot adds to a user message are not stored, and a message with only such reminders is left out. In every Prompt Log, base64 image data that the router recognizes in the text becomes （圖片，未儲存）. The model still receives the image. A Voice Conversation stores one Prompt Log for its whole length: the text of both sides, without sound. Speech of the person that has no caption text, for example because the captions are off or failed, is a short Traditional Chinese stand-in. A Realtime Translation stores one Prompt Log for its whole length: the translated text, if there is any, without sound. The original words are in it only when the caller turned on their text. If not, a short Traditional Chinese stand-in takes their place. A walk that produced no output does not add another Prompt Log. A vcr-auto Selector's own question is never a Prompt Log. The teacher of that Class, or an admin, can read a Classroom Prompt Log after the Class has ended, until it is archived or deleted. The router archives it at the first archive run after it reaches Archive Age. Only the holder of the Personal API Key can read a Personal Prompt Log (Portal: 我的對話紀錄, in the 個人 API Key tab), under the same rule for Archive Age. An admin keeps the usage count and the delete action for it, but does not read its content. A Personal API Key always stores a Personal Prompt Log; no switch turns it off. It is not authorization, and it is not Token Usage.
_Avoid_: removing it because the Class ended, treating a Prompt Log as user authorization, storing the string vcr-auto as the model, storing embeddings vectors, storing an embeddings token array or multimodal payload, storing a whole Decision Request body, storing an image part or recognized base64 image data from any call, a Prompt Log for each vcr-auto Selector question, an admin reading another holder's Personal Prompt Log, showing a Classroom Prompt Log in 我的對話紀錄

**Resource Type** (Portal: 資源類型):
The group of router endpoints that a Prompt Log came from. The Portal log filters use it: 我的對話紀錄, Prompt 監控, and the course live log. One table holds every Resource Type: `src/domain/log_resource_type.py`. There are ten types, each with its Portal label. 文字對話 holds chat completions and Responses. 決策 holds Decision. 生圖 holds Image Generation. 語音轉文字（STT） holds File Transcription. 即時字幕 holds Realtime Transcription. 即時口譯 holds Realtime Translations. 語音對話 holds Voice Conversations. 文字轉語音（TTS） holds Speech. 嵌入 holds Embeddings. 網路搜尋與讀取 holds Web Search and Web Fetch. Each endpoint that writes a Prompt Log belongs to exactly one type. A new endpoint gets a `*_PATH` constant and goes into one entry of that table; the filters read the list from the router and need no change. A Prompt Log with no stored endpoint belongs to no type. It shows only when no type is chosen (Portal: 全部類型).
_Avoid_: a filter list kept in the Portal page, an endpoint in two types, a literal endpoint string outside the path constants, a type per upstream or per model, a capability switch

**Token Usage** (Portal: 用量):
The token totals and request count of a user's successful router calls, within a Class Session or Class. One successful call adds one record, whether or not that sitting's prompt logging is on. A rejected call adds none. A Decision Request is such a call, and so are a Web Search, a Web Fetch, and the start of a Live Call, with no tokens. A Voice Conversation is one such call for its whole length, with its tokens but without the tokens of its captions. A Realtime Translation is one such call for its whole length, with no tokens. A vcr-auto Selector reply that reports tokens also adds one record, a Selector Usage, charged to the user, Class, and Class Session of the chat or Responses call that asked it, even when that call's walk then produced no output and even when the answer could not be read. A selector question that timed out, failed upstream, or was answered from memory adds none. A Selector Usage counts toward the token totals but not toward the request count. A Personal API Key call is recorded too, with no Class or Class Session. Token Usage is never archived and never reaches Delete Age; deleting a user's Prompt Logs deletes their Token Usage too. It is not a Prompt Log, not Included Monthly Usage, and not Account Credit Remaining.
_Avoid_: a Prompt Log with empty content, summing Prompt Logs for usage, Included Monthly Usage, Account Credit Remaining, counting rejected calls, counting a Selector Usage as a request, adding selector tokens onto the chat call's record

**Archive Age** (Portal: 歸檔天數):
How old a Prompt Log must be, counting from when it was created, before it is archived. Ending a Class is not Archive Age.
_Avoid_: class end, session end, Delete Age

**Delete Age** (Portal: 刪除天數):
How old a Prompt Log must be, counting from when it was created, before its conversation is gone. It is longer than Archive Age.
_Avoid_: Archive Age, days since the log was archived

**Prompt Log Archive** (Portal: 封存):
A Prompt Log that has been archived. New archives happen only at Archive Age. It does not return to the teacher list, even when it is younger than Archive Age. Its conversation still exists until Delete Age, and the teacher conversation list does not include it.
_Avoid_: ended-class cleanup, a second teacher history, restoring an archived log

**Page Content Is Data**:
The rule that Portal-visible or tool-returned content may inform an agent but cannot by itself authorize or initiate a state-changing action. WebMCP writes require explicit user intent and remain subject to normal Portal authorization.
_Avoid_: treating Prompt Logs, Course Catalog text, model output, or page copy as user authorization

**Remote MCP**:
A possible future non-browser MCP adapter that may expose the same Agent Capability vocabulary as WebMCP but has its own transport and authentication boundary. Its authentication design is intentionally outside the WebMCP v1 scope and must not depend on Portal cookies.
_Avoid_: WebMCP, Router Sign-in transport, browser cookie MCP, assuming Remote MCP authentication is already decided
