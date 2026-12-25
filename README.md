# Vans Coding Router

FastAPI router for Vans Coding classes. Students sign in with Google, redeem a class-session invite code, receive a short-lived `vcr_sk_...` API key, and call OpenAI-compatible cloud providers through `/v1/*`.

The router does not run or manage local Ollama. It forwards OpenAI-compatible requests to configured providers such as Ollama Cloud and OpenRouter.

**Deployment (Fly.io + Neon):** [`guide/DEPLOYMENT.md`](guide/DEPLOYMENT.md)

**Local dev + Portal UI:** [`guide/LOCAL_DEV.md`](guide/LOCAL_DEV.md)

## Quick Start

```powershell
cd D:\Work\Python\vans_coding_router
powershell -ExecutionPolicy Bypass -File scripts\run-local.ps1
```

Open `http://127.0.0.1:8000/portal` (or `http://127.0.0.1:8000/` — root redirects to `/portal`).

Dev login through `POST /auth/google` is available only when Google OAuth is not configured, `DEV_AUTH_ENABLED=true` (or `auth.dev_auth_enabled: true`), and the request host is loopback. Public deployments fail startup unless Google OAuth is configured.

## Configuration

Default config path: `~/.vans_coding_router/router.yaml`

Settings load from YAML first, then environment variables override matching fields. On Fly.io, non-secret config lives in `config/router.prod.yaml` inside the image; secrets go in Fly secrets / `fly.secrets.env`.

| Setting | Secret File (`router.yaml`) | Environment | Effective source |
|---------|----------------------------|-------------|------------------|
| Public URL | `public_url` | `PUBLIC_URL` | Environment |
| Google OAuth | leave empty | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Environment |
| Local dev login | `auth.dev_auth_enabled` | `DEV_AUTH_ENABLED` | Disabled by default; loopback only |
| Session secret | optional | `SESSION_SECRET` | Environment |
| API keys | use `api_key_env` / `api_key_envs` | `OLLAMA_CLOUD_API_KEY`, `OPENROUTER_API_KEY`（第二把 `_2` 選填） | Environment |
| Partner Service credentials (Key Check) | — | `VCR_SERVICE_TOKENS` | Environment. Local dev leaves it unset: the router starts and `POST /internal/key-check` answers 401 (so do `POST /internal/student-check`, `POST /internal/teacher-classes` and `POST /internal/class-session-status`). Production (`FLY_APP_NAME` set) refuses to start without it. See [`guide/DEPLOYMENT.md`](guide/DEPLOYMENT.md) |
| Routing, admin emails, providers | primary source | — | YAML |

After Google login, users land on `{PUBLIC_URL}/portal`. Session cookies are not shared across different hostnames.

Environment overrides:

```bash
VCR_CONFIG=/path/to/router.yaml
PUBLIC_URL=https://ai.vanscoding.com
GOOGLE_CLIENT_ID=xxx.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=xxx
SESSION_SECRET=<strong-random-secret>
DATABASE_URL=<neon-postgres-url>
OLLAMA_CLOUD_API_KEY=xxx
OPENROUTER_API_KEY=xxx
OPENROUTER_API_KEY_2=xxx
OPENAI_API_KEY=xxx
```

Provider routing uses **`provider@upstream_model`** model IDs. The part before `@` is the router provider name (`openrouter`, `ollama_cloud`, …); the part after `@` is forwarded unchanged to that provider.

```yaml
providers:
  ollama_cloud:
    type: openai_compatible
    base_url: "https://ollama.com/v1"
    api_key_env: "OLLAMA_CLOUD_API_KEY"

  openrouter:
    type: openai_compatible
    base_url: "https://openrouter.ai/api/v1"
    api_key_envs:
      - OPENROUTER_API_KEY
      - OPENROUTER_API_KEY_2

  openai:
    type: openai_compatible
    base_url: "https://api.openai.com/v1"
    api_key_env: "OPENAI_API_KEY"
```

Examples:

| Model ID | Routes to | Upstream model |
|----------|-----------|----------------|
| `openrouter@anthropic/claude-sonnet-4` | openrouter | `anthropic/claude-sonnet-4` |
| `openrouter@openai/gpt-oss-120b:free` | openrouter | `openai/gpt-oss-120b:free` |
| `ollama_cloud@qwen3-coder-next` | ollama_cloud | `qwen3-coder-next` |

Bare names such as `qwen3-coder-next` are rejected with **400**. Use `GET /v1/models` to copy prefixed IDs.

