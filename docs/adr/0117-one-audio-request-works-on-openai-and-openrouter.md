# One audio request works on OpenAI and OpenRouter

Status: proposed (VC-510). Narrows ADR 0027 (ADR 0115 repeats that rule) for Speech and File Transcription: the router can remove or refuse a parameter that a checked model cannot use, before the provider sees it. Narrows ADR 0037: on these two calls, the vcr-auto walk keeps document order but leaves out some models. Narrows ADR 0033: a Speech stream sends HTTP 200 only after the first sound, or after the provider ends a successful reply that has no sound.

A Speech call and a File Transcription call use the OpenAI parameter names for every provider. The router changes the request into the format of the provider that receives it. OpenAI and OpenRouter differ in their default sound format, in the names of the word and language hints, and in what they do with a parameter that a model cannot use. Without this decision, a student program that works on one provider can fail on the other, or lose a parameter with no message.

This is the provider translation that ADR 0105 keeps in the router. It adds no client format.

## The decision

### What a model supports

- The router reads the Audio Capability List from two public OpenRouter lists: `/api/v1/audio/speech/models` and `/api/v1/audio/transcriptions/models`. `/api/v1/models` does not give these facts for audio models.
- The router keeps the list in process memory and refreshes it every 30 minutes, as it does for the Upstream Model Catalog (ADR 0031). The two are separate: calls read the Audio Capability List, and calls do not read the Upstream Model Catalog.
- When the list has no entry for a model, or was never fetched, the router does not remove or refuse a parameter because of the list. It forwards the request, and the provider decides.
- OpenAI has no such list. The router has no table of OpenAI models. OpenAI stops its Speech models on 2027-01-06.

### Speech

- When a request has no `response_format`, the router sends the first format that the model supports, in this order: `mp3`, `wav`, `pcm`. For OpenAI, it sends `mp3`. It also sends `mp3` when the list has no entry for the model, or when the entry names none of these three formats.
- The `Content-Type` of the reply follows the format that the router sent.
- The router does not convert sound. A model that has only `pcm` returns `audio/pcm`.
- The router waits for the first bytes of sound before it sends HTTP 200. A successful reply that has no sound is still an empty 200. A failure before the first sound has the same status code and OpenAI error body as a call that is not a stream. Thus an upstream 401 or 403 is a 502. A failure after the sound started stays in the body, as before.

### File Transcription

- Every value of a repeated text field reaches the provider, unless a rule below changes it. The router reads `model` and `stream` itself, so only the last value of each counts.
- For OpenRouter, `keywords` becomes `keyterms[]`, one field for each word, and one `languages` value becomes `language`. The names with and without `[]` are both accepted.
- For OpenRouter, more than one `languages` value sends no `language`. The model then finds the language itself. The reply names `languages` as an unused parameter, in the header described below.
- For OpenRouter, a language code with a region loses the region: `zh-tw` becomes `zh`. When `language` is repeated, only the last value is sent. The router does not convert between Traditional and Simplified Chinese.
- For OpenRouter, a request with both `language` and `languages` is a 400. With `vcr-auto`, this 400 comes before the walk when the shelf has an OpenRouter model, also one that the walk leaves out. It thus does not depend on which model is free. For OpenAI, the fields are forwarded as sent.

### A parameter that the model cannot use

For `speed`, `instructions`, `keywords` and `response_format`, a model cannot use a parameter when the Audio Capability List has an entry for the model, and the entry does not include the parameter or the value. For `stream`, the router treats every OpenRouter model as unable to use it in File Transcription, because that endpoint documents no such parameter.

- **`speed`, `instructions` and `keywords` are removed.** They only tune the result. The router sends the request without them, and the call is not an error. A `speed` outside the range of the model is also removed.
- **The reply names each removed parameter** in one response header: `X-VCR-Unused-Parameters: speed, instructions`. A Coding Agent can read there why a parameter had no effect. The body does not change. When there is no parameter to name, the reply does not have the header. A `speed` of 1 changes nothing, so the header does not name it. The header also names `languages` when more than one value was not sent to OpenRouter. It does not name `languages` when one value became `language`.
- **A `response_format` that the request names is refused,** because it decides the form of the result. The refusal is a 400 in the shape of ADR 0098, before any upstream call. The message is one short Traditional Chinese sentence, and `param` names the parameter.
- **A `stream` that asks for streamed output is refused in the same way** for File Transcription on OpenRouter. The router accepts `stream=false`.
- The list has no data on `prompt`. The router forwards it, and some models ignore it.
- The router does not check the number of words. That is left to the provider.

### vcr-auto

- `vcr-auto` leaves out a model only because of a `response_format` that the request names, or because a File Transcription request asks for streamed output. The other models keep their order and the walk rules.
- When this leaves no model, the call is a 400. It names the parameter that the first model cannot use.
- `speed`, `instructions`, `keywords` and more than one `languages` value leave out no model. The router does not send them to a model that cannot use them, and the header is about the model that answered.
- A missing `response_format` leaves out no model. For Speech, the router chooses the format for each model. For File Transcription, the router sends no format, and the provider uses its default.

## Considered Options

- **A table of models in the code**: rejected. Each new model would need a deploy.
- **Leave every refusal to the provider**: rejected. OpenRouter says that some providers ignore an unsupported `speed`. The student would not know that it had no effect.
- **Refuse `speed`, `instructions` and `keywords` too**: rejected. This was the first design. Vans changed it on 2026-12-23. The sound or the text is still useful without them.
- **Let vcr-auto look for a model that can use them**: rejected. The call could go to a later, more expensive model only for a small change of the result.
- **Name the removed parameters in the body**: rejected. The body of a Speech reply is normally the sound, so it has no place for names. The header is the same for both calls.
- **Refuse more than one language for OpenRouter**: rejected. The same request would work on OpenAI and fail on OpenRouter.
- **Send only the first language**: rejected. A recording in the second language could be heard as the first.
- **Let vcr-auto return the refusal of the first model**: rejected. The first model can be busy, so the same request would sometimes work and sometimes fail.
- **Wrap a finished OpenRouter transcript as a stream**: rejected. The text would not arrive step by step, which is the purpose of `stream`.

## Consequences

- An OpenRouter Speech call with no `response_format` and no `timestamp_granularities` got `pcm`. It now gets the first of `mp3`, `wav` and `pcm` that the model supports, or `mp3` when the model has no entry or its entry names none of them. A model that has only `pcm` still returns `pcm`.
- OpenRouter says that a missing `speed` entry does not always mean that the model ignores `speed`. The router can remove a `speed` that the model would use.
- vcr-auto can use a later, more expensive model when a request names a `response_format`, or when a File Transcription request asks for streamed output.
- A program that does not read the header does not know that a parameter was removed. VCStage does not pass the header to the page.
- Voice names still differ between models. A model that vcr-auto moves to can refuse the voice.
- The request to OpenRouter does not say Traditional Chinese when the student sends `zh-tw`. The transcript can be in Simplified Chinese.
