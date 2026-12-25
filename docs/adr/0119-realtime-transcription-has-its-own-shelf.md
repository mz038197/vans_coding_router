# Realtime Transcription has its own shelf, and only the address picks the feature

Status: accepted (VC-536). Amended by ADR 0121: a Model ID can be on both transcription shelves, and the start step does not change a document that has `shelves`. Amended by ADR 0123: the Portal offers only OpenAI models for 即時字幕. Amends ADR 0025: File Transcription and Realtime Transcription no longer share a shelf. Amends ADR 0118: Realtime Transcription uses the new shelf. The shelf of a named Model ID no longer picks the feature on `/v1/realtime`. The Prompt Logs of Realtime Transcription belong to 即時字幕.

File Transcription and Realtime Transcription shared the speech-transcription shelf (ADR 0025). A teacher could not see which model gives which feature. `vcr-auto` with `intent=transcription` could also take a model that does not give captions through the router, such as one of OpenRouter. The owner wants one shelf for each feature: the teacher decides the model, and a feature with no model is off.

## Decisions

- **A shelf of its own**: `realtimeTranscriptionShelf` (Portal: 即時字幕) holds the models for Realtime Transcription. The speech-transcription shelf is only for File Transcription. The shipped starter template has no model on the new shelf.
- **Only the address picks the feature**, for `vcr-auto` and for a named Model ID:

  | Address | Feature | Shelf |
  |---------|---------|-------|
  | `/v1/audio/transcriptions` | File Transcription | speech-transcription |
  | `/v1/realtime` with `intent=transcription` | Realtime Transcription | realtime-transcription |
  | `/v1/realtime` | Voice Conversation | realtime |

  The router picks the feature first and then looks at that shelf. There is one exception: with `intent=transcription`, it first refuses a named model that is on the realtime shelf, with a reason of its own. It does not look at the other shelves to guess what the program wants. A call that names a captions model without `intent=transcription` is refused, and the reason in Traditional Chinese tells the program to add it.
- **Only OpenAI gives captions for now**: a teacher can check a model of another provider, and the Portal marks it 目前還不能做即時字幕. `vcr-auto` skips it. The router refuses it, in Traditional Chinese, when a program names it or when `vcr-auto` finds no other model.
- **A Model ID stays on one shelf at most** (ADR 0025). `openai@gpt-transcribe` can give both features, but a teacher must choose one for it. `openai@gpt-live-transcribe` gives captions only.
- **The router moves `openai@gpt-live-transcribe`**: at each start, as long as the migration exists, it moves this model from the speech-transcription shelf to the new shelf, in each Class Session and each Router Model Template. It leaves a document that it cannot read, or cannot store again, as it is. In a document with some damaged parts, it still moves a good entry. If another save changes a document during the move, the newer text stays until the next start. It changes only the shelf of that one entry, so the order of the models stays. It moves no other model. It is safe to run again.
- **Captions inside a Voice Conversation do not change**: they always use `gpt-transcribe` and need no model on the new shelf (ADR 0118). They are a part of the Voice Conversation, and its cost includes them.
- **A Resource Type of its own**: the Prompt Logs of Realtime Transcription (stored endpoint `/v1/realtime`) belong to 即時字幕 and no longer to 語音轉文字（STT）. The type comes from the stored endpoint, so the older logs change too, with no change of data.

## Considered Options

- **Keep one shelf and skip the models that cannot give captions**: rejected. The teacher still could not see or choose the model of each feature.
- **Let the shelf of a named model pick the feature**, as ADR 0118 did: rejected. The address then means different things for different models, and the owner found the rule too complex.
- **Do not move `gpt-live-transcribe`**: rejected. The captions of an existing sitting would stop until the teacher checks the model again. The move takes nothing away, because OpenAI does not accept this model for File Transcription.
- **Move or copy `gpt-transcribe` too**: rejected. A move would stop File Transcription in a sitting that has no other model for it, and a copy would break the rule of one shelf for each Model ID.

## Consequences

- A program that names a captions model without `intent=transcription` stops working with the deploy. Its author must add it to the address. The owner knows this.
- A sitting whose speech-transcription shelf has models, but not `openai@gpt-live-transcribe`, has no Realtime Transcription after the deploy until an OpenAI model is on the new shelf. Captions inside a Voice Conversation still work. The same is true for a Router Model Template.
- As long as the migration exists, a teacher who puts `openai@gpt-live-transcribe` on the speech-transcription shelf finds it on the new shelf after the next start.
