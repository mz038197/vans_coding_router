from contextlib import asynccontextmanager
import weakref

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fakes import FakeLLMGateway, FakeRequestLogger
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.application.use_cases.portal_use_case import PortalUseCase
from src.domain.session_model_allowlist import VCROUTER_STENCIL
from src.infrastructure.config import (
    CAPABILITY_AUDIO_SPEECH,
    CAPABILITY_AUDIO_TRANSCRIPTION,
    AuthSettings,
    DatabaseSettings,
    ProviderSettings,
    RouterSettings,
)
from src.infrastructure.gateways.routing_gateway import RoutingGateway
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.infrastructure.vscode.merge_chat_language_models import load_vans_template
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router
from src.presentation.fastapi.routers.portal_router import create_portal_router


def _classroom_providers() -> dict[str, ProviderSettings]:
    return {
        "ollama_cloud": ProviderSettings(
            name="ollama_cloud",
            enabled=True,
            base_url="https://ollama.test/v1",
        ),
        "openrouter": ProviderSettings(
            name="openrouter",
            enabled=True,
            base_url="https://openrouter.test/v1",
        ),
        "openai": ProviderSettings(
            name="openai",
            enabled=True,
            base_url="https://api.openai.com/v1",
            capabilities=(CAPABILITY_AUDIO_SPEECH, CAPABILITY_AUDIO_TRANSCRIPTION),
        ),
    }


def _catalog_gateway() -> RoutingGateway:
    ollama = FakeLLMGateway()
    ollama.models_response = {
        "object": "list",
        "data": [{"id": "minimax-m3:cloud", "name": "minimax-m3"}],
    }
    openrouter = FakeLLMGateway()
    openrouter.models_response = {
        "object": "list",
        "data": [{"id": "minimax/minimax-m3", "name": "minimax-m3"}],
    }
    openai = FakeLLMGateway()
    openai.models_response = {
        "object": "list",
        "data": [{"id": "gpt-4o-mini-tts", "name": "tts"}],
    }
    return RoutingGateway(
        {
            "ollama_cloud": ollama,
            "openrouter": openrouter,
            "openai": openai,
        }
    )


class _FailingModelsGateway:
    async def models(self, *, output_modalities: str | None = None):
        raise RuntimeError("upstream /models down")


def _settings(tmp_path, providers=None) -> RouterSettings:
    return RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@school.edu",),
            session_secret="test-session-secret",
            dev_auth_enabled=True,
        ),
        providers=providers or {},
    )


def _client(
    tmp_path,
    *,
    llm_gateway=None,
    providers=None,
    api_gateway=None,
    catalog_fetch_timeout_sec: float = 30.0,
    catalog_retry_delays_sec: tuple[float, ...] = (0.0, 0.0),
):
    settings = _settings(tmp_path, providers=providers)
    repo = SqliteRouterRepository(settings.database.path, settings)
    portal = PortalUseCase(
        repo,
        settings,
        llm_gateway=llm_gateway,
        catalog_fetch_timeout_sec=catalog_fetch_timeout_sec,
        catalog_retry_delays_sec=catalog_retry_delays_sec,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await portal.fill_upstream_model_catalog()
        yield

    app = FastAPI(lifespan=lifespan)
    app.state.portal_use_case = portal
    register_error_handlers(app)
    auth_use_case = AuthUseCase(api_key_repo=repo)
    gateway = api_gateway or FakeLLMGateway()
    app.state.api_gateway = gateway
    api_use_case = ApiUseCase(
        gateway=gateway,
        api_key_repo=repo,
        logger=FakeRequestLogger(),
    )
    app.add_middleware(ApiKeyMiddleware, auth_use_case=auth_use_case)
    app.include_router(create_api_router(api_use_case))
    app.include_router(create_portal_router(portal, settings))
    client = TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": settings.public_url},
    )
    client.__enter__()
    weakref.finalize(client, client.__exit__, None, None, None)
    return client, repo, settings


def _portal_cookie(repo, user_id: int) -> dict[str, str]:
    token, _ = repo.create_router_sign_in(user_id, "Test browser")
    return {"vcr_portal_session": token}


def _redeem_student_key(client, invite_code: str) -> str:
    login = client.post("/auth/google", json={"email": "student@gmail.com", "name": "Student"})
    redeem = client.post("/sessions/redeem", json={"invite_code": invite_code})
    return redeem.json()["api_key"]


def _owner_session(repo):
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "Demo", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    with repo._connect() as conn:
        conn.execute(
            repo._sql("UPDATE class_sessions SET classroom_model_choice = NULL WHERE id = ?"),
            (session["id"],),
        )
    return teacher, klass, session


