from __future__ import annotations

from typing import Any

DECISION_MODEL_UNCHANGED = object()
DECISION_SHELF_KEY = "decisionShelf"


def normalize_decision_model(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("決策模型必須是 Model ID 或空字串")
    return value.strip()
