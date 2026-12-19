from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.live_use_case import LiveUseCase
from src.domain.errors import InvalidJsonBodyError, InvalidLiveRequestError, LiveRequestTooLargeError
from src.domain.live_call import LIVE_SESSIONS_PATH
from src.domain.ports.live_gateway import LiveOffer
from src.presentation.fastapi.schemas.live import MAX_LIVE_BODY_BYTES, LiveStartRequest


def create_live_router(live: LiveUseCase, api_use_case: ApiUseCase) -> APIRouter:
    """The Live routes (ADR 0115). The key middleware has refused an invalid key before these run."""
    router = APIRouter()

    @router.get("/v1/live/models")
    async def live_models(request: Request):
        return JSONResponse(content=await api_use_case.live_models(_auth(request)))

    @router.get("/v1/live/usage")
    async def live_usage(request: Request):
        return JSONResponse(content=await live.usage(_auth(request)))

    @router.post(LIVE_SESSIONS_PATH)
    async def start_live_call(request: Request):
        offer = _offer(await _limited_body(request))
        return JSONResponse(status_code=201, content=await live.start(_auth(request), offer))

    @router.post(LIVE_SESSIONS_PATH + "/{call_id}/heartbeat")
    async def live_heartbeat(call_id: str, request: Request):
        return JSONResponse(content=await live.heartbeat(_auth(request), call_id))

    @router.post(LIVE_SESSIONS_PATH + "/{call_id}/close")
    async def close_live_call(call_id: str, request: Request):
        return JSONResponse(content=await live.close(_auth(request), call_id))

    return router


def _auth(request: Request):
    return getattr(request.state, "auth_context", None)


async def _limited_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_LIVE_BODY_BYTES:
            raise LiveRequestTooLargeError()
    return bytes(body)


def _offer(raw: bytes) -> LiveOffer:
    try:
        body = json.loads(raw)
    except ValueError:
        raise InvalidJsonBodyError() from None
    if not isinstance(body, dict):
        raise InvalidJsonBodyError()
    try:
        start = LiveStartRequest.model_validate(body)
    except ValidationError as exc:
        # The field only: pydantic's own text repeats the value, which can be a conversation.
        error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        param = str(error["loc"][0])[:64] if error["loc"] else "input"
        problem = "不接受這個欄位" if error["type"] == "extra_forbidden" else "格式或長度不對"
        raise InvalidLiveRequestError(f"{param}：{problem}", param=param) from None
    return LiveOffer(
        model=start.model,
        sdp=start.sdp,
        instructions=start.instructions,
        voice=start.voice,
        history=[message.model_dump() for message in start.input],
    )
