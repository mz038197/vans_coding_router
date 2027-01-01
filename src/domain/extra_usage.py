from __future__ import annotations

import calendar
import json
import math
from datetime import datetime, timezone
from typing import Any

from src.domain.errors import extract_upstream_error_text

DEFAULT_EXTRA_USAGE_MESSAGE = "extra usage balance is empty, add extra usage"

# Ollama returns 402 for Extra Usage balance empty, and 429 for plan/session
# usage limit with Extra Usage as the remedy. Generic 429 rate limits must not match.
_EXTRA_USAGE_STATUS_CODES = frozenset({402, 429})


def is_extra_usage_exhaustion(status_code: int, body: Any) -> bool:
    """True when the upstream response is Extra Usage Exhaustion (402/429 + markers)."""
    if status_code not in _EXTRA_USAGE_STATUS_CODES:
        return False
    text = (extract_upstream_error_text(body) or "").lower()
    return "extra usage" in text or "session usage limit" in text


def _body_blob(body: Any) -> str:
    if body is None:
        return ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        return body
    try:
        return json.dumps(body)
    except TypeError:
        return str(body)


def is_credit_exhaustion(status_code: int, body: Any) -> bool:
    """True when the upstream response is Credit Exhaustion (402 + credit markers)."""
    if status_code != 402:
        return False
    blob = _body_blob(body).lower()
    return "insufficient credits" in blob or "payment_required" in blob


_ANTHROPIC_SPEND_LIMIT_PREFIXES = (
    "you have reached your specified api usage limits",
    "you have reached your specified workspace api usage limits",
)


def is_anthropic_credit_exhaustion(status_code: int, body: Any) -> bool:
    """True when an Anthropic response is Credit Exhaustion (ADR 0092, #129).

    Anthropic signals it four ways: 402 ``billing_error``; a 400 owner-set spend limit; a 429
    whose ``error.details.error_code`` is ``enforced_spend_limit_reached``; and a "credit
    balance is too low" message at any status. A plain 429 and a 529 are busy, not exhaustion.
    """
    message = (extract_upstream_error_text(body) or "").strip().lower()
    if "credit balance is too low" in message:
        return True
    error = _upstream_error_object(body)
    if status_code == 402:
        return error.get("type") == "billing_error"
    if status_code == 400:
        return message.startswith(_ANTHROPIC_SPEND_LIMIT_PREFIXES)
    if status_code == 429:
        details = error.get("details")
        return isinstance(details, dict) and details.get("error_code") == "enforced_spend_limit_reached"
    return False


def _upstream_error_object(body: Any) -> dict[str, Any]:
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


_OPENAI_CREDIT_EXHAUSTION_CODES = frozenset(
    {
        "insufficient_quota",
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
    }
)


def is_openai_credit_exhaustion(status_code: int, body: Any) -> bool:
    """True when an OpenAI response is Credit Exhaustion (VC-272).

    OpenAI sends every billing stop as a 429: ``error.type`` is ``insufficient_quota``, or
    ``error.code`` names a credit, spend-limit or usage-limit stop. A plain rate limit
    (``rate_limit_exceeded``, ``slow_down``) is busy, not exhaustion.
    Source: https://developers.openai.com/api/docs/guides/error-codes
    """
    if status_code != 429:
        return False
    error = _upstream_error_object(body)
    code = error.get("code")
    return error.get("type") == "insufficient_quota" or (
        isinstance(code, str) and code in _OPENAI_CREDIT_EXHAUSTION_CODES
    )


def is_key_failover_exhaustion(status_code: int, body: Any) -> bool:
    """True when Key Failover should run (Extra Usage Exhaustion or Credit Exhaustion)."""
    return is_extra_usage_exhaustion(status_code, body) or is_credit_exhaustion(status_code, body)


def extra_usage_remaining_from_usage_payload(payload: Any) -> float | None:
    """Return Extra Usage Remaining from an Ollama usage document, or None if unknown.

    Session/weekly included usage, credits, and activity cost are not Extra Usage Remaining.
    Zero is a valid remaining amount.
    """
    if not isinstance(payload, dict):
        return None
    for raw in _extra_usage_remaining_candidates(payload):
        parsed = _as_finite_number(raw)
        if parsed is not None:
            return parsed
    return None


def account_credit_remaining_from_credits_payload(payload: Any) -> float | None:
    """Return Account Credit Remaining (dollars) from an OpenRouter credits document.

    Zero and a negative amount are valid. A per-key spending cap and that key's own
    usage are not this balance.
    """
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    credits = _as_finite_number(data.get("total_credits"))
    usage = _as_finite_number(data.get("total_usage"))
    if credits is None or usage is None:
        return None
    return credits - usage


