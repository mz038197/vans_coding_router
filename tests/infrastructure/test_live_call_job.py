import asyncio
import logging
from types import SimpleNamespace

from src.infrastructure.jobs.live_call_job import run_live_call_watch


class _Live:
    def __init__(self, failures: int = 0):
        self.failures = failures
        self.rounds = 0
        self.stopped = False

    async def sweep(self) -> None:
        self.rounds += 1
        if self.rounds <= self.failures:
            raise RuntimeError("no database")

    async def shutdown(self) -> None:
        self.stopped = True


def test_the_check_goes_on_after_failures_and_reports_an_outage_once(caplog):
    live = _Live(failures=3)

    async def scenario():
        task = asyncio.create_task(run_live_call_watch(live, interval_sec=0))
        while live.rounds < 6:
            await asyncio.sleep(0)
        task.cancel()

    with caplog.at_level(logging.ERROR, logger="src"):
        asyncio.run(scenario())
    assert [record.getMessage() for record in caplog.records] == ["Live call check failed"]


def test_the_router_runs_the_check_while_it_is_up(tmp_path, monkeypatch):
    config = tmp_path / "router.yaml"
    config.write_text(f'database:\n  path: "{(tmp_path / "router.db").as_posix()}"\n', encoding="utf-8")
    monkeypatch.setenv("VCR_CONFIG", str(config))
    import app
    from src.infrastructure.jobs import live_call_job

    async def nothing():
        return None

    live = _Live()
    monkeypatch.setattr(app, "run_live_call_watch", lambda use_case: live_call_job.run_live_call_watch(use_case, 0))
    container = SimpleNamespace(
        archive_repo=None,
        portal_use_case=None,
        llm_gateway=SimpleNamespace(startup=nothing, shutdown=nothing),
        live_use_case=live,
    )

    async def scenario():
        async with app.application_lifespan(container):
            while live.rounds < 2:
                await asyncio.sleep(0)

    asyncio.run(asyncio.wait_for(scenario(), 10))
    assert live.stopped
