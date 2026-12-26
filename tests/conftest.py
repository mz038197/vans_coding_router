import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from typing import Iterator
from urllib.parse import urlsplit, urlunsplit
import uuid

import psycopg
from psycopg import sql
import pytest

# `import app` opens the database of the config, so this must run before any import of the router.
# The tests use an empty temporary home folder: not the router files of this computer, nor its database.
# Windows finds the home folder with USERPROFILE, the other systems with HOME.
_temporary_home = tempfile.TemporaryDirectory(prefix="vcr-tests-", ignore_cleanup_errors=True)
os.environ["HOME"] = os.environ["USERPROFILE"] = _temporary_home.name
for _name in ("VCR_CONFIG", "DATABASE_URL"):
    os.environ.pop(_name, None)

# A test throws its database away, so it does not have to survive a power failure. Without this, most of the
# time of the tests is SQLite that waits for the disk. Locks, transactions and rollbacks stay the same.
_sqlite_connect = sqlite3.connect


def _connect_without_disk_waits(*args, **kwargs):
    connection = _sqlite_connect(*args, **kwargs)
    connection.execute("PRAGMA synchronous = OFF").close()
    connection.execute("PRAGMA journal_mode = MEMORY").close()
    return connection


sqlite3.connect = _connect_without_disk_waits

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from fakes import FakeApiKeyRepository, FakeLLMGateway, FakeRequestLogger
from src.domain.entities.chat import ChatCompletionRequest, ChatMessage


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """The address of the test database. Tests that run at the same time each have a database of their own.

    A test empties the database after itself, so the tests of one process of pytest-xdist can use the same
    database. The random part of the name keeps two test runs apart that use the same server.
    """
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    if not os.getenv("PYTEST_XDIST_WORKER"):
        yield url
        return
    parts = urlsplit(url)
    name = f"{parts.path.lstrip('/')}_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    yield urlunsplit(parts._replace(path=f"/{name}"))
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def fake_repo() -> FakeApiKeyRepository:
    return FakeApiKeyRepository(
        config_data={
            "TeacherA": {
                "api_keys": [
                    {"name": "ClassA", "key": "valid-key", "enabled": True},
                    {"name": "ClassB", "key": "disabled-key", "enabled": False},
                ]
            }
        },
        force_enabled=True,
    )


@pytest.fixture
def fake_logger() -> FakeRequestLogger:
    return FakeRequestLogger()


@pytest.fixture
def fake_gateway() -> FakeLLMGateway:
    return FakeLLMGateway()


@pytest.fixture
def sample_chat_request() -> ChatCompletionRequest:
    return ChatCompletionRequest(
        model="fake-model",
        messages=[ChatMessage(role="user", content="hello")],
        stream=False,
        extra={"temperature": 0.7, "max_tokens": 16},
    )
