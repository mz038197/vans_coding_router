"""An admin works in the Class of another teacher as its owner does (VC-703)."""

from dataclasses import dataclass, field

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.portal_use_case import PortalUseCase
from src.domain.entities.auth import AuthContext
from src.domain.session_model_allowlist import template_model_ids
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.routers.portal_router import create_portal_router

_NEW_SESSION = {
    "name": "第二堂",
    "session_at": "2026-06-21T14:00:00+00:00",
    "expires_at": "2026-06-21T17:30:00+00:00",
}


def _template(model_id: str) -> list[dict]:
    return [
        {
            "name": "VansRouter",
            "vendor": "customoai",
            "apiKey": "x",
            "apiType": "chat-completions",
            "models": [{"id": model_id, "name": model_id, "url": "https://router/v1", "toolCalling": True}],
        }
    ]


@dataclass
class World:
    """An owner with one Class, one Class Session and one student, an admin, and another teacher."""

    client: TestClient
    repo: SqliteRouterRepository
    users: dict[str, dict]
    klass: dict
    session: dict
    student_context: AuthContext
    cookies: dict[str, dict[str, str]] = field(default_factory=dict)

    def request(self, who: str, method: str, path: str, **kwargs):
        if who not in self.cookies:
            token, _ = self.repo.create_router_sign_in(self.users[who]["id"], "Test browser")
            self.cookies[who] = {"vcr_portal_session": token}
        return self.client.request(method, path, cookies=self.cookies[who], **kwargs)

    def get(self, who: str, path: str, **params):
        return self.request(who, "GET", path, params=params)

    def class_path(self, rest: str) -> str:
        return f"/teacher/classes/{self.klass['id']}/{rest}"

    def log(self, text: str, context: AuthContext | None = None) -> None:
        self.repo.log_prompt(
            context or self.student_context,
            text,
            text,
            "fake-model",
            "ok",
            None,
            message_preview=text,
            api_endpoint="/v1/chat/completions",
            messages_json=f'[{{"role":"user","content":"{text}"}}]',
        )


@pytest.fixture
def world(tmp_path) -> World:
    settings = RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(session_secret="test-session-secret"),
    )
    repo = SqliteRouterRepository(settings.database.path, settings)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(create_portal_router(PortalUseCase(repo, settings), settings))

    names = ("owner", "admin", "other", "student")
    users = {name: repo.upsert_google_user(f"{name}@example.com", name) for name in names}
    repo.update_user(users["owner"]["id"], roles=["teacher"])
    repo.update_user(users["other"]["id"], roles=["teacher"])
    repo.update_user(users["admin"]["id"], roles=["admin"])
    klass = repo.create_class(users["owner"]["id"], "AI 素養", None)
    session = repo.create_class_session(klass["id"], users["owner"]["id"], "第一堂")
    key = repo.redeem_invite(session["invite_code"], users["student"]["id"])["api_key"]
    context = repo.verify_api_key_context(key)
    assert context is not None
    client = TestClient(app, headers={"Origin": "http://testserver"})
    return World(client, repo, users, klass, session, context)


def test_admin_adds_a_class_session_to_the_class_of_another_teacher(world):
    for who, model_id in (("owner", "openrouter@owner-model"), ("admin", "openrouter@admin-model")):
        saved = world.request(who, "PUT", "/teacher/router-model-template", json={"router_model_template": _template(model_id)})
        assert saved.status_code == 200, saved.text

    created = world.request("admin", "POST", world.class_path("sessions"), json=_NEW_SESSION)

    assert created.status_code == 200, created.text
    assert created.json()["class_id"] == world.klass["id"]
    assert created.json()["created_by"] == world.users["admin"]["id"]
    listed = world.get("owner", world.class_path("sessions")).json()["items"]
    [added] = [item for item in listed if item["name"] == "第二堂"]
    assert template_model_ids(added["session_chat_language_models"]) == ["openrouter@owner-model"]


def test_owner_still_adds_a_class_session_and_another_teacher_cannot(world):
    refused = world.request("other", "POST", world.class_path("sessions"), json=_NEW_SESSION)
    assert refused.status_code == 403
    assert len(world.get("owner", world.class_path("sessions")).json()["items"]) == 1

    created = world.request("owner", "POST", world.class_path("sessions"), json=_NEW_SESSION)
    assert created.status_code == 200
    assert created.json()["created_by"] == world.users["owner"]["id"]


