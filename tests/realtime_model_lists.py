"""A router with a Portal, and the keys that read its /v1/realtime model lists."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fakes import FakeLLMGateway, FakeRequestLogger
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router
from src.presentation.fastapi.routers.portal_router import create_portal_router

TEXT = "openrouter@text"
SPEECH = "openai@gpt-4o-mini-tts"
REALTIME_MINI = "openai@gpt-realtime-2.1-mini"
REALTIME = "openai@gpt-realtime-2.1"
CAPTIONS = "openai@gpt-live-transcribe"
CAPTIONS_TWO = "openrouter@openai/whisper-2"
RECORDINGS = "openai@gpt-transcribe"


def model_document(
    *realtime_ids: str, captions: tuple[str, ...] = (), translation: tuple[str, ...] = ()
) -> list[dict]:
    return [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [
                {"id": TEXT, "name": "Text"},
                {"id": SPEECH, "name": "TTS", "speechShelf": True},
                {"id": RECORDINGS, "name": "Recordings", "speechTranscriptionShelf": True},
                *({"id": model_id, "name": model_id, "realtimeShelf": True} for model_id in realtime_ids),
                *({"id": model_id, "name": model_id, "realtimeTranscriptionShelf": True} for model_id in captions),
                *({"id": model_id, "name": model_id, "realtimeTranslationShelf": True} for model_id in translation),
            ],
        }
    ]


class ModelListWorld:
    def __init__(self, tmp_path):
        settings = RouterSettings(
            path=str(tmp_path / "router.yaml"),
            public_url="http://testserver",
            database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
            auth=AuthSettings(teacher_domain="school.edu", session_secret="test-session-secret", dev_auth_enabled=True),
        )
        self.repo = SqliteRouterRepository(settings.database.path, settings)
        self.api = ApiUseCase(gateway=FakeLLMGateway(), api_key_repo=self.repo, logger=FakeRequestLogger())
        self.auth = AuthUseCase(api_key_repo=self.repo)
        app = FastAPI()
        register_error_handlers(app)
        app.add_middleware(ApiKeyMiddleware, auth_use_case=self.auth)
        app.include_router(create_api_router(self.api))
        app.include_router(create_portal_router(PortalUseCase(self.repo, settings), settings))
        self.client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": settings.public_url})
        self.teacher = self.repo.upsert_google_user("teacher@school.edu", "Teacher")
        self.repo.update_user(self.teacher["id"], roles=["teacher"])

    def classroom_key(self, choice: str | None, document: list[dict]) -> str:
        klass = self.repo.create_class(self.teacher["id"], "Demo", None)
        session = self.repo.create_class_session(klass["id"], self.teacher["id"], "Week 1")
        self.repo.update_class_session(klass["id"], session["id"], session_chat_language_models=document)
        if choice is None:
            with self.repo._connect() as conn:
                conn.execute(
                    self.repo._sql("UPDATE class_sessions SET classroom_model_choice = NULL WHERE id = ?"),
                    (session["id"],),
                )
        else:
            self.repo.update_class_session(klass["id"], session["id"], classroom_model_choice=choice)
        self.client.post("/auth/google", json={"email": "student@gmail.com", "name": "Student"})
        return self.client.post("/sessions/redeem", json={"invite_code": session["invite_code"]}).json()["api_key"]

    def personal_key(self, document: list[dict]) -> str:
        self.repo.save_router_model_template(self.teacher["id"], document)
        return self.repo.issue_long_lived_key(self.teacher["id"])

    def get(self, path: str, key: str):
        return self.client.get(path, headers={"Authorization": f"Bearer {key}"})

    def listed(self, path: str, key: str) -> list[str]:
        response = self.get(path, key)
        assert response.status_code == 200
        return [item["id"] for item in response.json()["data"]]
