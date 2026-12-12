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
- `POST /v1/audio/speech` (TTS; classroom keys must name a speech-shelf Model ID, e.g. `openai@gpt-4o-mini-tts`)
- `POST /v1/audio/transcriptions` (file STT; classroom keys must name a speech-transcription-shelf Model ID, e.g. `openai@gpt-transcribe`; supports `stream=true`)
- `WS /v1/realtime?model=openai@gpt-live-transcribe` (Realtime transcription proxy; same speech-transcription shelf as file transcription)

`/v1/responses` is stateless in this router. Requests with `previous_response_id` are rejected.

Image generation, Speech, and Speech Transcription for a Classroom API Key follow the Model IDs checked onto that sitting's image, speech, and speech-transcription shelves. None checked means that call is off. `GET /v1/images/models` for a Classroom API Key returns only the checked Image Generation Models. A Personal API Key follows the shelves on its holder's Router Model Template: a non-empty shelf lists `vcr-auto` first, then those Model IDs, and an empty shelf lists nothing and refuses the call. Prompt logging stays a session switch.

## Portal Flow

- Admin emails receive `admin`, `teacher`, and `student` roles.
- Other new users receive `student`.
- Teachers create classes and class sessions.
- A class session runs from a start time to an end time; both are set at creation and stay editable.
- Teachers can patch a session expiry; issued session API keys are updated to the same expiry.
- Usage is recorded after upstream responses and surfaced per class/student/session.

## Production Deployment

**Fly.io + Neon PostgreSQL.** Push to `master` triggers GitHub Actions deploy.

**Checklist:** [`guide/DEPLOYMENT.md`](guide/DEPLOYMENT.md) (Neon, Fly secrets, DNS, OAuth, troubleshooting).

```bash
uv sync --frozen
uv run uvicorn app:app --host 0.0.0.0 --port 8080
```

Note: **local dev defaults to SQLite** (`~/.vans_coding_router/router.db`). When `DATABASE_URL` is set (production on Neon), the app uses **PostgreSQL**. Optional local Postgres verification:

```powershell
docker compose up -d
$env:DATABASE_URL = "postgresql://vcr:vcr@localhost:5432/vans_coding_router"
uv run uvicorn app:app --reload
```