def test_teacher_get_returns_session_chat_language_models(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    response = client.get(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher["id"]),
    )
    assert response.status_code == 200
    assert response.json()["session_chat_language_models"] == load_vans_template()


def test_owner_and_admin_can_save_session_document_other_teacher_cannot(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    admin = repo.upsert_google_user("admin@school.edu", "Admin")
    other = repo.upsert_google_user("other@school.edu", "Other")
    document = [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [
                {
                    "id": "ollama_cloud@minimax-m3:cloud",
                    "name": "sitting-only",
                    "url": "https://evil.example/v1",
                    "thinking": False,
                    "maxInputTokens": 111,
                    "maxOutputTokens": 22,
                }
            ],
        }
    ]

    forbidden = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, other["id"]),
        json={"session_chat_language_models": document},
    )
    assert forbidden.status_code == 403

    by_owner = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher["id"]),
        json={"session_chat_language_models": document},
    )
    assert by_owner.status_code == 200
    saved = by_owner.json()["session_chat_language_models"]
    assert saved[0]["name"] == "VCRouter"
    assert saved[0]["vendor"] == "customendpoint"
    assert saved[0]["apiType"] == "responses"
    model = saved[0]["models"][0]
    assert model["id"] == "ollama_cloud@minimax-m3:cloud"
    assert model["name"] == "sitting-only"
    assert model["url"] == VCROUTER_STENCIL["url"]
    assert model["requestHeaders"] == VCROUTER_STENCIL["requestHeaders"]
    assert model["thinking"] is False
    assert model["maxInputTokens"] == 111

    by_admin = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, admin["id"]),
        json={"session_chat_language_models": []},
    )
    assert by_admin.status_code == 200
    assert by_admin.json()["session_chat_language_models"][0]["models"] == []


def test_auto_tiers_tier_fields_and_selector_shelf_are_saved_as_given(tmp_path):
    gateway = _catalog_gateway()
    gateway.gateways["openrouter"].models_by_modality = {
        "decisions": {"object": "list", "data": [{"id": "typesafe/jev-1.14", "name": "Jev"}]},
    }
    client, repo, _ = _client(tmp_path, llm_gateway=gateway, providers=_classroom_providers())
    teacher, klass, session = _owner_session(repo)
    cookies = _portal_cookie(repo, teacher["id"])
    tiers = [
        {"id": "t-light", "name": "輕量", "description": "語法小問題"},
        {"id": "t-strong", "name": "困難", "description": "跨檔案除錯"},
    ]
    jev = "openrouter@typesafe/jev-1.14"
    document = [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "autoTiers": tiers,
            "selectorShelf": [jev],
            "models": [
                {"id": "ollama_cloud@light:cloud", "name": "light", "autoTier": "t-light"},
                {"id": "ollama_cloud@strong:cloud", "name": "strong", "autoTier": "t-strong"},
                {"id": jev, "name": "jev", "decisionShelf": True},
            ],
        }
    ]
    url = f"/teacher/classes/{klass['id']}/sessions/{session['id']}"

    saved = client.patch(url, cookies=cookies, json={"session_chat_language_models": document})
    template = client.put(
        "/teacher/router-model-template",
        cookies=cookies,
        json={"router_model_template": document},
    )

    assert saved.status_code == 200
    assert template.status_code == 200
    for stored in (
        client.get(url, cookies=cookies).json()["session_chat_language_models"],
        client.get("/teacher/router-model-template", cookies=cookies).json(),
    ):
        assert stored[0]["autoTiers"] == tiers
        assert stored[0]["selectorShelf"] == [jev]
        assert [m.get("autoTier") for m in stored[0]["models"]] == ["t-light", "t-strong", None]
        assert stored[0]["models"][2]["decisionShelf"] is True


def test_invalid_upload_is_rejected_and_stored_document_is_unchanged(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    cookies = _portal_cookie(repo, teacher["id"])
    before = client.get(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
    ).json()["session_chat_language_models"]

    rejected = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
        json={"session_chat_language_models": {"name": "not-an-array"}},
    )
    assert rejected.status_code == 400

    missing_id = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
        json={"session_chat_language_models": [{"name": "VCRouter", "models": [{"name": "x"}]}]},
    )
    assert missing_id.status_code == 400

    after = client.get(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
    ).json()["session_chat_language_models"]
    assert after == before == load_vans_template()


