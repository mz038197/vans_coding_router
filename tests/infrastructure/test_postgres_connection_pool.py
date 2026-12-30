"""The Postgres repository takes its connections from one pool (ADR 0127)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import ExitStack

import psycopg
import pytest

from src.infrastructure.config import DatabaseSettings, RouterSettings
from src.infrastructure.repositories.postgres_router_repository import PostgresRouterRepository


@pytest.fixture
def repo(postgres_url: str) -> Iterator[PostgresRouterRepository]:
    made = PostgresRouterRepository(postgres_url, RouterSettings(database=DatabaseSettings(url=postgres_url)))
    yield made
    made.close()


def _backend(conn) -> int:
    return conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]


def _setting(repo: PostgresRouterRepository, key: str) -> str | None:
    with repo._connect() as conn:
        row = conn.execute("SELECT value FROM runtime_settings WHERE key = %s", (key,)).fetchone()
        return row["value"] if row else None


def _store_setting(conn, key: str) -> None:
    conn.execute(
        "INSERT INTO runtime_settings(key, value, updated_at) VALUES (%s, 'stored', '') "
        "ON CONFLICT (key) DO UPDATE SET value = 'stored'",
        (key,),
    )


def test_many_calls_use_the_same_few_connections(repo):
    backends = set()
    for _ in range(50):
        repo.get_runtime_settings()
        with repo._connect() as conn:
            backends.add(_backend(conn))
    assert len(backends) <= 8


def test_a_call_that_ends_well_is_stored(repo):
    with repo._connect() as conn:
        _store_setting(conn, "pool_commit")
    assert _setting(repo, "pool_commit") == "stored"
    with repo._connect() as conn:
        conn.execute("DELETE FROM runtime_settings WHERE key = 'pool_commit'")


def test_a_call_that_fails_stores_nothing_and_its_connection_still_works(repo):
    with pytest.raises(ValueError):
        with repo._connect() as conn:
            _store_setting(conn, "pool_rollback")
            raise ValueError("stop")
    with pytest.raises(psycopg.errors.UndefinedTable):
        with repo._connect() as conn:
            _store_setting(conn, "pool_rollback")
            conn.execute("SELECT * FROM no_such_table")
    assert _setting(repo, "pool_rollback") is None


def test_a_full_pool_gives_an_error_after_five_seconds(repo):
    with ExitStack() as held:
        for _ in range(8):
            held.enter_context(repo._connect())
        started = time.monotonic()
        with pytest.raises(psycopg.OperationalError):
            repo.get_runtime_settings()
        assert 4 <= time.monotonic() - started <= 8
    repo.get_runtime_settings()


def test_a_connection_that_the_server_closed_is_replaced(repo, postgres_url):
    with repo._connect() as first, repo._connect() as second:
        old = [_backend(first), _backend(second)]
    with psycopg.connect(postgres_url, autocommit=True) as server:
        for pid in old:
            server.execute("SELECT pg_terminate_backend(%s, 5000)", (pid,))

    repo.get_runtime_settings()
    with repo._connect() as conn:
        assert _backend(conn) not in old


def test_a_repeated_query_is_not_a_prepared_statement(repo):
    with repo._connect() as conn:
        for _ in range(10):
            conn.execute("SELECT 1")
        assert conn.execute("SELECT count(*) AS n FROM pg_prepared_statements").fetchone()["n"] == 0


def test_close_gives_the_connections_back_to_the_server(postgres_url):
    made = PostgresRouterRepository(postgres_url, RouterSettings(database=DatabaseSettings(url=postgres_url)))
    with made._connect() as conn:
        pid = _backend(conn)
    made.close()
    with psycopg.connect(postgres_url, autocommit=True) as server:
        deadline = time.monotonic() + 5
        while server.execute("SELECT 1 FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone():
            assert time.monotonic() < deadline
            time.sleep(0.05)
