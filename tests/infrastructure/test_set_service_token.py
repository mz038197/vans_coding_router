"""`scripts/set_service_token.py`: register one Partner Service's credential in `VCR_SERVICE_TOKENS`.

Every hash and credential here is a made-up test value.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from src.infrastructure.auth.set_service_token import merge_service_token, set_service_token

OLD_ROAD = "a" * 64
OLD_MCP = "b" * 64
NEW_ROAD = "c" * 64


def test_merge_replaces_the_old_hash_of_the_same_service_and_keeps_the_others():
    current = {OLD_ROAD: "road-test", OLD_MCP: "vans-mcp-server"}

    merged = merge_service_token(current, "road-test", NEW_ROAD)

    assert merged == {NEW_ROAD: "road-test", OLD_MCP: "vans-mcp-server"}


def test_merge_adds_a_service_that_is_not_in_the_map_yet():
    merged = merge_service_token({OLD_MCP: "vans-mcp-server"}, "road-test", NEW_ROAD)

    assert merged == {OLD_MCP: "vans-mcp-server", NEW_ROAD: "road-test"}


def test_merge_with_keep_old_keeps_the_old_hash_for_a_rotation():
    current = {OLD_ROAD: "road-test", OLD_MCP: "vans-mcp-server"}

    merged = merge_service_token(current, "road-test", NEW_ROAD, keep_old=True)

    assert merged == {OLD_ROAD: "road-test", OLD_MCP: "vans-mcp-server", NEW_ROAD: "road-test"}


def test_merge_refuses_a_credential_that_already_names_another_service():
    with pytest.raises(ValueError, match="vans-mcp-server"):
        merge_service_token({OLD_MCP: "vans-mcp-server"}, "road-test", OLD_MCP)


CREDENTIAL = "test-credential-not-a-real-one"
CREDENTIAL_HASH = hashlib.sha256(CREDENTIAL.encode()).hexdigest()


class FakeFly:
    """The router app on Fly, and its Key Check, as the script sees them."""

    def __init__(self, tokens: dict[str, str], *, read_exit_code: int = 0, read_stdout: str | None = None):
        self.read_exit_code = read_exit_code
        self.read_stdout = json.dumps(tokens) + "\n" if read_stdout is None else read_stdout
        self.imported: list[str] = []
        self.key_check_status = 400
        self.keeps_writes = True

    def read_tokens(self) -> tuple[int, str]:
        return self.read_exit_code, self.read_stdout

    def import_tokens(self, raw: str) -> int:
        self.imported.append(raw)
        if self.keeps_writes:
            self.read_stdout = raw + "\n"
        return 0

    def key_check(self, credential: str) -> int | None:
        return self.key_check_status


def run(fly: FakeFly, stdin: str = CREDENTIAL + "\n", *, apply: bool = False, keep_old: bool = False):
    lines: list[str] = []
    code = set_service_token("road-test", stdin, fly=fly, apply=apply, keep_old=keep_old, say=lines.append)
    return code, "\n".join(lines)


def assert_no_secret_in(output: str) -> None:
    for secret in (CREDENTIAL, CREDENTIAL_HASH, OLD_ROAD, OLD_MCP):
        assert secret not in output


def test_dry_run_reads_and_merges_but_writes_nothing():
    fly = FakeFly({OLD_ROAD: "road-test", OLD_MCP: "vans-mcp-server"})

    code, output = run(fly)

    assert code == 0
    assert fly.imported == []
    assert "road-test" in output and "vans-mcp-server" in output
    assert "--apply" in output
    assert_no_secret_in(output)


def test_apply_writes_the_merged_map_and_checks_the_credential_with_key_check():
    fly = FakeFly({OLD_ROAD: "road-test", OLD_MCP: "vans-mcp-server"})

    code, output = run(fly, apply=True)

    assert code == 0
    assert [json.loads(raw) for raw in fly.imported] == [{CREDENTIAL_HASH: "road-test", OLD_MCP: "vans-mcp-server"}]
    assert_no_secret_in(output)


def test_apply_fails_when_key_check_still_refuses_the_credential():
    fly = FakeFly({OLD_MCP: "vans-mcp-server"})
    fly.key_check_status = 401

    code, output = run(fly, apply=True)

    assert code != 0
    assert "401" in output
    assert_no_secret_in(output)


def test_a_read_that_exits_1_with_the_map_in_its_output_is_used():
    """`flyctl ssh console -C` in a non-interactive Git Bash exits 1 but prints the right value."""
    raw = json.dumps({OLD_ROAD: "road-test", OLD_MCP: "vans-mcp-server"})
    fly = FakeFly({}, read_exit_code=1, read_stdout=f"Connecting to fdaa::3... complete\r\n{raw}\r\n")

    code, output = run(fly)

    assert code == 0
    assert "vans-mcp-server" in output


def test_an_unreadable_map_stops_before_any_write_and_is_not_printed():
    leaked = '{"' + OLD_MCP + '": '
    fly = FakeFly({}, read_exit_code=1, read_stdout=f"Error: {leaked}\n")

    code, output = run(fly, apply=True)

    assert code != 0
    assert fly.imported == []
    assert_no_secret_in(output)


def test_an_empty_credential_is_refused_before_fly_is_read():
    fly = FakeFly({OLD_MCP: "vans-mcp-server"}, read_stdout="unused")

    code, output = run(fly, stdin="\n", apply=True)

    assert code != 0
    assert "stdin" in output
    assert fly.imported == []


def test_a_credential_of_another_service_is_refused():
    fly = FakeFly({CREDENTIAL_HASH: "vans-mcp-server"})

    code, output = run(fly, apply=True)

    assert code != 0
    assert "vans-mcp-server" in output
    assert fly.imported == []
    assert_no_secret_in(output)


def test_a_credential_with_more_than_one_line_is_refused():
    """Extra output from `flyctl ssh console` must not become part of the hashed credential."""
    fly = FakeFly({OLD_MCP: "vans-mcp-server"})

    code, output = run(fly, stdin=f"Connecting to fdaa::3... complete\r\n{CREDENTIAL}\r\n", apply=True)

    assert code != 0
    assert "one line" in output
    assert fly.imported == []
    assert_no_secret_in(output)


def test_a_credential_with_a_windows_line_ending_is_accepted():
    fly = FakeFly({OLD_ROAD: "road-test"})

    code, _ = run(fly, stdin=CREDENTIAL + "\r\n", apply=True)

    assert code == 0
    assert [json.loads(raw) for raw in fly.imported] == [{CREDENTIAL_HASH: "road-test"}]


def test_apply_fails_when_the_router_does_not_hold_the_written_map_afterwards():
    fly = FakeFly({OLD_ROAD: "road-test", OLD_MCP: "vans-mcp-server"})
    fly.keeps_writes = False

    code, output = run(fly, apply=True)

    assert code != 0
    assert len(fly.imported) == 1
    assert_no_secret_in(output)


def test_apply_says_the_map_is_written_when_key_check_does_not_answer():
    fly = FakeFly({OLD_ROAD: "road-test"})
    fly.key_check_status = None

    code, output = run(fly, apply=True)

    assert code != 0
    assert "did not answer" in output
    assert "is written" in output