def key_monthly_limit_from_key_payload(payload: Any, *, now: datetime) -> dict[str, Any] | None:
    """Return the Key Monthly Limit meter from an OpenRouter key document, or None.

    Only a cap set on the key with a monthly reset is this meter; a key with no cap,
    or one that resets daily or weekly, has none. Spend is the cap minus what remains.
    OpenRouter resets monthly caps at 00:00 UTC on the 1st.
    """
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("limit_reset") != "monthly":
        return None
    limit = _as_finite_number(data.get("limit"))
    remaining = _as_finite_number(data.get("limit_remaining"))
    if limit is None or limit <= 0 or remaining is None:
        return None
    used = round(limit - remaining, 6)
    now_utc = now.astimezone(timezone.utc)
    year, month = _shift_month(now_utc.year, now_utc.month, 1)
    resets_at = datetime(year, month, 1, tzinfo=timezone.utc)
    return {
        "used_usd": used,
        "limit_usd": limit,
        "resets_at": _iso_z(resets_at),
        "summary": f"${_format_dollars(used)} of ${_format_dollars(limit)} used",
        "resets": f"Resets in {_relative_phrase(int((resets_at - now_utc).total_seconds()))}.",
    }


def organization_costs_from_page(payload: Any) -> tuple[float, str | None] | None:
    """Return the dollars on one page of OpenAI organization costs, and the cursor of the next page.

    None when a part of the page is unreadable, so a sum never misses a cost silently.
    A page with no costs is zero dollars.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return None
    total = 0.0
    for bucket in payload["data"]:
        results = bucket.get("results") if isinstance(bucket, dict) else None
        if not isinstance(results, list):
            return None
        for result in results:
            amount = result.get("amount") if isinstance(result, dict) else None
            if not isinstance(amount, dict) or str(amount.get("currency")).lower() != "usd":
                return None
            value = _as_finite_number(amount.get("value"))
            if value is None:
                return None
            total += value
    if not payload.get("has_more"):
        return total, None
    next_page = payload.get("next_page")
    return (total, next_page) if isinstance(next_page, str) and next_page else None


def organization_spend_limit_from_payload(payload: Any) -> float | None:
    """Return the monthly hard spend limit (dollars) of an OpenAI organization. OpenAI gives cents."""
    if not isinstance(payload, dict) or payload.get("currency") != "USD" or payload.get("interval") != "month":
        return None
    cents = _as_finite_number(payload.get("threshold_amount"))
    return None if cents is None else cents / 100


def organization_monthly_spend(used: float, limit: float | None) -> dict[str, Any]:
    summary = f"${_format_dollars(used)}"
    if limit is not None:
        summary += f" of ${_format_dollars(limit)}"
    return {"used_usd": round(used, 6), "limit_usd": limit, "summary": summary}


# Published included monthly amounts. Ollama's usage document has spend, not this cap.
_INCLUDED_USD_BY_PLAN = {
    "pro": 60.0,
    "max": 300.0,
    "team": 1000.0,
}

_SECOND = 1
_MINUTE = 60
_HOUR = 60 * _MINUTE
_DAY = 24 * _HOUR
_WEEK = 7 * _DAY
_MONTH = 30 * _DAY
_YEAR = 365 * _DAY
# Same cutoffs as dustin/go-humanize RelTime, without the ago/from-now suffix.
_RELATIVE_MAGNITUDES: tuple[tuple[int, str, int], ...] = (
    (_SECOND, "now", _SECOND),
    (2 * _SECOND, "1 second", 1),
    (_MINUTE, "{n} seconds", _SECOND),
    (2 * _MINUTE, "1 minute", 1),
    (_HOUR, "{n} minutes", _MINUTE),
    (2 * _HOUR, "1 hour", 1),
    (_DAY, "{n} hours", _HOUR),
    (2 * _DAY, "1 day", 1),
    (_WEEK, "{n} days", _DAY),
    (2 * _WEEK, "1 week", 1),
    (_MONTH, "{n} weeks", _WEEK),
    (2 * _MONTH, "1 month", 1),
    (_YEAR, "{n} months", _MONTH),
    (2 * _YEAR, "1 year", 1),
    (10**18, "{n} years", _YEAR),
)


def current_included_monthly_usage(meter: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    """Keep the last amount only until this account renews."""
    resets_at = _parse_time(meter["resets_at"])
    if resets_at is None or resets_at <= now:
        return None
    return {**meter, "resets": _reset_countdown(resets_at, now)}


def _reset_countdown(resets_at: datetime, now: datetime) -> str:
    return f"Resets in {_relative_phrase(int((resets_at - now).total_seconds()))}."


def included_monthly_usage_from_documents(
    usage_payload: Any,
    account_payload: Any,
    *,
    now: datetime,
) -> dict[str, Any] | None:
    """Return the settings-page Included Monthly Usage meter for one Ollama key.

    `summary` is `$X of $Y used`. `resets` is `Resets in …`. Spend is the sum of
    daily `usage_usd` in the current subscription month. The cap comes from the
    plan name. The month boundary is the monthly anniversary of the account's
    subscription anchor. Zero spend is valid.
    """
    if not isinstance(usage_payload, dict) or not isinstance(account_payload, dict):
        return None
    plan = account_payload.get("Plan", account_payload.get("plan"))
    if not isinstance(plan, str):
        return None
    included = _INCLUDED_USD_BY_PLAN.get(plan.strip().lower())
    anchor = _subscription_anchor(account_payload)
    window_start = _parse_time(usage_payload.get("from"))
    if included is None or anchor is None or window_start is None:
        return None
    now_utc = now.astimezone(timezone.utc)
    period_start = _period_start(anchor, now_utc)
    if window_start.date() > period_start.date():
        return None
    buckets = usage_payload.get("buckets")
    if not isinstance(buckets, list):
        return None
    used = 0.0
    for bucket in buckets:
        if not isinstance(bucket, dict):
            return None
        bucket_start = _parse_time(bucket.get("from"))
        if bucket_start is None or bucket_start.date() < period_start.date():
            continue
        amount = _as_finite_number(bucket.get("usage_usd"))
        if amount is None:
            return None
        used += amount
    resets_at = _next_monthly_instant(anchor, now_utc)
    return {
        "used_usd": used,
        "included_usd": included,
        "resets_at": _iso_z(resets_at),
        "summary": f"${_format_dollars(used)} of ${_format_dollars(included)} used",
        "resets": _reset_countdown(resets_at, now_utc),
    }


# Reversed from settings meters on 2026-10-07. Signup CreatedAt is not the
# anniversary: the first account's 19th summed to $7.87, while $2.14 matched
# the 21st at 01:23:55Z. The second account's meter is $11.15 of $60, resetting
# at 2026-10-17T12:02:38Z. Name or CreatedAt only identifies the account.
_RECOVERED_ANNIVERSARIES = (
    {
        "name": "mz038197",
        "created_at": "2026-01-19T06:56:45.74848Z",
        "anniversary": "2026-01-21T01:23:55Z",
    },
    {
        "name": "vanscoding",
        "anniversary": "2026-01-17T12:02:38Z",
    },
)


def _subscription_anchor(account: dict[str, Any]) -> datetime | None:
    """Subscription anniversary. Account CreatedAt is not this instant."""
    for key in ("SubscriptionRenewsAt", "renews_at"):
        parsed = _parse_time(account.get(key))
        if parsed is not None:
            return parsed
    return _recovered_anchor(account)


def _recovered_anchor(account: dict[str, Any]) -> datetime | None:
    created = _parse_time(account.get("CreatedAt"))
    name = account.get("Name", account.get("name"))
    for record in _RECOVERED_ANNIVERSARIES:
        created_match = created is not None and created == _parse_time(record.get("created_at"))
        name_match = isinstance(name, str) and name == record.get("name")
        if created_match or name_match:
            return _parse_time(record["anniversary"])
    return None


def _period_start(anchor: datetime, now: datetime) -> datetime:
    renewal = _next_monthly_instant(anchor, now)
    year, month = _shift_month(renewal.year, renewal.month, -1)
    return _on_month(anchor, year, month)


def _next_monthly_instant(anchor: datetime, now: datetime) -> datetime:
    candidate = _on_month(anchor, now.year, now.month)
    if candidate <= now:
        year, month = _shift_month(now.year, now.month, 1)
        candidate = _on_month(anchor, year, month)
    return candidate


def _on_month(anchor: datetime, year: int, month: int) -> datetime:
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return anchor.replace(year=year, month=month, day=day)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _relative_phrase(delta_seconds: int) -> str:
    diff = abs(delta_seconds)
    for limit, template, div in _RELATIVE_MAGNITUDES:
        if diff <= limit:
            if "{n}" not in template:
                return template
            return template.format(n=diff // div)
    return "now"


def _format_dollars(amount: float) -> str:
    rounded = round(amount, 2)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.2f}"


def _iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _extra_usage_remaining_candidates(payload: dict[str, Any]) -> list[Any]:
    candidates: list[Any] = []
    if "extra_usage_remaining" in payload:
        candidates.append(payload["extra_usage_remaining"])
    extra = payload.get("extra_usage")
    if isinstance(extra, dict) and "remaining" in extra:
        candidates.append(extra["remaining"])
    return candidates


def _as_finite_number(raw: Any) -> float | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        return value if math.isfinite(value) else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
        return value if math.isfinite(value) else None
    return None
