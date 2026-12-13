"""Register one Partner Service's Service Credential in the router's `VCR_SERVICE_TOKENS`.

`scripts/set_service_token.py` is the command line. See guide/DEPLOYMENT.md.

The script never prints a credential, a hash, or the value of `VCR_SERVICE_TOKENS`:
only service names and counts. The repo is public, and terminal output gets pasted.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Protocol

from src.infrastructure.auth.service_credentials import (
    SERVICE_TOKENS_ENV,
    credential_hash,
    load_service_tokens,
)


class RouterOnFly(Protocol):
    """The router app on Fly, and its Key Check."""

    def read_tokens(self) -> tuple[int, str]:
        """The exit code and stdout of a command that prints `VCR_SERVICE_TOKENS`."""

    def import_tokens(self, raw: str) -> int:
        """Set `VCR_SERVICE_TOKENS` to `raw` and deploy. The exit code."""

    def key_check(self, credential: str) -> int | None:
        """The HTTP status of a Key Check call with `credential` and the body `{}`, or None."""


def merge_service_token(
    current: Mapping[str, str], service: str, new_hash: str, *, keep_old: bool = False
) -> dict[str, str]:
    """`current` with every old hash of `service` replaced by `new_hash`. Other services stay.

    With `keep_old`, the old hashes of `service` stay too: step 1 of a rotation.
    """
    owner = current.get(new_hash)
    if owner is not None and owner != service:
        raise ValueError(f"this credential already names the Partner Service {owner}")
    merged = {
        token_hash: name
        for token_hash, name in current.items()
        if name != service or keep_old
    }
    merged[new_hash] = service
    return merged


def tokens_from_output(stdout: str) -> dict[str, str] | None:
    """The `VCR_SERVICE_TOKENS` map in the output of the read command, or None.

    The exit code is not used: `flyctl ssh console -C` in a non-interactive Git Bash
    exits 1 but prints the right value. Lines that are not the map are skipped.
    """
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            return load_service_tokens(line)
        except ValueError:
            continue
    return None


def _describe(tokens: Mapping[str, str]) -> str:
    counts: dict[str, int] = {}
    for name in tokens.values():
        counts[name] = counts.get(name, 0) + 1
    return ", ".join(f"{name} ({count})" for name, count in sorted(counts.items()))


def set_service_token(
    service: str,
    stdin: str,
    *,
    fly: RouterOnFly,
    apply: bool,
    keep_old: bool,
    say: Callable[[str], None],
) -> int:
    """Merge the credential on `stdin` into `VCR_SERVICE_TOKENS` for `service`. The exit code.

    Without `apply` it only reads and merges, and writes nothing.
    """
    credential = stdin.strip()
    if credential == "":
        say("No credential on stdin. Pipe the Partner Service's credential into this script.")
        return 2
    if len(credential.splitlines()) > 1:
        say("The credential on stdin must be one line. Nothing is written.")
        return 2
    new_hash = credential_hash(credential)

    exit_code, stdout = fly.read_tokens()
    current = tokens_from_output(stdout)
    if current is None:
        # The output may hold part of the secret, so it is not printed.
        say(f"Could not read {SERVICE_TOKENS_ENV} from the router (exit code {exit_code}). Nothing is written.")
        return 1

    try:
        merged = merge_service_token(current, service, new_hash, keep_old=keep_old)
    except ValueError as exc:
        say(f"Refused: {exc}. Nothing is written.")
        return 1
    say(f"Now:   {_describe(current)}")
    say(f"After: {_describe(merged)}")

    if not apply:
        say(f"Dry run: {SERVICE_TOKENS_ENV} is not changed. Add --apply to write it.")
        return 0
    if fly.import_tokens(json.dumps(merged, separators=(",", ":"))) != 0:
        say(f"flyctl secrets import failed. Check {SERVICE_TOKENS_ENV} with `flyctl secrets list`.")
        return 1
    say(f"{SERVICE_TOKENS_ENV} is written, and the router is deployed.")

    # Read the map again: the write must keep every other Partner Service.
    if tokens_from_output(fly.read_tokens()[1]) != merged:
        say(f"The router does not hold the {SERVICE_TOKENS_ENV} that the script wrote. Run the dry run to see it.")
        return 1

    # The body `{}` has no `api_key`: an accepted credential gets 400 and a refused one 401,
    # and the call never reaches a student's key.
    status = fly.key_check(credential)
    if status is None:
        say(f"Key Check did not answer. {SERVICE_TOKENS_ENV} is written; check Key Check again later.")
        return 1
    if status != 400:
        say(f"Key Check answered {status}, not 400: the router does not accept this credential.")
        return 1
    say(f"Key Check accepts the credential of {service}.")
    return 0


class FlyCli:
    """The router app through `flyctl`, and its Key Check over HTTPS.

    Python starts `flyctl` with an argument list, not through Git Bash, so MSYS path
    conversion never touches the arguments, and no `MSYS_NO_PATHCONV` is needed.
    """

    def __init__(self, app: str, router_url: str) -> None:
        flyctl = shutil.which("flyctl") or shutil.which("fly")
        if flyctl is None:
            raise RuntimeError("flyctl not found. Install it and run `flyctl auth login`.")
        self._flyctl = flyctl
        self._app = app
        self._router_url = router_url.rstrip("/")

    def read_tokens(self) -> tuple[int, str]:
        # stdout and stderr are captured and never printed: they may hold the secret.
        done = subprocess.run(
            [self._flyctl, "ssh", "console", "--app", self._app, "-C", f"printenv {SERVICE_TOKENS_ENV}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return done.returncode, done.stdout

    def import_tokens(self, raw: str) -> int:
        # The value goes on stdin, so it is not in the process list or the shell history.
        done = subprocess.run(
            [self._flyctl, "secrets", "import", "--app", self._app],
            input=f"{SERVICE_TOKENS_ENV}={raw}\n",
            text=True,
            encoding="utf-8",
        )
        return done.returncode

    def key_check(self, credential: str) -> int | None:
        request = urllib.request.Request(
            f"{self._router_url}/internal/key-check",
            data=b"{}",
            headers={"Authorization": f"Bearer {credential}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except (urllib.error.URLError, TimeoutError):
            return None
