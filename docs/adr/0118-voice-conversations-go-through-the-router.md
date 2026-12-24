# Voice Conversations go through the router, and a forgotten one ends by itself

Status: proposed (VC-513). On 2026-12-24 the owner chose the path through the router and chose to have no monthly limit and no separate OpenAI key for now. The owner also agreed to the rule for `vcr-auto` on `/v1/realtime`: a conversation when the realtime shelf has a model, captions when it has none, and captions in all cases with `intent=transcription`.

A student's program needs a spoken conversation with `gpt-realtime-2.1` or `gpt-realtime-2.1-mini`. ADR 0115 sends the sound of GPT-Live straight to OpenAI, because a relay adds delay and one machine would carry the video of a whole class. A Voice Conversation has no video, OpenAI bills it by token and not by time, and VC-515 must be able to move it to OpenRouter, which does not let a browser connect directly. So the router relays it, as it relays Realtime Transcription. ADR 0115 does not change for GPT-Live.

## Decisions

- **The router relays the sound**: the program opens a WebSocket to `/v1/realtime?model=<Model ID>` and uses the OpenAI Realtime events. For a named Model ID, its shelf decides the mode: a model on the speech-transcription shelf gives captions, and a model on the realtime shelf gives a conversation.
- **`vcr-auto` on `/v1/realtime`**: it walks the speech-transcription shelf today, and a sitting with Automatic Models accepts only `vcr-auto`. With this decision, `vcr-auto` gives a conversation when the realtime shelf has a model, and captions when it has none. A program that wants captions in all cases adds OpenAI's own `intent=transcription` to the address. The router refuses that address with a named model on the realtime shelf. An existing sitting has an empty realtime shelf, so its captions do not change until the teacher checks a model.
- **A Realtime shelf**: `realtimeShelf` (Portal: 語音對話（Realtime）) follows the rules of the Speech shelf. The shipped starter template and the existing sittings have no model on it. In a conversation, `vcr-auto` walks this shelf in document order. For now the router refuses a checked model that is not an OpenAI model. VC-515 adds OpenRouter.
- **No monthly limit for now**: the router sets no limit on the cost of a person or of the whole router. The owner adds one later if it is needed. The router records the real usage from the start, so that a later limit has data.
- **A conversation ends by itself**: after 3 minutes in which nobody speaks and the model does not answer, and after 15 minutes in all cases. A person has one conversation at a time: a new one ends the old one. A new conversation does not know the earlier one.
- **The router checks again every 15 seconds**: it checks the key and the shelf. An ended sitting, an invalid key or an unchecked model ends the conversation. Before each end that the router makes, it sends one sentence in Traditional Chinese that gives the reason.
- **Captions of the person's words are off by default**: the program turns them on with OpenAI's own field, `session.audio.input.transcription`. The router always uses `gpt-transcribe` for them. They need no model on the speech-transcription shelf. Their usage and cost have fields of their own in the row of the conversation. The cost in the Portal includes them, and the Token Usage record does not.
- **What the program may set**: instructions, voice, speech detection, and function tools that the program runs itself. The router limits a response to 2048 output tokens and the conversation that goes into a response, without the instructions, to 8000 tokens. It refuses, with a clear error, another model, images, remote MCP tools, `prompt`, `tracing`, and `idle_timeout_ms`.
- **Text is kept, sound is not**: a conversation is one Prompt Log under the existing rules, with a Resource Type of its own (Portal: 語音對話). The router stores it under an endpoint name of its own, not `/v1/realtime`, because that name belongs to 語音轉文字（STT） and an endpoint has one Resource Type. Without captions, the person's side holds a short Traditional Chinese stand-in.
- **Usage**: a conversation adds one Token Usage record with its tokens. The usage table of a Class in the Portal also shows the cost of Voice Conversations in US dollars. That table has no Personal API Key calls. A program can read its holder's cost for the Taiwan calendar month. The costs are the router's estimate, and OpenAI's bill is the final one.
- **The usage is stored in the database**: a new table holds one row for each conversation, with the tokens of each kind (sound, text, cached) and the cost. The router takes the tokens that OpenAI reports after each response and multiplies them by the prices in the router's configuration. It updates the row after each report, so a restart does not lose reported usage. A model with no price still works: its tokens are recorded, and the Portal shows that its cost is unknown. When an admin deletes a person's records, the rows lose the person but keep the usage.
- **The router asks for the last usage before it leaves**: when a conversation ends while the model answers, the router first cancels the response, and waits a maximum of 5 seconds for its usage. If the usage does not come, the row is marked as incomplete.
- **The shared OpenAI keys**: a conversation takes its key from the OpenAI key pool, as captions with `vcr-auto` do. There is no new environment variable.
- **A key with no user cannot start a conversation**, because the one-conversation rule and the usage need a person. Its captions do not change.

