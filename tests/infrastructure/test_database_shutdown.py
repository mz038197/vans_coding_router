"""The router ends its database use in order: first the stores that still run, then the connections (ADR 0127)."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

import app as router_app
from src.application.database_threads import store_in_database_thread, wait_for_stores


class _Gateway:
    async def startup(self) -> None: ...

    async def shutdown(self) -> None: ...


class _Repo:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.started = threading.Event()
        self.may_end = threading.Event()

    def end_interrupted_voice_conversations(self, at) -> int:
        return 0

    def end_interrupted_realtime_translations(self, at) -> int:
        return 0

    def store(self) -> None:
        self.started.set()
        assert self.may_end.wait(10)
        self.events.append("stored")

    def close(self) -> None:
        self.events.append("closed")


@pytest.fixture
def repo():
    made = _Repo()
    yield made
    made.may_end.set()


def _container(repo: _Repo) -> SimpleNamespace:
    return SimpleNamespace(archive_repo=None, portal_use_case=None, llm_gateway=_Gateway(), api_key_repo=repo)


async def _stop_during_a_store(repo: _Repo) -> None:
    async with router_app.application_lifespan(_container(repo)):
        client = asyncio.create_task(store_in_database_thread(repo.store))
        assert await asyncio.to_thread(repo.started.wait, 10)
        client.cancel()
        await asyncio.wait({client})
        asyncio.get_running_loop().call_later(0.1, repo.may_end.set)


def test_the_connections_close_after_the_stores_that_still_run(repo):
    asyncio.run(_stop_during_a_store(repo))
    assert repo.events == ["stored", "closed"]


def test_a_store_that_hangs_does_not_stop_the_shutdown(repo, monkeypatch):
    monkeypatch.setattr(router_app, "STORES_SHUTDOWN_WAIT_SEC", 0.01)

    async def scenario():
        await _stop_during_a_store(repo)
        assert repo.events == ["closed"]
        repo.may_end.set()
        assert await wait_for_stores(10)

    asyncio.run(scenario())


def test_the_connections_close_also_when_the_start_fails(repo):
    class BrokenGateway(_Gateway):
        async def startup(self) -> None:
            raise RuntimeError("no start")

    async def scenario():
        container = _container(repo)
        container.llm_gateway = BrokenGateway()
        async with router_app.application_lifespan(container):
            pass

    with pytest.raises(RuntimeError, match="no start"):
        asyncio.run(scenario())
    assert repo.events == ["closed"]
