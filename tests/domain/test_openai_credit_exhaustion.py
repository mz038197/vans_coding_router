import json

import pytest

from src.domain.extra_usage import is_openai_credit_exhaustion


def _error(*, type: str | None = None, code: str | None = None, message: str = "fake upstream message") -> dict:
    return {"error": {"message": message, "type": type, "param": None, "code": code}}


def test_insufficient_quota_type_is_credit_exhaustion():
    body = _error(type="insufficient_quota", code=None)
    assert is_openai_credit_exhaustion(429, body) is True
    assert is_openai_credit_exhaustion(429, json.dumps(body)) is True


@pytest.mark.parametrize(
    "code",
    [
        "insufficient_quota",
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
    ],
)
def test_billing_stop_codes_are_credit_exhaustion(code):
    body = _error(type="requests", code=code)
    assert is_openai_credit_exhaustion(429, body) is True
    assert is_openai_credit_exhaustion(429, json.dumps(body).encode()) is True


@pytest.mark.parametrize("code", ["rate_limit_exceeded", "slow_down"])
def test_rate_limits_are_not_credit_exhaustion(code):
    assert is_openai_credit_exhaustion(429, _error(type="requests", code=code)) is False


@pytest.mark.parametrize("status", [400, 402, 403, 500, 503])
def test_non_429_insufficient_quota_is_not_credit_exhaustion(status):
    body = _error(type="insufficient_quota", code="insufficient_quota")
    assert is_openai_credit_exhaustion(status, body) is False


@pytest.mark.parametrize(
    "body",
    [
        "Too Many Requests",
        "",
        None,
        b"not json",
        {"message": "no error object"},
        {"error": "insufficient_quota as a plain string"},
        "[1, 2, 3]",
    ],
)
def test_body_without_error_object_is_not_credit_exhaustion(body):
    assert is_openai_credit_exhaustion(429, body) is False
