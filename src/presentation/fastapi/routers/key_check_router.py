"""`POST /internal/key-check`, `POST /internal/student-check`, `POST /internal/teacher-classes`
and `POST /internal/class-session-status`, called by a Partner Service with its Service
Credential (ADR 0076, 0077, 0094, 0102, 0109).

The body is read by hand, not by a Pydantic model: FastAPI's default 422 repeats the
input, and the input is the key.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.key_check_use_case import KeyCheckUseCase
from src.infrastructure.auth.service_credentials import service_named_by_token

logger = logging.getLogger(__name__)

UNAUTHORIZED_BODY = {
    "error": {
        "code": "invalid_service_credential",
        "message": "A Partner Service Service Credential is required.",
    }
}

BAD_REQUEST_BODY = {
    "error": {
        "code": "invalid_key_check_body",
        "message": 'The body must be a JSON object with a string "api_key".',
    }
}

STUDENT_CHECK_BAD_REQUEST_BODY = {
    "error": {
        "code": "invalid_student_check_body",
        "message": (
            'The body must be a JSON object with an integer "student_id", an integer "class_session_id", '
            'and an optional integer "sid".'
        ),
    }
}

TEACHER_CLASSES_BAD_REQUEST_BODY = {
    "error": {
        "code": "invalid_teacher_classes_body",
        "message": 'The body must be a JSON object with an integer "user_id" and an optional integer "sid".',
    }
}

CLASS_SESSION_STATUS_BAD_REQUEST_BODY = {
    "error": {
        "code": "invalid_class_session_status_body",
        "message": 'The body must be a JSON object with an integer "class_session_id".',
    }
}

RATE_LIMITED_BODY = {
    "error": {
        "code": "key_check_rate_limited",
        "message": "This Partner Service has made too many Key Check calls this minute.",
    }
}


def _partner_service(request: Request, service_tokens: Mapping[str, str]) -> str | None:
    """The Partner Service the Authorization header names, or None."""
    header = request.headers.get("Authorization", "")
    scheme, _, credential = header.partition(" ")
    if scheme != "Bearer" or not credential.strip():
        return None
    return service_named_by_token(credential.strip(), service_tokens)


async def _api_key_from_body(request: Request) -> str | None:
    """The `api_key` string of the body, or None when the body cannot be read."""
    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(body, dict):
        return None
    api_key = body.get("api_key")
    return api_key if isinstance(api_key, str) else None


def _is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


async def _integers_from_body(request: Request, *fields: str) -> tuple[int, ...] | None:
    """The integer `fields` of the body, or None when the body cannot be read."""
    found = await _integers_and_sid_from_body(request, *fields)
    return found[0] if found is not None else None


async def _integers_and_sid_from_body(
    request: Request, *fields: str
) -> tuple[tuple[int, ...], int | None] | None:
    """The integer `fields` and the optional integer `sid` of the body (ADR 0114).

    None when the body cannot be read, or when `sid` is present and is not an integer.
    """
    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(body, dict):
        return None
    values = tuple(body.get(field) for field in fields)
    if not all(_is_integer(value) for value in values):
        return None
    if "sid" in body and not _is_integer(body["sid"]):
        return None
    return values, body.get("sid")


def create_key_check_router(
    key_check: KeyCheckUseCase,
    service_tokens: Mapping[str, str],
    rate_limiter: PerMinuteRateLimiter,
) -> APIRouter:
    """`rate_limiter` counts calls per Partner Service; bootstrap builds it from the config."""
    router = APIRouter()

    def _refuse_counted_call(request: Request) -> JSONResponse | None:
        """The 401 or 429 for a Key Check or a Student Check, or None when the call may go on.

        The two share one per-minute limit for each Partner Service (ADR 0076, 0109).
        """
        service = _partner_service(request, service_tokens)
        if service is None:
            return JSONResponse(UNAUTHORIZED_BODY, status_code=401)
        if rate_limiter.allow(service):
            return None
        # Every refused call sends its own ERROR Signal (ADR 0076).
        logger.error(
            "Key Check rate limit: Partner Service %s went over %d calls a minute",
            service,
            rate_limiter.limit,
        )
        return JSONResponse(RATE_LIMITED_BODY, status_code=429)

    @router.post("/internal/key-check")
    async def key_check_endpoint(request: Request) -> JSONResponse:
        if (refused := _refuse_counted_call(request)) is not None:
            return refused
        api_key = await _api_key_from_body(request)
        if api_key is None:
            return JSONResponse(BAD_REQUEST_BODY, status_code=400)
        return JSONResponse(key_check.check(api_key))

    @router.post("/internal/student-check")
    async def student_check_endpoint(request: Request) -> JSONResponse:
        if (refused := _refuse_counted_call(request)) is not None:
            return refused
        found = await _integers_and_sid_from_body(request, "student_id", "class_session_id")
        if found is None:
            return JSONResponse(STUDENT_CHECK_BAD_REQUEST_BODY, status_code=400)
        (student_id, class_session_id), sid = found
        return JSONResponse(key_check.student_check(student_id, class_session_id, sid))

    @router.post("/internal/teacher-classes")
    async def teacher_classes_endpoint(request: Request) -> JSONResponse:
        # Not counted by the Key Check rate limit: it names a user id, not a key to guess.
        if _partner_service(request, service_tokens) is None:
            return JSONResponse(UNAUTHORIZED_BODY, status_code=401)
        found = await _integers_and_sid_from_body(request, "user_id")
        if found is None:
            return JSONResponse(TEACHER_CLASSES_BAD_REQUEST_BODY, status_code=400)
        (user_id,), sid = found
        return JSONResponse(key_check.teacher_classes(user_id, sid))

    @router.post("/internal/class-session-status")
    async def class_session_status_endpoint(request: Request) -> JSONResponse:
        # Not counted by the Key Check rate limit, as for Teacher Classes.
        if _partner_service(request, service_tokens) is None:
            return JSONResponse(UNAUTHORIZED_BODY, status_code=401)
        ids = await _integers_from_body(request, "class_session_id")
        if ids is None:
            return JSONResponse(CLASS_SESSION_STATUS_BAD_REQUEST_BODY, status_code=400)
        (class_session_id,) = ids
        return JSONResponse(key_check.class_session_status(class_session_id))

    return router
