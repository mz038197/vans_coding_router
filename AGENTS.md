# Agent instructions

Read `GLOSSARY.md` before changing domain language. Record durable design decisions in `docs/adr/`.

## Agent skills

The shared skills live in the Home Repo. This repo keeps only its own skills in `.agents/skills/`: `design-system` and `resolving-merge-conflicts`. A copy of `design-system` is also in `.claude/skills/`.

### Issue tracker

Issues and specs live in Jira, in the default project of your `jira init`, used through the `jira` CLI, with the label `vans_coding_router`. Code and pull requests stay on GitHub. Older issues stay in GitHub Issues. When you start or finish a ticket, move its status as in **Ticket lifecycle**. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical labels, each string equal to its role name. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one root `GLOSSARY.md` and `docs/adr/`. See `docs/agents/domain.md`.

## Tests

Run the tests through `uv`. Do not run them with a bare `python` or `pytest` command. On some machines, `python` is a stub and not the project interpreter.

- Run all tests: `uv run pytest -q`.
- Run one test file: `uv run pytest -q tests/<path>/test_<name>.py`.
- Run the Postgres tests: set `TEST_DATABASE_URL` to a test database, then run `uv run pytest -q tests/infrastructure/test_postgres_router_repository.py`. Without `TEST_DATABASE_URL`, pytest skips these tests.
- The browser contract tests in `tests/presentation/web/` need Node.js. Without Node.js, pytest skips them.

**Test levels**: each level runs a different set of tests.

1. **Ticket branch**: run only the test files that the ticket changed or added. Then run `uv run pytest -q tests/presentation/web` (about 15 seconds). Do not run all tests on a ticket branch.
2. **Integration branch**: run all tests one time before you push. Set `TEST_DATABASE_URL` first. On a local machine, one full run takes about 8 minutes.
3. **Pull request**: the `Tests` workflow is the last check. It has Postgres and takes about 2.5 to 3 minutes.

For a full run, write the output to a file: `uv run pytest -q -rs > <scratchpad>/pytest.txt 2>&1`. Then read the file with `tail` and `grep`. Do not run the tests again only to see the result.

The `Tests` workflow (`.github/workflows/tests.yml`) runs `uv run pytest -q -rs` on each pull request and on each push to master. It starts a Postgres service and installs Node.js. It fails when pytest skips a test. It uses no secrets. The `Fly Deploy` workflow (`.github/workflows/fly-deploy.yml`) starts only after `Tests` passes on a push to master. When `Tests` fails, nothing deploys.

## Cursor Cloud specific instructions

The Cloud Agent image provides `uv` and Node.js 22 on `/usr/local/bin`, plus CPython 3.13 for `uv`. Run Python through `uv run`. The system `python3` may remain 3.12.

Boot copies `config/router.example.yaml` to `~/.vans_coding_router/router.yaml` when that file is missing, then serves `uv run uvicorn app:app --host 0.0.0.0 --port 8000` with `VCR_CONFIG` pointed at that file and `PUBLIC_URL=http://127.0.0.1:8000`. It skips startup when `http://127.0.0.1:8000/health` already responds. The process does not use `--reload`; stop the port 8000 listener before starting another one after code changes.

Dev login in the example config accepts only loopback. Open `http://127.0.0.1:8000/portal`. Portal writes require `Origin: http://127.0.0.1:8000`. The example admin email `mz038197@gmail.com` receives admin, teacher, and student.

See **Tests** for the test commands. Day-to-day development uses the SQLite file in `~/.vans_coding_router/` and does not start Docker. A change that touches database or Postgres code must set `TEST_DATABASE_URL` and run every test in `tests/infrastructure/test_postgres_router_repository.py`. Count that change as passing only when every test in that file executes and passes. A skipped test is not a pass.

This image has no Postgres installed. From a clean session:

```bash
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y postgresql-16
sudo pg_ctlcluster 16 main start
sudo -u postgres psql -c "CREATE ROLE vcr LOGIN PASSWORD 'vcr';"
sudo -u postgres psql -c "CREATE DATABASE vans_coding_router OWNER vcr;"
```

`pg_ctlcluster` starts cluster `16/main` on port 5432. Set `TEST_DATABASE_URL=postgresql://vcr:vcr@127.0.0.1:5432/vans_coding_router` before `uv run pytest -q`.

## Startup migrations

Schema migrations run on every start and are not version-tracked. Keep them few:

- Write each migration so it is safe to run on every start: check before you change anything.
- Put a one-line comment on each migration naming its source (commit or ADR) and when it can be deleted.
- A migration can be deleted once production and the owner's local SQLite database have both run it. Move its result into `CREATE TABLE` for SQLite and Postgres, then delete it.
- When you change database code, delete every migration that meets that condition.
- A push to master deploys to production after the `Tests` workflow passes on that commit, and runs the migrations there. Tell the owner about a schema change before you push it.

Portal login, classes, and class sessions do not need upstream API keys. Forwarding chat, image, or speech calls needs `OLLAMA_CLOUD_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY`, and/or `ANTHROPIC_API_KEY`.
