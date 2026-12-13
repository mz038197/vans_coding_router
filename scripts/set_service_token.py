"""Register one Partner Service's Service Credential in the router's `VCR_SERVICE_TOKENS`.

Usage (Git Bash, from the repo root):

    printf '%s' "$CRED" | uv run python scripts/set_service_token.py road-test           # dry run
    printf '%s' "$CRED" | uv run python scripts/set_service_token.py road-test --apply   # write

The credential comes from stdin; this script never makes one. It reads the current
`VCR_SERVICE_TOKENS` from the router, replaces the old hash of that service, keeps the
other services, and with `--apply` writes it with `flyctl secrets import` and checks the
credential with Key Check. It prints only service names and counts, never a credential
or a hash. Store the credential in the Partner Service first. See guide/DEPLOYMENT.md.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.infrastructure.auth.set_service_token import FlyCli, set_service_token  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("service", help="the Partner Service name, such as road-test")
    parser.add_argument("--apply", action="store_true", help="write VCR_SERVICE_TOKENS (default: dry run)")
    parser.add_argument(
        "--keep-old",
        action="store_true",
        help="keep the old hash of this service too (step 1 of a rotation)",
    )
    parser.add_argument("--app", default="vans-coding-router", help="the router's Fly app")
    parser.add_argument("--router-url", default="https://ai.vanscoding.com", help="where Key Check is")
    args = parser.parse_args()

    if sys.stdin.isatty():
        print("Pipe the credential into this script, for example: printf '%s' \"$CRED\" | ...", file=sys.stderr)
        return 2
    stdin = sys.stdin.read()
    try:
        fly = FlyCli(args.app, args.router_url)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 2
    return set_service_token(
        args.service,
        stdin,
        fly=fly,
        apply=args.apply,
        keep_old=args.keep_old,
        say=print,
    )


if __name__ == "__main__":
    raise SystemExit(main())
