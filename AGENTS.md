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

- Run all tests: `uv run pytest -q -rs`.
- Run one test file: `uv run pytest -q tests/<path>/test_<name>.py`.
- Run the Postgres tests: set `TEST_DATABASE_URL` to a test database, then run `uv run pytest -q tests/infrastructure/test_postgres_router_repository.py`. Without `TEST_DATABASE_URL`, pytest skips these tests.
- The browser contract tests in `tests/presentation/web/` need Node.js. Without Node.js, pytest skips them.

**Test levels**: each level runs a different set of tests:

- **Ticket branch**: run only the test files that the ticket changed or added. Then run `uv run pytest -q tests/presentation/web` (about 15 seconds). Do not run all tests on a ticket branch.
- **Integration branch**: before you push, run only the test files that relate to the change. Do not run all tests on your machine. The full tests run one time, in the `Tests` workflow of the pull request.
- **Pull request**: the `Tests` workflow is the last check. It has Postgres. No tests run after the merge.

For a full run, write the output to a file: `uv run pytest -q -rs > <scratchpad>/pytest.txt 2>&1`. Then read the file with `tail` and `grep`. Do not run the tests again only to see the result.

The `Tests` workflow (`.github/workflows/tests.yml`) runs all tests on each pull request, and not on master. It starts a Postgres service and installs Node.js. It uses no secrets.

- `tests/groups.py` divides the test files into groups that run at the same time. A new test file goes into a group by itself.
- Each group runs four tests at the same time. A test uses its own temporary folder. A Postgres test uses the `postgres_url` fixture.
- The workflow fails when a test does not run exactly one time, or when pytest skips a test.

The `Fly Deploy` workflow (`.github/workflows/fly-deploy.yml`) starts on each push to master. Before the deploy, `scripts/check_tested.py` makes sure that the pull request of the commit is not from a fork, and that it passed `Tests` with exactly the same files. If not, nothing deploys. Before a merge, update the branch to the latest master and wait until `Tests` passes. See `guide/DEPLOYMENT.md` for the cases that do not deploy.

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
- A merge to master deploys to production without a second test run, and runs the migrations there. Tell the owner about a schema change before the merge.

Portal login, classes, and class sessions do not need upstream API keys. Forwarding chat, image, or speech calls needs `OLLAMA_CLOUD_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY`, and/or `ANTHROPIC_API_KEY`.
