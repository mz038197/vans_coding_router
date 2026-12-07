"""The 進行中 rule (ADR 0101, ADR 0103). The Portal's JS rule reads the same case table
(tests/presentation/web/test_portal_session_in_progress.mjs), so both must agree."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from src.domain.class_session_in_progress import class_session_in_progress, class_session_status

CASES = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "class_session_in_progress_cases.json").read_text(
        encoding="utf-8"
    )
)
NOW = datetime.fromisoformat(CASES["now"].replace("Z", "+00:00"))


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["name"])
def test_class_session_in_progress_answers_each_shared_case(case):
    klass = {"status": case["class_status"], "ends_at": case.get("class_ends_at")}
    session = {"session_at": case["session_at"], "expires_at": case["expires_at"]}

    assert class_session_in_progress(klass, session, NOW) is case["in_progress"]


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["name"])
def test_class_session_status_answers_each_shared_case(case):
    klass = {"status": case["class_status"], "ends_at": case.get("class_ends_at")}
    session = {"session_at": case["session_at"], "expires_at": case["expires_at"]}

    assert class_session_status(klass, session, NOW) == case["status"]