def test_student_keyed_get_and_chat_follow_saved_document(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    document = [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [{"id": "ollama_cloud@minimax-m3:cloud", "name": "sitting-only"}],
        }
    ]
    saved = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher["id"]),
        json={"session_chat_language_models": document},
    )
    assert saved.status_code == 200
    api_key = _redeem_student_key(client, session["invite_code"])

    keyed = client.get(
        "/extension/chat-language-models",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    assert keyed.status_code == 200
    ids = [model["id"] for model in keyed.json()[0]["models"]]
    assert ids == ["vcr-auto"]
    assert keyed.json()[0]["models"][0]["url"] == VCROUTER_STENCIL["url"]
    assert "sitting-only" not in keyed.text

    allowed = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "ollama_cloud@minimax-m3:cloud", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert allowed.status_code == 200
    blocked = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openrouter@minimax/minimax-m3", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert blocked.status_code == 403


def test_empty_document_means_zero_chat_models_on_keyed_get_and_v1(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    emptied = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher["id"]),
        json={"session_chat_language_models": []},
    )
    assert emptied.status_code == 200
    assert emptied.json()["session_chat_language_models"][0]["models"] == []
    api_key = _redeem_student_key(client, session["invite_code"])

    keyed = client.get(
        "/extension/chat-language-models",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    assert [model["id"] for model in keyed.json()[0]["models"]] == ["vcr-auto"]

    blocked = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "ollama_cloud@minimax-m3:cloud", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "model_not_allowed"


def test_student_chat_lists_omit_decision_model_and_chat_rejects_it(tmp_path):
    api_gateway = FakeLLMGateway()
    api_gateway.models_response = {
        "object": "list",
        "data": [
            {"id": "openrouter@typesafe/jev-1.13", "name": "Jev"},
            {"id": "openrouter@~typesafe/jev-latest", "name": "Jev Latest"},
            {"id": "openrouter@minimax/minimax-m3", "name": "Minimax"},
        ],
    }
    client, repo, _ = _client(tmp_path, api_gateway=api_gateway)
    teacher, klass, session = _owner_session(repo)
    document = [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [
                {"id": "openrouter@typesafe/jev-1.13", "name": "Jev", "decisionShelf": True},
                {"id": "openrouter@~typesafe/jev-latest", "name": "Jev Latest", "decisionShelf": True},
                {"id": "openrouter@black-forest-labs/flux.2-pro", "name": "Flux", "imageShelf": True},
                {"id": "openai@gpt-4o-mini-tts", "name": "TTS", "speechShelf": True},
                {"id": "openrouter@minimax/minimax-m3", "name": "Minimax"},
            ],
        }
    ]
    saved = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher["id"]),
        json={"session_chat_language_models": document},
    )
    assert saved.status_code == 200
    assert saved.json()["decision_model"] == ""
    teacher_ids = [
        model["id"] for model in saved.json()["session_chat_language_models"][0]["models"]
    ]
    assert "openrouter@typesafe/jev-1.13" in teacher_ids
    api_key = _redeem_student_key(client, session["invite_code"])

    keyed = client.get(
        "/extension/chat-language-models",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    assert keyed.status_code == 200
    keyed_ids = [model["id"] for model in keyed.json()[0]["models"]]
    assert keyed_ids == ["vcr-auto"]

    client.cookies.clear()
    public = client.get("/extension/chat-language-models")
    assert public.status_code == 401

    models = client.get("/v1/models", headers={"Authorization": f"Bearer {api_key}"})
    listed = [item["id"] for item in models.json()["data"]]
    assert listed == ["vcr-auto"]
    assert "openrouter@typesafe/jev-1.13" not in listed
    assert "openrouter@~typesafe/jev-latest" not in listed
    assert "openrouter@black-forest-labs/flux.2-pro" not in listed
    assert "openai@gpt-4o-mini-tts" not in listed

    blocked = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openrouter@typesafe/jev-1.13", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "model_not_allowed"

    blocked_responses = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openrouter@~typesafe/jev-latest", "input": "hi"},
    )
    assert blocked_responses.status_code == 403
    assert blocked_responses.json()["error"]["code"] == "model_not_allowed"

    allowed = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "openrouter@minimax/minimax-m3", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert allowed.status_code == 200


def _full_catalog(client, repo) -> dict:
    teacher, _, _ = _owner_session(repo)
    response = client.get("/teacher/upstream-model-catalog/full", cookies=_portal_cookie(repo, teacher["id"]))
    assert response.status_code == 200
    return response.json()


