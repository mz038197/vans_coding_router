"""The model lists of /v1/realtime: each lists its own shelf by the same rules as the speech model list."""

from __future__ import annotations

import pytest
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
PATH = "/v1/realtime/models"
CAPTIONS_PATH = "/v1/realtime/transcription/models"


def _document(*realtime_ids: str, captions: tuple[str, ...] = ()) -> list[dict]:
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
            ],
        }
    ]


class _World:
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


@pytest.fixture
def world(tmp_path):
    return _World(tmp_path)


@pytest.mark.parametrize(
    ("choice", "checked", "listed"),
    [
        ("picked", [REALTIME_MINI, REALTIME], [REALTIME_MINI, REALTIME]),
        ("picked", [], []),
        ("automatic", [REALTIME_MINI, REALTIME], ["vcr-auto"]),
        ("automatic", [], ["vcr-auto"]),
        (None, [REALTIME_MINI, REALTIME], ["vcr-auto"]),
        (None, [], ["vcr-auto"]),
    ],
)
def test_a_classroom_list_follows_the_classroom_model_choice(world, choice, checked, listed):
    assert world.listed(PATH, world.classroom_key(choice, _document(*checked))) == listed


@pytest.mark.parametrize(
    ("checked", "listed"),
    [([REALTIME_MINI, REALTIME], ["vcr-auto", REALTIME_MINI, REALTIME]), ([], [])],
)
def test_a_personal_key_lists_its_holders_template(world, checked, listed):
    assert world.listed(PATH, world.personal_key(_document(*checked))) == listed


def test_an_invalid_key_is_refused(world):
    assert world.get(PATH, "not-a-key").status_code == 401


def test_chat_and_speech_lists_leave_out_realtime_models(world):
    key = world.classroom_key("picked", _document(REALTIME))
    assert world.listed("/v1/models", key) == [TEXT]
    assert world.listed("/v1/audio/speech/models", key) == [SPEECH]
    vscode = world.get("/extension/chat-language-models", key)
    assert [model["id"] for model in vscode.json()[0]["models"]] == [TEXT]
    assert "realtimeShelf" not in vscode.text

    personal = world.personal_key(_document(REALTIME))
    assert world.listed("/v1/models", personal) == ["vcr-auto", TEXT]


def test_the_ordered_shelf_is_available_to_a_call(world):
    key = world.classroom_key("automatic", _document(REALTIME_MINI, REALTIME))
    assert world.api.realtime_shelf_model_ids(world.auth.verify_context(key)) == [REALTIME_MINI, REALTIME]
    assert world.api.realtime_shelf_model_ids(None) == []


@pytest.mark.parametrize(
    ("choice", "checked", "listed"),
    [
        ("picked", (CAPTIONS, CAPTIONS_TWO), [CAPTIONS, CAPTIONS_TWO]),
        ("picked", (), []),
        ("automatic", (CAPTIONS,), ["vcr-auto"]),
        ("automatic", (), ["vcr-auto"]),
        (None, (CAPTIONS,), ["vcr-auto"]),
    ],
)
def test_a_classroom_list_of_captions_models_follows_the_choice(world, choice, checked, listed):
    key = world.classroom_key(choice, _document(REALTIME, captions=checked))
    assert world.listed(CAPTIONS_PATH, key) == listed


@pytest.mark.parametrize(("checked", "listed"), [((CAPTIONS,), ["vcr-auto", CAPTIONS]), ((), [])])
def test_a_personal_key_lists_the_captions_models_of_its_holder(world, checked, listed):
    assert world.listed(CAPTIONS_PATH, world.personal_key(_document(REALTIME, captions=checked))) == listed


def test_an_invalid_key_gets_no_list_of_captions_models(world):
    assert world.get(CAPTIONS_PATH, "not-a-key").status_code == 401


def test_captions_models_are_only_on_their_own_list(world):
    key = world.classroom_key("picked", _document(REALTIME, captions=(CAPTIONS,)))
    assert world.listed("/v1/models", key) == [TEXT]
    assert world.listed(PATH, key) == [REALTIME]
    assert world.listed("/v1/audio/transcriptions/models", key) == [RECORDINGS]
    vscode = world.get("/extension/chat-language-models", key)
    assert [model["id"] for model in vscode.json()[0]["models"]] == [TEXT]
    assert "realtimeTranscriptionShelf" not in vscode.text