## Considered Options

- **Connect the program straight to OpenAI by WebRTC, and let the router watch the call on a second connection**: rejected. The trial below found almost no difference in speed. It cannot move to OpenRouter, the program can change the settings of the call before the router can react, and the router sees no usage while the second connection is down.
- **Connect the program straight to OpenAI and do not watch the call**, as ADR 0115 does for GPT-Live: rejected. The router would not see the usage.
- **A monthly limit in US dollars, for each person and for the whole router**: not now. The owner decided to wait until it is needed.
- **An OpenAI key of its own**, as Live has: not now. The owner decided to wait until it is needed. It would keep the cost of conversations apart from the other features.
- **No fixed limit for one conversation**, as for a Live Call: rejected. Every response sends the earlier conversation again, so a long conversation can cost more for each response, and the noise of a classroom can keep a forgotten one going.
- **`gpt-live-transcribe` for captions**: rejected. It shows words while the person speaks, but it costs almost four times as much.

## Trial on 2026-12-24

One computer in Taiwan, synthetic speech, `gpt-realtime-2.1`, and a temporary relay in place of the router. The time is from the end of the speech to the first sound of the answer.

- **Through a relay**: the median was 1.42 seconds (1.30 to 1.88, 16 of 16 answered). With the round trip to the production router, a median of 0.115 seconds, the estimate is 1.53 seconds. The way from the production router to OpenAI was not measured.
- **Straight to OpenAI**: the median was 1.48 seconds (1.32 to 1.96, 14 of 16 answered). In the two others, OpenAI did not detect the end of the speech in time. The cause is not known and can be the test page.
- **The difference**: the path through the router is about 0.05 seconds slower by this estimate. That is less than the usual difference between two answers on the same path.
- **An interrupted response reports its usage**: 3 of 3 times on each path, when the person spoke while the model answered. One more interrupted response, after an answer that did not come, reported 0 tokens.
- **A call that ends while the model answers does not report the usage of that response**: 6 of 6 times, when the straight call was ended with `hangup`. The same case through a relay was not tested.

## Consequences

- With no monthly limit, the cost has no limit in the router. The limits of one conversation (15 minutes, 2048 and 8000 tokens) hold down the cost of each one, but a person can start a new one at once. The last stop is the credit or the spending limit of the shared OpenAI keys. When conversations use it up, the other calls that use these keys fail too. A `vcr-auto` call goes on only if its shelf has a model of another provider. Live has its own key.
- The recorded usage can be too low when a conversation ends while the model answers. The cancel before the end is not tested yet. It is checked with a real key before the merge.
- The sound takes one more hop, through the router in Singapore. The production machine has one shared CPU and 1 GB of memory, and the number of conversations that it can carry is not measured yet. It is measured before the merge, with a whole class that speaks at the same time.
- When a teacher checks a realtime model, a program that uses `vcr-auto` for captions without `intent=transcription` gets a conversation. This is also true for a new sitting that copies a template with a realtime model, and for a Personal API Key whose holder has one in the template.
- When OpenAI changes a price, the owner must change the configuration. Until then the recorded costs use the old price. The recorded tokens stay right.
- When the conversation reaches 8000 tokens, the model forgets its oldest part.
- The voices of students go to OpenAI.
- The one-conversation rule holds only because the router runs as one process.