[Voice Conversations](#voice-conversations) and [Realtime Translation](#realtime-translation) use the keys of the `openai` provider, so they need no key of their own. Their prices are in the same file, in US dollars:

```yaml
realtime:
  prices: # for 1M tokens
    "openai@gpt-realtime-2.1":
      audio_input: 32.00
      audio_input_cached: 0.40
      audio_output: 64.00
      text_input: 4.00
      text_input_cached: 0.40
      text_output: 24.00
  caption_prices: # for one minute
    "openai@gpt-transcribe": 0.0045
  translation_prices: # for one minute of the sound that a Realtime Translation sends, with silence
    "openai@gpt-realtime-translate": 0.034
    "openai@gpt-realtime-whisper": 0.017 # extra, while the text of the original words is on
```

Change them when OpenAI does. The costs that are stored already do not change. A model without a price works, but its cost is unknown. A price entry that is wrong or not complete stops the start of the router.

## Student BYOK

After redeeming an invite code, students configure their client with:

```bash
OPENAI_BASE_URL=https://ai.vanscoding.com/v1
OPENAI_API_KEY=vcr_sk_xxxxxxxx
```

Use model IDs from `/v1/models` (for example `openrouter@anthropic/claude-sonnet-4`). See [guide/VSCODE_COPILOT_BYOK.md](guide/VSCODE_COPILOT_BYOK.md).

Supported endpoints:

- `GET /v1/models`
- `POST /v1/chat/completions`
- `POST /v1/responses`
- `POST /v1/images` (OpenRouter image generation; model ID e.g. `openrouter@black-forest-labs/flux.2-pro`)
- `GET /v1/images/models`
- `POST /v1/embeddings` (text to vectors; needs a Model ID on the shelf 嵌入, e.g. `openai@text-embedding-3-small`, or `vcr-auto`)
  - `vcr-auto` uses only the first model of the shelf. Vectors of different models cannot be compared, so the router never changes to the second model.
  - When the first model has no quota left, has no usable key or is too busy, you get an error. When all its places are in use, your request waits for a free place.
  - When the teacher puts another model first, make the vectors that you stored again.
- `GET /v1/embeddings/models` (the Model IDs of the shelf 嵌入)
- `POST /v1/audio/speech` (TTS; classroom keys must name a speech-shelf Model ID, e.g. `openai@gpt-4o-mini-tts`)
- `POST /v1/audio/transcriptions` (file STT; classroom keys must name a speech-transcription-shelf Model ID, e.g. `openai@gpt-transcribe`; `stream=true` works only with an OpenAI model: an OpenRouter model returns 400, and `vcr-auto` leaves OpenRouter models out)
  - `gpt-live-transcribe` gives captions only. For a sound file, use another model, such as `openai@gpt-transcribe`.
- `WS /v1/realtime?model=openai@gpt-live-transcribe&intent=transcription` (captions while you speak; needs a Model ID on the shelf 即時字幕, or `vcr-auto`; see "Conversation or captions" in [Voice Conversations](#voice-conversations))
  - You must add `&intent=transcription`, also when you name a captions model. Without it, the address asks for a conversation.
  - The router starts an OpenAI transcription session with the model in the URL. A `session.update` can set the audio format, the language and more, but it cannot change the model.
  - Send audio with `input_audio_buffer.append` (24 kHz mono PCM16 by default). `gpt-live-transcribe` sends text while the audio arrives. Send `input_audio_buffer.commit` at the end of each turn to get the final text.
  - When the router refuses or loses a session, it sends an `error` event with `code` and `message`, and then closes the socket. The close reason is the same `code`.
  - `vcr-auto` takes the first OpenAI model of the shelf 即時字幕 that is available. It skips the models of other providers, because they cannot give captions yet.
- `GET /v1/realtime/transcription/models` (the Model IDs of the shelf 即時字幕, for captions)
- `WS /v1/realtime?model=openai@gpt-realtime-2.1` (talk with a realtime model by sound; needs a realtime-shelf Model ID or `vcr-auto`; see [Voice Conversations](#voice-conversations))
- `GET /v1/realtime/models` (the realtime-shelf Model IDs for Voice Conversations)
- `GET /v1/realtime/usage` (the estimated cost of your Voice Conversations this month)
- `WS /v1/realtime/translations?model=openai@gpt-realtime-translate` (speak one language and hear another one at once; needs a Model ID on the shelf 即時口譯, or `vcr-auto`; see [Realtime Translation](#realtime-translation))
- `GET /v1/realtime/translations/models` (the Model IDs of the shelf 即時口譯)
- `GET /v1/live/models`
- `POST /v1/live/sessions` (start a GPT-Live call over WebRTC; needs a live-shelf Model ID, e.g. `openai@gpt-live-1.2`, or `vcr-auto`; see [Live Calls](#live-calls))
- `POST /v1/live/sessions/{call_id}/heartbeat` (every 15 seconds)
- `POST /v1/live/sessions/{call_id}/close`
- `GET /v1/live/usage` (your minutes this month)

### Voice Conversations

A program talks with a realtime model by sound, through the router. It uses the events of the [OpenAI Realtime API](https://developers.openai.com/api/docs/guides/realtime-conversations) over a WebSocket. The teacher must check a model on the shelf 語音對話（Realtime）. A Personal API Key uses the Router Model Template of its holder.

This program sends one text question, prints the words of the answer and writes its sound to `answer.wav`. Install the package with `pip install "websockets>=14"`, and put your `vcr_sk_...` key into the environment variable `OPENAI_API_KEY`.

```python
import asyncio, base64, json, os, wave
import websockets

URL = "wss://ai.vanscoding.com/v1/realtime?model=vcr-auto"  # Picked Models: a Model ID from GET /v1/realtime/models
HEADERS = {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}


async def main():
    sound = b""
    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        async def send(event):
            await ws.send(json.dumps(event))

        await send({"type": "session.update", "session": {
            "type": "realtime",
            "instructions": "你是親切的導遊，用一句話回答。",
            "audio": {"output": {"voice": "marin"}},
        }})
        await send({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "台南有什麼好吃的？"}],
        }})
        await send({"type": "response.create"})
        async for message in ws:
            event = json.loads(message)
            if event["type"] == "response.output_audio.delta":
                sound += base64.b64decode(event["delta"])
            elif event["type"] == "response.output_audio_transcript.delta":
                print(event["delta"], end="", flush=True)
            elif event["type"] == "error":
                print(event["error"]["code"], event["error"]["message"])
                break
            elif event["type"] == "response.done":
                break
    with wave.open("answer.wav", "wb") as file:  # 24 kHz mono PCM16
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(24000)
        file.writeframes(sound)


asyncio.run(main())
```

To speak in place of the text, send the microphone sound with `input_audio_buffer.append` (base64, 24 kHz mono PCM16 by default). OpenAI detects the end of your speech and answers by itself. When you speak during an answer, OpenAI stops the answer. Your program must then stop its own playback.

OpenAI sends sound faster than real time. Read the events in a task of their own, also while your program plays the sound. The router keeps up to 8 MB (about 2 minutes of sound) for a program that reads slowly. If you read only as fast as you play, connect with `ping_timeout=None`. By default, the `websockets` package ends a connection itself when a pong is 20 seconds late.

A browser WebSocket cannot send an `Authorization` header. The route also accepts the key in the address: `?model=vcr-auto&api_key=<key>`. The key is then a part of the address, so do not share or log that address, and do not write the key into the code of a page. A program that is not a browser can also use the header `x-api-key`.

**Conversation or captions**: `/v1/realtime` does both. Only the address decides which one you get, for `vcr-auto` and for a named Model ID. Then the router looks at the shelf of that feature. When the teacher checked no model there, the feature is off.

| Address | What you get | Shelf |
|---------|--------------|-------|
| `/v1/realtime` | Conversation | 語音對話（Realtime） |
| `/v1/realtime` with `intent=transcription` | Captions | 即時字幕 |
| `/v1/audio/transcriptions` | The text of a sound file | 語音轉文字（STT） |

**An older program that gets captions without `&intent=transcription` does not work any more.** Add it to the address, also when the program names a captions model such as `openai@gpt-live-transcribe`.

Choose the address in this way:

- **Only captions**: add `&intent=transcription`, for example `wss://ai.vanscoding.com/v1/realtime?model=vcr-auto&intent=transcription`. With Picked Models, use a Model ID from `GET /v1/realtime/transcription/models` in place of `vcr-auto`.
- **Only a conversation**: do not add `intent`.
- **A conversation with captions of your words**: do not add `intent`. After the connect, turn on `audio.input.transcription` with a `session.update`, for example `{"type": "session.update", "session": {"type": "realtime", "audio": {"input": {"transcription": {}}}}}`.

The models that the teacher checks do not change what the address means. When no realtime model is checked, an address without `intent` is refused (`voice_conversation_disabled`). It does not give captions.

With `intent=transcription`, the router can refuse the start with one of these codes. The close code is 1008:

| Code | Meaning |
|------|---------|
| `realtime_transcription_disabled` | No model is on the shelf 即時字幕 for this key |
| `realtime_transcription_not_supported` | The model is on the shelf 即時字幕, but it is not an OpenAI model. For `vcr-auto`: the shelf has no OpenAI model |
| `voice_conversation_no_captions` | The model is on the shelf 語音對話（Realtime）, so it cannot give only captions |
| `model_not_allowed` | This key cannot use this model name for captions. A sitting with Automatic Models accepts only `vcr-auto`. A sitting with Picked Models accepts only the Model IDs on the shelf |

Captions also use `invalid_api_key`, `upstream_busy`, `upstream_unavailable`, `upstream_error` and `realtime_proxy_error` from the table of end codes below.

In a conversation, `vcr-auto` takes the first OpenAI model of the realtime shelf that is available.

`GET /v1/realtime/models` answers in the OpenAI list format: `{"object": "list", "data": [{"id": "...", "object": "model"}]}`. With Picked Models it lists the checked Model IDs. With Automatic Models it lists only `vcr-auto`, also when the realtime shelf is empty. A Personal API Key gets `vcr-auto` and then its Model IDs, or an empty list. `GET /v1/realtime/transcription/models` follows the same rules for the shelf 即時字幕. It can also list a model that is not an OpenAI model. The router refuses that model for captions.

**Settings**: `session.update` and `response.create` follow the same rules. `truncation` and `audio.input` are only in `session.update`.

| Field | What the router does |
|-------|----------------------|
| `instructions`, `output_modalities`, `tool_choice`, `parallel_tool_calls`, `audio.output` (`voice`, `format`) | Sends them to OpenAI |
| Only in `session.update`: `audio.input` (`format`, `noise_reduction`, `turn_detection`), `audio.output.speed`, `include` | Sends them to OpenAI |
| Only in `response.create`: `conversation`, `metadata` | Sends them to OpenAI |
| `tools` | Accepts only `function` tools. Your program runs the function and sends the result back as a `function_call_output` item |
| `max_output_tokens` | Keeps a number up to 2048. A larger number, `"inf"` or null becomes 2048 |
| `truncation` | The router asks OpenAI to send at most 8000 tokens of the conversation into an answer. `instructions` and tools do not count. OpenAI should then drop the oldest part first. **In a test on 2026-12-24, OpenAI confirmed this setting but did not apply it**: longer conversations went into the answer in full, also with smaller limits. So do not rely on it to hold down the cost. You can set a smaller `token_limits.post_instructions` and another `retention_ratio`. `"auto"`, `"disabled"` and null become the setting of the router (8000, ratio 0.8) |
| `audio.input.transcription` | Captions of your words. They are off by default and cost extra. An object turns them on, and null turns them off. The model is always `gpt-transcribe`, whatever `model` says. `languages`, `keywords` and `prompt` go to OpenAI. `language` becomes `languages`, and `delay` is dropped |
| `reasoning.effort` | Accepts only `minimal` and `low`. More effort can cost more |
| `model` | Accepts only the model in use, which changes nothing. To use another model, connect again |
| `response.input` | Accepts only an empty list or null. Add text or sound with `conversation.item.create` |
| `prompt`, `tracing`, `turn_detection.idle_timeout_ms` | Refused. Null is accepted |
| Images, remote MCP tools, and each event or field that is not in the router's list | Refused |

When the router refuses an event, it sends an `error` event with `code`, `message`, `param` (the path of the field) and `event_id` (the one of your event). OpenAI does not get any part of that event, and **the conversation goes on**. OpenAI's own `error` events also pass through, and most of them do not end the conversation.

| Code | Meaning |
|------|---------|
| `voice_conversation_setting_refused` | A field, a value or an event is not allowed |
| `voice_conversation_message_unreadable` | The message is binary or is not a JSON object |

**The end**: the router ends a forgotten conversation by itself. A person has one conversation at a time, over all sittings and keys. You can start a new one at once, but it does not know the earlier one. The earlier one ends when OpenAI takes the new one. A new one that is refused changes nothing. The same is true when the router already sees that the new one is over at the time that OpenAI takes it. In all the cases below, the router sends an `error` event with `code` and `message`, and then closes the socket. The close reason is the same `code`.

**The end for a program that reads slowly**: at the end, the router drops the sound that it could not send within 1 second. So the last words of the model can be cut off. The text events still come, and then the reason. Sound that is already on its way comes before them. The router waits up to 2 minutes for your program to read all of it. After that, it drops the connection without a reason. Captions have the same 2 minutes.

A program that is connected but reads nothing gets no reason. The conversation still ends by the rules of 3 minutes, 15 minutes or 8 MB. A program that vanished does not answer the pings of the router. Its connection ends 120 seconds after such a ping, or by the same rules when unread sound still waits.

| Code | Close code | Meaning |
|------|------------|---------|
| `voice_conversation_idle` | 1008 | 3 minutes without activity. Activity is: you start or stop speaking, your program sends `input_audio_buffer.commit`, `conversation.item.create` or `response.create`, or the model answers. Sound without speech is not activity, and neither is one speech that goes on for 3 minutes without a pause |
| `voice_conversation_time_limit` | 1008 | 15 minutes from the start, also during an answer |
| `voice_conversation_replaced` | 1008 | You started a newer conversation, and OpenAI took it |
| `voice_conversation_too_slow` | 1008 | Your program reads too slowly: more than 8 MB of events (about 2 minutes of sound) wait for it. The limit is lower when many programs are slow at the same time |
| `voice_conversation_class_ended` | 1008 | The sitting ended, or its start moved to later |
| `voice_conversation_key_invalid` | 1008 | The key does not work any more |
| `voice_conversation_model_removed` | 1008 | The teacher unchecked the model in use |
| `voice_conversation_check_failed` | 1008 | The router could not check the key and the sitting, three times in a row. Connect again later |
| `invalid_api_key` | 1008 | At the start: the key is wrong or expired, or the sitting has not started |
| `voice_conversation_disabled` | 1008 | At the start: no realtime model is checked for this key |
| `model_not_allowed` | 1008 | At the start: this key cannot use this model name for a conversation. A sitting with Automatic Models accepts only `vcr-auto`. For captions, add `&intent=transcription` to the address. With Automatic Models, use `vcr-auto`. With Picked Models, use a Model ID from the shelf 即時字幕. With a Personal API Key, you can use either |
| `voice_conversation_not_supported` | 1008 | At the start: the model is not an OpenAI model |
| `voice_conversation_no_captions` | 1008 | At the start: `intent=transcription` with a Model ID on the realtime shelf |
| `voice_conversation_user_required` | 1008 | At the start: the key has no holder |
| `upstream_busy` | 1013 | At the start: all connections of the router to OpenAI are in use. Try again later |
| `upstream_unavailable` | 1013 | The router cannot reach OpenAI, or the connection ended |
| `upstream_error` | 1011 | OpenAI refused or ended the conversation. `message` gives the reason |
| `realtime_proxy_error` | 1011 | An error in the router |

The router checks the key and the shelf every 15 seconds. It does not do this for captions.

**Usage**: there is no monthly limit. `GET /v1/realtime/usage` gives the cost of your conversations in this month (Taiwan time), over all your sittings and keys. A conversation belongs to the month of its start.

| Field | Meaning |
|-------|---------|
| `month` | The month, such as `2026-12` |
| `estimated_cost_usd` | The estimate in US dollars, with captions. It is null when the only costs are unknown |
| `has_unknown_cost` | `true`: a model or its captions have no price in the router, so the estimate leaves a part out |
| `has_incomplete_usage` | `true`: the usage of an answer or a caption is missing, or the router cannot be sure that it is complete. The real cost can be higher |

The bill of OpenAI is the final one. The router stores no sound. It stores the text of both sides as a Prompt Log when the sitting has Prompt Logs on, and always for a Personal API Key. Without captions, your spoken words are not in it.

### Realtime Translation

A person speaks one language and hears another one at once, through the router. The Portal calls it 即時口譯. A program uses the events of [OpenAI Realtime Translation](https://developers.openai.com/api/docs/guides/realtime-translation) over a WebSocket. The teacher must check a model on the shelf 即時口譯. A Personal API Key uses the Router Model Template of its holder.

This program translates what the microphone hears, plays the translated sound and prints the translated text. Install the packages with `pip install "websockets>=14" sounddevice`, and put your `vcr_sk_...` key into the environment variable `OPENAI_API_KEY`. Use headphones, so that the microphone does not hear the translation. Press Ctrl+C to stop.

```python
import asyncio, base64, json, os, signal
import sounddevice, websockets

URL = "wss://ai.vanscoding.com/v1/realtime/translations?model=vcr-auto"  # Picked Models: a Model ID from GET /v1/realtime/translations/models
HEADERS = {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}
LANGUAGE = "en"  # The language that you want to hear
SOUND = {"samplerate": 24000, "channels": 1, "dtype": "int16"}


async def main():
    loop = asyncio.get_running_loop()
    spoken, translated, stopped = asyncio.Queue(), asyncio.Queue(), asyncio.Event()
    signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(stopped.set))

    def heard(sound, *_):  # The microphone calls it 5 times a second, also when nobody speaks
        loop.call_soon_threadsafe(spoken.put_nowait, bytes(sound))

    async with websockets.connect(URL, additional_headers=HEADERS, max_size=None) as ws:
        async def send(event):
            await ws.send(json.dumps(event))

        async def speak():
            try:
                await send({"type": "session.update", "session": {"audio": {"output": {"language": LANGUAGE}}}})
                while not stopped.is_set():
                    sound = base64.b64encode(await spoken.get()).decode()
                    await send({"type": "session.input_audio_buffer.append", "audio": sound})
                await send({"type": "session.close"})  # OpenAI still sends the last translation
            except websockets.ConnectionClosed:
                pass  # The loop below prints the reason

        async def play():
            while (sound := await translated.get()) is not None:
                await asyncio.to_thread(speaker.write, sound)

        with (
            sounddevice.RawInputStream(**SOUND, blocksize=4800, callback=heard),
            sounddevice.RawOutputStream(**SOUND) as speaker,
        ):
            speaking, playing = asyncio.create_task(speak()), asyncio.create_task(play())
            try:
                async for message in ws:
                    event = json.loads(message)
                    if event["type"] == "session.output_audio.delta":
                        translated.put_nowait(base64.b64decode(event["delta"]))
                    elif event["type"] == "session.output_transcript.delta":
                        print(event["delta"], end="", flush=True)
                    elif event["type"] == "error":  # The translation goes on, or the router closes the connection
                        print("\n" + event["error"]["message"])
            except websockets.ConnectionClosed as closed:
                print("\nThe connection ended:", closed)
            translated.put_nowait(None)
            await playing  # Play the sound that still waits
            await speaking


asyncio.run(main())
```

Send sound all the time, also silence. When a program sends nothing in a pause, OpenAI joins the sound before and after it. Read the events in a task of their own, also while your program plays the sound.

The key can also be in the address (`&api_key=<key>`) or in the header `x-api-key`, as for a [Voice Conversation](#voice-conversations). Do not share or log an address that has a key in it.

**Models**: this address gives only a translation, and no other address gives one. `vcr-auto` takes the first OpenAI model of the shelf 即時口譯 that is available. `GET /v1/realtime/translations/models` follows the same rules as `GET /v1/realtime/models`, for the shelf 即時口譯. It can also list a model that is not an OpenAI model. The router refuses that model.

**What your program can send**: only these three events, each with an optional `event_id`.

| Event | What it does |
|-------|--------------|
| `session.input_audio_buffer.append` | Sends sound in `audio`: base64 of 24 kHz mono PCM16 (little-endian). 1 second is 48,000 bytes before base64. The format cannot change. The base64 must be strict: the standard alphabet with its `=` at the end, no line breaks and no `data:` prefix |
| `session.update` | Changes the settings in the next table, at any time. A field that is not in the event keeps its value |
| `session.close` | Ends the translation |

| Field of `session.update` | What the router does |
|---------------------------|----------------------|
| `session.audio.output.language` | The language of the translation. **It is English (`en`) when you set nothing.** The router does not check the code, such as `ja`, `ko` or `zh`. When OpenAI refuses it, you get the `error` event of OpenAI |
| `session.audio.input.transcription` | The text of the original words. It is off by default and costs extra. An object turns it on, and null turns it off. The model is always `gpt-realtime-whisper`: use `{}` or name that model |
| `session.audio.input.noise_reduction` | Less noise. Use `{"type": "near_field"}` for a headset and `{"type": "far_field"}` for a laptop or a room microphone. `strength` is optional, from 0 to 1. Null turns it off |

For example, this event changes the language to Japanese, and turns on the original words and the noise reduction:

```json
{"type": "session.update", "session": {"audio": {
  "input": {"transcription": {}, "noise_reduction": {"type": "near_field"}},
  "output": {"language": "ja"}
}}}
```

**What your program gets**: the events of OpenAI.

| Event | Meaning |
|-------|---------|
| `session.output_audio.delta` | Translated sound in `delta`: base64 of 24 kHz mono PCM16 |
| `session.output_transcript.delta` | Translated text in `delta`. Put the parts together without spaces |
| `session.input_transcript.delta` | The original words in `delta`, only when you turned them on |
| `session.created`, `session.updated` | The settings now |
| `session.closed` | The translation ended, and nothing comes after it |
| `error` | A refused event or setting, or the reason of the end |

When the router refuses an event, it sends an `error` event with `code`, `message`, `param` (the path of the field) and `event_id` (the one of your event). OpenAI does not get any part of that event, and **the translation goes on**. OpenAI's own `error` events also pass through, and most of them do not end the translation.

| Code | Meaning |
|------|---------|
| `realtime_translation_setting_refused` | A field, a value or an event is not allowed, or `audio` is not strict base64 |
| `realtime_translation_message_unreadable` | The message is binary or is not a JSON object |

**Limits**:

- You cannot choose the voice. It follows the voice of the speaker.
- When you speak the target language, there can be no translation. In a test on 2026-12-25, English into English gave no text, and only silence. After 3 minutes without translated text, the translation ends.
- The router does not convert Chinese text. A translation into Chinese (`zh`) can be in simplified or in traditional characters, as OpenAI sends it. In a test on 2026-12-25 it was simplified. OpenAI refuses `zh-TW` and `zh-Hant`.
- One translation has one target language. Two people who speak two languages cannot use one translation for both directions.

**The end**: a translation ends by itself at the first of these limits. You can connect again at once.

- 15 minutes on the clock.
- 15 minutes of sound that you sent, with silence. A program that sends a recording faster than a person speaks gets there sooner.
- 3 minutes without new translated text. Sound that you send does not count as use.

A person has one translation at a time, over all sittings and keys. The earlier one ends when OpenAI takes the new one. A new one that is refused changes nothing. The same is true when the router already sees that the new one is over at the time that OpenAI takes it. A translation and a Voice Conversation do not end each other.

To end a translation and get its last part, send `session.close` and read until `session.closed`. The router then closes the socket with the code 1000. A program that closes the socket itself does not get the last part.

In all the cases below, the router sends an `error` event with `code` and `message`, and then closes the socket. The close reason is the same `code`. When the router ends a translation, the reason comes at once. The last translated text is then only in the Prompt Log.

| Code | Close code | Meaning |
|------|------------|---------|
| `realtime_translation_idle` | 1008 | 3 minutes without new translated text |
| `realtime_translation_time_limit` | 1008 | 15 minutes from the start |
| `realtime_translation_sound_limit` | 1008 | 15 minutes of sound, with silence |
| `realtime_translation_replaced` | 1008 | You started a newer translation, and OpenAI took it |
| `realtime_translation_too_slow` | 1008 | Your program reads too slowly: more than 8 MB of events (about 2 minutes of sound) wait for it. The limit is lower when many programs are slow at the same time |
| `realtime_translation_class_ended` | 1008 | The sitting ended, or its start moved to later |
| `realtime_translation_key_invalid` | 1008 | The key does not work any more |
| `realtime_translation_model_removed` | 1008 | The teacher unchecked the model in use |
| `realtime_translation_check_failed` | 1008 | The router could not check the key and the sitting, three times in a row. Connect again later |
| `invalid_api_key` | 1008 | At the start: the key is wrong or expired, or the sitting has not started |
| `realtime_translation_disabled` | 1008 | At the start: no model is on the shelf 即時口譯 for this key |
| `model_not_allowed` | 1008 | At the start: this key cannot use this model name for a translation. A sitting with Automatic Models accepts only `vcr-auto`. A sitting with Picked Models accepts only the Model IDs on the shelf. A Personal API Key accepts `vcr-auto` and the Model IDs on the shelf |
| `realtime_translation_not_supported` | 1008 | At the start: the model is not an OpenAI model. For `vcr-auto`: the shelf has no OpenAI model |
| `realtime_translation_user_required` | 1008 | At the start: the key has no holder |
| `invalid_model_id` | 1008 | At the start: the configuration of the router has no provider `openai` |
| `upstream_busy` | 1013 | At the start: all connections of the router to OpenAI are in use. Try again later |
| `upstream_unavailable` | 1013 | The router cannot reach OpenAI, or the connection ended |
| `upstream_error` | 1011 | OpenAI refused or ended the translation. `message` gives the reason |
| `realtime_proxy_error` | 1011 | An error in the router |

The router checks the key and the shelf every 15 seconds. A program that reads slowly at the end follows the rules of a Voice Conversation: the router can drop sound, and waits up to 2 minutes for the program to read the rest.

**Usage**: there is no monthly limit. The router estimates the cost from the length of the sound that it sends to OpenAI, with silence, and the [price for one minute](#configuration). The usage table of a class in the Portal has a column 即時口譯 with the minutes and the estimated cost in US dollars. `GET /v1/realtime/usage` does not include translations. The text of the original words costs extra: US$0.017 for one minute of sound. The estimate includes this cost for the sound that the router sends while that text is on. The bill of OpenAI is the final one.

The router stores no sound. It stores the translated text as a Prompt Log when the sitting has Prompt Logs on, and always for a Personal API Key. The original words are in it only when you turned them on.

### Live Calls

1. Send `POST /v1/live/sessions` with `model` and `sdp` (a WebRTC offer). The offer must have audio and may have video. The optional fields are `instructions`, `voice` and `input`. `input` holds only earlier text messages, in the OpenAI `message` format. The router refuses every other field.
2. Use the `sdp` of the reply as the WebRTC answer. The reply also has `call_id`, `model`, `can_send_video`, `heartbeat_interval_seconds` and `remaining_seconds`.
3. Send the heartbeat every 15 seconds. The router ends a call after 45 seconds without one.
4. Send `POST /v1/live/sessions/{call_id}/close` to end the call. Use this and not only the `session.close` event, so that the router can read the official seconds.

A person has one call at a time: a new call ends the old one. A person can start 5 calls a minute. A month (Taiwan time) has a limit for each person and one for the whole site, in converted minutes. A minute of a call that can send video counts as 1.4 converted minutes.

| Code | Status | Meaning |
|------|--------|---------|
| `live_disabled` | 403 | No Live model is checked for this key |
| `live_user_required` | 403 | The key has no holder |
| `live_not_supported` | 400 | The model is not an OpenAI model |
| `invalid_live_request` | 400 | A field is wrong, too long or not accepted, or the offer has no audio |
| `live_request_too_large` | 413 | The request is larger than 512 KB |
| `live_call_not_found` | 404 | The call is not yours or does not exist |
| `live_call_ended` | 409 | The call has ended |
| `live_rate_limited` | 429 | Too many starts in one minute |
| `live_user_monthly_limit` | 429 | Your monthly minutes are used |
| `live_site_monthly_limit` | 429 | The monthly minutes of the site are used |
| `live_unavailable` | 503 | The Live key or a monthly limit is not set |

The audio and video go straight from the caller to OpenAI, not through the router. The router does not store audio, video, transcripts, `instructions`, `input` or SDP. By default, OpenAI keeps abuse-monitoring logs for up to 30 days.

`/v1/responses` is stateless in this router. Requests with `previous_response_id` are rejected.

Image generation, Speech, File Transcription, and captions for a Classroom API Key follow the Model IDs checked onto that sitting's image, speech, speech-transcription, and realtime-transcription (即時字幕) shelves. None checked means that call is off. `GET /v1/images/models` for a Classroom API Key returns only the checked Image Generation Models. A Personal API Key follows the shelves on its holder's Router Model Template: a non-empty shelf lists `vcr-auto` first, then those Model IDs, and an empty shelf lists nothing and refuses the call. Prompt logging stays a session switch.

## Portal Flow

- Admin emails receive `admin`, `teacher`, and `student` roles.
- Other new users receive `student`.
- Teachers create classes and class sessions.
- Teachers set the models of a class session on the page 課堂模型設定. The page has one part for each feature, such as 文字對話, 生圖 and 語音轉文字.
  - A model can be on several features. Each feature has its own order, and `vcr-auto` uses the order of that feature. For 文字對話, it can first choose a difficulty, and then use the order in that difficulty.
  - 學生怎麼用模型 has two choices. 自動選 (Automatic Models) accepts only `vcr-auto`. 學生自己選 (Picked Models) accepts only the Model IDs of the feature.
  - 預設模型設定 opens the same page for the Router Model Template. A new class session gets a copy of it, and the Personal API Key of the teacher uses it.
- A class session runs from a start time to an end time; both are set at creation and stay editable.
- Teachers can patch a session expiry; issued session API keys are updated to the same expiry.
- Usage is recorded after upstream responses and surfaced per class/student/session.

## Production Deployment

**Fly.io + Neon PostgreSQL.** Push to `master` triggers GitHub Actions deploy.

**Checklist:** [`guide/DEPLOYMENT.md`](guide/DEPLOYMENT.md) (Neon, Fly secrets, DNS, OAuth, troubleshooting).

```bash
uv sync --frozen
uv run uvicorn app:app --host 0.0.0.0 --port 8080 --ws src.presentation.fastapi.websocket_protocol:PatientWebSocketProtocol --ws-ping-timeout 120
```

Note: **local dev defaults to SQLite** (`~/.vans_coding_router/router.db`). When `DATABASE_URL` is set (production on Neon), the app uses **PostgreSQL**. Optional local Postgres verification:

```powershell
docker compose up -d
$env:DATABASE_URL = "postgresql://vcr:vcr@localhost:5432/vans_coding_router"
uv run uvicorn app:app --reload --ws src.presentation.fastapi.websocket_protocol:PatientWebSocketProtocol --ws-ping-timeout 120
```
