import shutil
import subprocess
from pathlib import Path

import pytest


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is required for browser contract tests")
def test_the_upstream_pools_update_every_30_seconds_in_the_foreground_only():
    test_file = Path(__file__).with_name("test_portal_upstream_poll.mjs")
    completed = subprocess.run(
        [NODE, "--test", str(test_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
