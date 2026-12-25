"""What a teacher gets from the usage endpoint of a Class."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.config import AuthSettings, RouterSettings
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.routers.portal_router import create_portal_router
from voice_conversation_fakes import VoiceWorld


def get_usage(world: VoiceWorld, user: dict | None = None):
    settings = RouterSettings(
        path="router.yaml", public_url="http://testserver", auth=AuthSettings(session_secret="test-secret")
    )
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(create_portal_router(PortalUseCase(world.repo, settings), settings))
    token, _ = world.repo.create_router_sign_in((user or world.teacher)["id"], "Test browser")
    return TestClient(app).get(f"/teacher/classes/{world.klass['id']}/usage", cookies={"vcr_portal_session": token})


def members(world: VoiceWorld) -> dict[int, dict]:
    response = get_usage(world)
    assert response.status_code == 200, response.text
    return {item["user_id"]: item for item in response.json()["items"]}


def by_sitting(item: dict, feature: str) -> dict[int, dict | None]:
    return {sitting["session_id"]: sitting[feature] for sitting in item["sessions"]}
