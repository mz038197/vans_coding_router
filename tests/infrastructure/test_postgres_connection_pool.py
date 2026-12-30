"""The Postgres repository takes its connections from one pool (ADR 0127)."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from urllib.parse import urlsplit, urlunsplit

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


class _Line:
    """A line to the server that the test can cut. While it is cut, each new connection ends at once."""

    def __init__(self, server: tuple[str, int]) -> None:
        self._server = server
        self._open: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.is_cut = False
        threading.Thread(target=self._serve, daemon=True).start()

    def cut(self) -> None:
        self.is_cut = True
        for end in self._open:
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # It ended already.
            end.close()
        self._open.clear()

    def close(self) -> None:
        self.cut()
        self._listener.close()

    def _serve(self) -> None:
        while True:
            try:
                near, _ = self._listener.accept()
            except OSError:
                return
            if self.is_cut:
                near.close()
                continue
            far = socket.create_connection(self._server)
            self._open += [near, far]
            for source, target in ((near, far), (far, near)):
                threading.Thread(target=self._copy, args=(source, target), daemon=True).start()

    @staticmethod
    def _copy(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                target.sendall(data)
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass  # The line was cut.


def test_calls_work_as_soon_as_the_server_is_back(postgres_url, monkeypatch):
    # The pool doubles its waits between its attempts to connect. This gives it at once the long wait of a long outage.
    monkeypatch.setattr("psycopg_pool.base.AttemptWithBackoff.INITIAL_DELAY", 30.0)
    parts = urlsplit(postgres_url)
    line = _Line((parts.hostname, parts.port or 5432))
    url = urlunsplit(parts._replace(netloc=f"{parts.username}:{parts.password}@127.0.0.1:{line.port}"))
    made = PostgresRouterRepository(url, RouterSettings(database=DatabaseSettings(url=url)))
    try:
        line.cut()
        cut_at = time.monotonic()
        # Three calls find both broken connections and an empty pool, so every way to connect again has started.
        with ThreadPoolExecutor() as callers:
            calls = [callers.submit(made.get_runtime_settings) for _ in range(3)]
        assert all(isinstance(call.exception(), psycopg.OperationalError) for call in calls)
        time.sleep(max(0.0, 7 - (time.monotonic() - cut_at)))
        line.is_cut = False
        made.get_runtime_settings()
    finally:
        made.close()
        line.close()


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


def test_a_call_works_at_once_when_the_server_closed_a_full_pool(repo, postgres_url):
    with ExitStack() as held:
        old = [_backend(held.enter_context(repo._connect())) for _ in range(8)]
    with psycopg.connect(postgres_url, autocommit=True) as server:
        for pid in old:
            server.execute("SELECT pg_terminate_backend(%s, 5000)", (pid,))

    started = time.monotonic()
    repo.get_runtime_settings()
    assert time.monotonic() - started < 2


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
