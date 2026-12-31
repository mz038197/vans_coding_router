from contextlib import asynccontextmanager
import asyncio
import logging
import os

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from src.application.database_threads import wait_for_stores
from src.bootstrap import build_container
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router
from src.presentation.fastapi.middleware.key_check_timing import KeyCheckTimingMiddleware
from src.presentation.fastapi.routers.key_check_router import create_key_check_router
from src.presentation.fastapi.routers.live_router import create_live_router
from src.presentation.fastapi.routers.lobby_router import create_lobby_router
from src.presentation.fastapi.routers.logout_router import create_logout_router
from src.presentation.fastapi.routers.oauth_router import create_oauth_router
from src.presentation.fastapi.routers.portal_router import create_portal_router
from src.presentation.fastapi.routers.sign_in_router import create_sign_in_router
from src.infrastructure.jobs.audio_capability_list_job import run_audio_capability_list_refresh
from src.infrastructure.jobs.live_call_job import run_live_call_watch
from src.infrastructure.jobs.log_archive_job import run_daily_archive_job
from src.infrastructure.jobs.upstream_model_catalog_job import (
    fill_catalog_round,
    run_upstream_model_catalog_refresh,
)
from src.infrastructure.jobs.relayed_session_job import end_interrupted_sessions
from src.infrastructure.logging.console_logging import start_console_logging, stop_console_logging
from src.infrastructure.logging.signal_forwarder import start_signal_forwarding

logger = logging.getLogger("src.app")

REQUEST_TIMEOUT = 900.0
# The start waits this long for the first Audio Capability List, then goes on without it.
AUDIO_LIST_STARTUP_WAIT_SEC = 5.0
# The stop waits this long for the database stores that still run, then closes the connections.
STORES_SHUTDOWN_WAIT_SEC = 10.0

container = build_container(
    request_timeout=REQUEST_TIMEOUT,
    config_path=os.getenv("VCR_CONFIG"),
)


@asynccontextmanager
async def application_lifespan(app_container):
    start_console_logging()
    forwarder = start_signal_forwarding()
    archive_stop_event = asyncio.Event()
    catalog_stop_event = asyncio.Event()
    archive_task = None
    catalog_task = None
    live_task = None
    audio_list_tasks: list[asyncio.Task] = []
    live_use_case = getattr(app_container, "live_use_case", None)
    audio_capabilities = getattr(app_container, "audio_capabilities", None)
    api_key_repo = getattr(app_container, "api_key_repo", None)
    try:
        if app_container.archive_repo is not None:
            archive_task = asyncio.create_task(
                run_daily_archive_job(
                    app_container.archive_repo,
                    archive_stop_event,
                )
            )
        await app_container.llm_gateway.startup()
        if api_key_repo is not None:
            await end_interrupted_sessions(api_key_repo)
        if audio_capabilities is not None:
            audio_list_tasks.append(asyncio.create_task(audio_capabilities.fill()))
        if app_container.portal_use_case is not None:
            await fill_catalog_round(app_container.portal_use_case)
            catalog_task = asyncio.create_task(
                run_upstream_model_catalog_refresh(
                    app_container.portal_use_case,
                    catalog_stop_event,
                )
            )
        if audio_capabilities is not None:
            await asyncio.wait(audio_list_tasks, timeout=AUDIO_LIST_STARTUP_WAIT_SEC)
            audio_list_tasks.append(asyncio.create_task(run_audio_capability_list_refresh(audio_capabilities)))
        if live_use_case is not None:
            live_task = asyncio.create_task(run_live_call_watch(live_use_case))
        try:
            yield
        finally:
            archive_stop_event.set()
            catalog_stop_event.set()
            if archive_task is not None:
                archive_task.cancel()
            if catalog_task is not None:
                catalog_task.cancel()
            for audio_list_task in audio_list_tasks:
                audio_list_task.cancel()
            if live_task is not None:
                live_task.cancel()
                await live_use_case.shutdown()
            await app_container.llm_gateway.shutdown()
    finally:
        try:
            if api_key_repo is not None:
                await _close_database(api_key_repo)
        finally:
            if forwarder is not None:
                forwarder.close()
            stop_console_logging()


async def _close_database(repo) -> None:
    try:
        if not await wait_for_stores(STORES_SHUTDOWN_WAIT_SEC):
            logger.error("The router stops while a database store still runs")
    finally:
        repo.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with application_lifespan(container):
        yield


app = FastAPI(title="Vans Coding Router", lifespan=lifespan)

# Error handlers
register_error_handlers(app)

# Middleware
app.add_middleware(ApiKeyMiddleware, auth_use_case=container.auth_use_case)
app.add_middleware(KeyCheckTimingMiddleware)

# Routers
app.include_router(
    create_api_router(
        container.api_use_case,
        realtime_prices=container.router_settings.realtime.prices if container.router_settings is not None else None,
        realtime_caption_prices=(
            container.router_settings.realtime.caption_prices if container.router_settings is not None else None
        ),
        realtime_translation_prices=(
            container.router_settings.realtime.translation_prices if container.router_settings is not None else None
        ),
    )
)
if container.live_use_case is not None:
    app.include_router(create_live_router(container.live_use_case, container.api_use_case))
if container.key_check_use_case is not None and container.key_check_rate_limiter is not None:
    app.include_router(
        create_key_check_router(
            container.key_check_use_case,
            container.service_tokens,
            rate_limiter=container.key_check_rate_limiter,
        )
    )
if container.portal_use_case is not None and container.router_settings is not None:
    app.include_router(create_portal_router(container.portal_use_case, container.router_settings))
    app.include_router(
        create_sign_in_router(container.portal_use_case, container.router_settings, container.oauth_use_case)
    )
    app.include_router(create_logout_router(container.portal_use_case, container.router_settings))
if container.oauth_use_case is not None and container.router_settings is not None:
    app.include_router(create_oauth_router(container.oauth_use_case, container.router_settings))
if (
    container.lobby_use_case is not None
    and container.portal_use_case is not None
    and container.router_settings is not None
):
    app.include_router(
        create_lobby_router(
            container.lobby_use_case,
            container.portal_use_case,
            container.router_settings,
        )
    )


@app.get("/")
async def root():
    return RedirectResponse(url="/portal", status_code=302)