def test_a_teacher_who_adds_a_session_to_a_missing_class_still_gets_403(world):
    assert world.request("other", "POST", "/teacher/classes/999999/sessions", json=_NEW_SESSION).status_code == 403


def test_admin_reads_the_same_classroom_prompt_logs_as_the_owner(world):
    world.log("apple question")
    world.log("banana question")
    path = world.class_path("prompt-logs")

    for params, expected in (
        ({}, {"apple question", "banana question"}),
        ({"keyword": "apple"}, {"apple question"}),
        ({"session_id": world.session["id"], "resource_type": "text"}, {"apple question", "banana question"}),
        ({"end_at": "2020-01-01T00:00:00+00:00"}, set()),
    ):
        owner, admin = world.get("owner", path, **params), world.get("admin", path, **params)
        assert admin.status_code == 200, admin.text
        assert {item["message_preview"] for item in admin.json()["items"]} == expected
        assert admin.json() == owner.json()


def test_admin_reads_the_same_single_classroom_prompt_log_as_the_owner(world):
    world.log("apple question")
    [item] = world.get("owner", world.class_path("prompt-logs")).json()["items"]
    path = world.class_path(f"prompt-logs/{item['id']}")

    admin = world.get("admin", path)

    assert admin.status_code == 200, admin.text
    assert admin.json()["messages"] == [{"role": "user", "content": "apple question"}]
    assert admin.json() == world.get("owner", path).json()


@pytest.mark.parametrize("who", ["owner", "admin"])
def test_a_prompt_log_of_a_different_class_gives_404(world, who):
    world.log("apple question")
    [item] = world.get("owner", world.class_path("prompt-logs")).json()["items"]
    second = world.repo.create_class(world.users["owner"]["id"], "另一門課", None)

    assert world.get(who, f"/teacher/classes/{second['id']}/prompt-logs/{item['id']}").status_code == 404
    assert world.get(who, f"/teacher/classes/{second['id']}/prompt-logs").json()["items"] == []


def test_admin_reads_the_same_token_usage_as_the_owner(world):
    world.repo.record_token_usage(world.student_context, "fake-model", "/v1/chat/completions", 10, 5, 15)

    admin = world.get("admin", world.class_path("usage"))

    assert admin.status_code == 200, admin.text
    [member] = admin.json()["items"]
    assert (member["user_id"], member["total_tokens"]) == (world.users["student"]["id"], 15)
    assert admin.json() == world.get("owner", world.class_path("usage")).json()


def _read_paths(world: World) -> list[str]:
    world.log("apple question")
    [item] = world.get("owner", world.class_path("prompt-logs")).json()["items"]
    return [world.class_path(rest) for rest in ("prompt-logs", f"prompt-logs/{item['id']}", "usage")]


def test_another_teacher_cannot_read_the_logs_or_the_usage(world):
    for path in _read_paths(world):
        assert world.get("other", path).status_code == 403, path
        assert world.get("owner", path).status_code == 200, path


@pytest.mark.parametrize("roles_after", [["teacher"], ["student"]])
def test_a_user_who_is_no_longer_an_admin_is_refused_at_the_next_request(world, roles_after):
    paths = _read_paths(world)
    for path in paths:
        assert world.get("admin", path).status_code == 200, path
    assert world.request("admin", "POST", world.class_path("sessions"), json=_NEW_SESSION).status_code == 200

    world.repo.update_user(world.users["admin"]["id"], roles=roles_after)

    # The role change ends the sign-in (401). After a new sign-in, the role table refuses the user (403).
    for refused in (401, 403):
        for path in paths:
            assert world.get("admin", path).status_code == refused, path
        added = world.request("admin", "POST", world.class_path("sessions"), json=_NEW_SESSION)
        assert added.status_code == refused
        world.cookies.pop("admin")


def test_admin_cannot_read_the_personal_prompt_log_of_another_user(world):
    owner = world.users["owner"]
    world.log("private work", AuthContext(user_id=owner["id"], email=owner["email"], name=owner["name"]))
    [item] = world.get("owner", "/me/prompt-logs").json()["items"]

    assert world.get("admin", "/me/prompt-logs").json()["items"] == []
    assert world.get("admin", f"/me/prompt-logs/{item['id']}").status_code == 404
    assert world.get("admin", world.class_path("prompt-logs")).json()["items"] == []
    assert world.get("admin", world.class_path(f"prompt-logs/{item['id']}")).status_code == 404
