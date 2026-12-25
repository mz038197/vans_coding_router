"""The tests must not touch the router files or the database of the computer that runs them."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# This file imports `app`, and that import opens the database of the config.
TEST_FILE_THAT_IMPORTS_THE_APP = "tests/presentation/fastapi/test_app_root.py"


def _files(folder: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
    }


@pytest.fixture
def computer(tmp_path) -> Path:
    """A stand-in for a developer computer. A test run that reads one of its configs makes a new database in it."""
    router_folder = tmp_path / "home" / ".vans_coding_router"
    router_folder.mkdir(parents=True)
    (router_folder / "router.db").write_bytes(b"")
    for config, database in (
        (router_folder / "router.yaml", tmp_path / "from-home-config.db"),
        (tmp_path / "other.yaml", tmp_path / "from-vcr-config.db"),
    ):
        config.write_text(f'database:\n  path: "{database.as_posix()}"\n', encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("variable", [None, "VCR_CONFIG", "DATABASE_URL"])
def test_a_test_run_does_not_touch_the_files_or_the_database_of_the_computer(computer, variable):
    environment = {name: value for name, value in os.environ.items() if name not in ("VCR_CONFIG", "DATABASE_URL")}
    environment["HOME"] = environment["USERPROFILE"] = str(computer / "home")
    if variable == "VCR_CONFIG":
        environment[variable] = str(computer / "other.yaml")
    if variable == "DATABASE_URL":
        # Nothing listens on port 1: a run that uses this address fails.
        environment[variable] = "postgresql://nobody@127.0.0.1:1/real?connect_timeout=2"
    before = _files(computer)

    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", TEST_FILE_THAT_IMPORTS_THE_APP],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert _files(computer) == before
    assert run.returncode == 0, run.stdout + run.stderr