def test_each_openrouter_list_gives_its_own_feature(tmp_path):
    lists = {
        "text": ("minimax/minimax-m3", "textShelf"),
        "decisions": ("~typesafe/jev-latest", "decisionShelf"),
        "image": ("black-forest-labs/flux.2-pro", "imageShelf"),
        "embeddings": ("openai/text-embedding-3-small", "embeddingsShelf"),
        "speech": ("openai/gpt-4o-mini-tts", "speechShelf"),
        "transcription": ("openai/whisper-large-v3", "speechTranscriptionShelf"),
    }
    gateway = _catalog_gateway()
    gateway.gateways["openrouter"].models_by_modality = {
        kind: {"object": "list", "data": [{"id": model_id, "name": kind}]} for kind, (model_id, _) in lists.items()
    }
    client, repo, _ = _client(tmp_path, llm_gateway=gateway, providers=_classroom_providers())

    models = _full_catalog(client, repo)["models"]

    assert {item["id"]: item["features"] for item in models if item["provider"] == "openrouter"} == {
        f"openrouter@{model_id}": [feature] for model_id, feature in lists.values()
    }


def test_non_openrouter_shelf_check_is_saved(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    cookies = _portal_cookie(repo, teacher["id"])
    for flag in ("imageShelf", "decisionShelf"):
        saved = client.patch(
            f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
            cookies=cookies,
            json={
                "session_chat_language_models": [
                    {
                        "name": "VCRouter",
                        "vendor": "customendpoint",
                        "models": [
                            {
                                "id": "openai@gpt-4o",
                                "name": "GPT-4o",
                                flag: True,
                            }
                        ],
                    }
                ]
            },
        )
        assert saved.status_code == 200
        assert saved.json()["session_chat_language_models"][0]["models"][0][flag] is True


def test_one_model_id_cannot_sit_on_two_shelves(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    rejected = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher["id"]),
        json={
            "session_chat_language_models": [
                {
                    "name": "VCRouter",
                    "vendor": "customendpoint",
                    "models": [
                        {
                            "id": "openrouter@black-forest-labs/flux.2-pro",
                            "name": "Flux",
                            "decisionShelf": True,
                            "imageShelf": True,
                        }
                    ],
                }
            ]
        },
    )
    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "一個 Model ID 只能屬於一個架"


def test_session_chat_language_models_accept_openrouter_jev_ids(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher, klass, session = _owner_session(repo)
    saved = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher["id"]),
        json={
            "session_chat_language_models": [
                {
                    "name": "VCRouter",
                    "vendor": "customendpoint",
                    "models": [{"id": "openrouter@typesafe/jev-1.13", "name": "Jev"}],
                }
            ]
        },
    )
    assert saved.status_code == 200
    ids = [model["id"] for model in saved.json()["session_chat_language_models"][0]["models"]]
    assert ids == ["openrouter@typesafe/jev-1.13"]


class _AllChatProvidersFailedGateway:
    async def models(self, *, output_modalities: str | None = None):
        return {
            "object": "list",
            "data": [{"id": "openai@gpt-4o-mini-tts", "provider": "openai", "name": "tts"}],
            "provider_errors": {
                "ollama_cloud": "timeout",
                "openrouter": "timeout",
            },
        }


def test_the_catalog_names_each_provider_that_fails(tmp_path):
    client, repo, _ = _client(
        tmp_path,
        llm_gateway=_AllChatProvidersFailedGateway(),
        providers=_classroom_providers(),
    )

    catalog = _full_catalog(client, repo)

    assert sorted(catalog["unread_providers"]) == ["ollama_cloud", "openrouter"]
    assert [item["id"] for item in catalog["models"]] == ["openai@gpt-4o-mini-tts"]


def test_catalog_fetch_failure_does_not_clear_stored_rows(tmp_path):
    client, repo, _ = _client(
        tmp_path,
        llm_gateway=_FailingModelsGateway(),
        providers=_classroom_providers(),
    )
    teacher, klass, session = _owner_session(repo)
    cookies = _portal_cookie(repo, teacher["id"])
    stored = client.get(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
    )
    assert stored.status_code == 200
    assert stored.json()["session_chat_language_models"] == load_vans_template()

    catalog = client.get("/teacher/upstream-model-catalog/full", cookies=cookies)
    assert catalog.status_code == 200
    assert sorted(catalog.json()["unread_providers"]) == ["ollama_cloud", "openai", "openrouter"]
    assert catalog.json()["models"] == []
    assert stored.json()["session_chat_language_models"][0]["models"]


def test_portal_session_row_opens_the_model_settings_page(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert "session-layout" in html
    assert 'id="modelSettingsPage"' in html
    assert "openModelSettings('${classId}/${session.id}')" in html
    assert "session_chat_language_models" in html
    assert 'id="sessionChatModelsJson"' not in html
