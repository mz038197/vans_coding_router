import shutil
import subprocess
from pathlib import Path

import pytest


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is required for browser contract tests")
def test_logout_stays_on_the_router_and_never_goes_to_google():
    test_file = Path(__file__).with_name("test_logout_google.mjs")
    completed = subprocess.run(
        [NODE, "--test", str(test_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
