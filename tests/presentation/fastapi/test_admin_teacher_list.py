"""An admin reads the list of teachers, and the Classes of one of them (VC-704)."""

from dataclasses import dataclass, field

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.routers.portal_router import create_portal_router


@dataclass
class World:
    client: TestClient
    repo: SqliteRouterRepository
    users: dict[str, dict] = field(default_factory=dict)

    def add(self, who: str, roles: list[str], name: str | None = None) -> int:
        user = self.repo.upsert_google_user(f"{who}@example.com", name or who)
        self.repo.update_user(user["id"], roles=roles)
        self.users[who] = user
        return user["id"]

    def get(self, who: str, path: str, **params):
        token, _ = self.repo.create_router_sign_in(self.users[who]["id"], "Test browser")
        return self.client.get(path, params=params, cookies={"vcr_portal_session": token})

    def teachers(self) -> dict[str, dict]:
        answer = self.get("admin", "/admin/teachers")
        assert answer.status_code == 200, answer.text
        return {item["email"].split("@")[0]: item for item in answer.json()["items"]}

    def class_names(self, who: str, **params) -> list[str]:
        answer = self.get(who, "/teacher/classes", **params)
        assert answer.status_code == 200, answer.text
        return [item["name"] for item in answer.json()["items"]]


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
    made = World(TestClient(app, headers={"Origin": "http://testserver"}), repo)
    made.add("admin", ["admin"])
    made.add("owner", ["teacher"])
    made.add("student", ["student"])
    repo.create_class(made.users["owner"]["id"], "AI 素養", None)
    repo.create_class(made.users["admin"]["id"], "管理員的課", None)
    return made


def test_the_list_has_teachers_and_admins_also_without_a_class_and_no_students(world):
    new_teacher = world.add("new", ["teacher", "student"], name="新老師")

    teachers = world.teachers()

    assert set(teachers) == {"admin", "owner", "new"}
    assert teachers["new"] == {
        "id": new_teacher,
        "name": "新老師",
        "email": "new@example.com",
        "can_create_class": True,
    }
    assert teachers["admin"]["can_create_class"] is True


def test_a_former_teacher_is_in_the_list_only_while_they_own_a_class(world):
    world.add("former", ["teacher"])
    world.repo.create_class(world.users["former"]["id"], "舊課", None)
    world.repo.update_user(world.users["former"]["id"], roles=["student"])
    world.add("left", ["teacher"])
    world.repo.update_user(world.users["left"]["id"], roles=["student"])

    teachers = world.teachers()

    assert teachers["former"]["can_create_class"] is False
    assert "left" not in teachers


def test_a_suspended_teacher_has_no_standing(world):
    world.add("gone", ["teacher"])
    world.repo.update_user(world.users["gone"]["id"], status="inactive")
    world.repo.update_user(world.users["owner"]["id"], status="inactive")

    teachers = world.teachers()

    assert "gone" not in teachers
    assert teachers["owner"]["can_create_class"] is False


def test_only_an_admin_reads_the_teacher_list(world):
    for who in ("owner", "student"):
        assert world.get(who, "/admin/teachers").status_code == 403


def test_an_admin_reads_the_classes_of_the_teacher_in_teacher_id(world):
    world.add("new", ["teacher"])

    assert world.class_names("admin", teacher_id=world.users["owner"]["id"]) == ["AI 素養"]
    assert world.class_names("admin", teacher_id=world.users["new"]["id"]) == []


def test_without_teacher_id_everyone_gets_their_own_classes(world):
    assert world.class_names("admin") == ["管理員的課"]
    assert world.class_names("owner") == ["AI 素養"]
    assert world.class_names("owner", teacher_id=world.users["owner"]["id"]) == ["AI 素養"]


def test_a_person_who_is_not_an_admin_gets_403_for_the_teacher_id_of_another_person(world):
    for who in ("owner", "student"):
        answer = world.get(who, "/teacher/classes", teacher_id=world.users["admin"]["id"])
        assert answer.status_code == 403
        assert "items" not in answer.json()
    # A student gets no list with their own id.
    own = world.get("student", "/teacher/classes", teacher_id=world.users["student"]["id"])
    assert own.status_code == 403
