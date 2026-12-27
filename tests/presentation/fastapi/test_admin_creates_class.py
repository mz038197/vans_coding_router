"""An admin creates a Class for the teacher that they chose (VC-705)."""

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
    ids: dict[str, int] = field(default_factory=dict)

    def add(self, who: str, roles: list[str]) -> None:
        self.ids[who] = self.repo.upsert_google_user(f"{who}@example.com", who)["id"]
        self.repo.update_user(self.ids[who], roles=roles)

    def _cookies(self, who: str) -> dict[str, str]:
        token, _ = self.repo.create_router_sign_in(self.ids[who], "Test browser")
        return {"vcr_portal_session": token}

    def create(self, who: str, **body):
        return self.client.post("/teacher/classes", json={"name": "新課程", **body}, cookies=self._cookies(who))

    def my_classes(self, who: str) -> list[str]:
        answer = self.client.get("/teacher/classes", cookies=self._cookies(who))
        assert answer.status_code == 200, answer.text
        return [item["name"] for item in answer.json()["items"]]

    def every_class(self) -> list[str]:
        answer = self.client.get("/admin/classes", cookies=self._cookies("admin"))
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
    made.add("other_admin", ["admin"])
    made.add("teacher", ["teacher"])
    made.add("new", ["teacher"])
    made.add("student", ["student"])
    return made


def test_a_class_that_an_admin_creates_for_a_teacher_is_in_that_teachers_own_list(world):
    repo_class = world.repo.create_class(world.ids["teacher"], "舊課程", None)

    # One teacher has a Class already. For the other one this is the first.
    for who in ("teacher", "new"):
        answer = world.create("admin", teacher_id=world.ids[who], ends_at="2027-06-30T00:00:00+00:00")
        assert answer.status_code == 200, answer.text
        assert answer.json()["teacher_id"] == world.ids[who]
        assert answer.json()["ends_at"] == "2027-06-30T00:00:00+00:00"

    assert sorted(world.my_classes("teacher")) == sorted([repo_class["name"], "新課程"])
    assert world.my_classes("new") == ["新課程"]
    assert world.my_classes("admin") == []


def test_an_admin_creates_a_class_for_another_admin(world):
    assert world.create("admin", teacher_id=world.ids["other_admin"]).status_code == 200
    assert world.my_classes("other_admin") == ["新課程"]


def test_a_person_who_is_not_an_admin_gets_403_for_another_person_and_no_class(world):
    for who in ("teacher", "student"):
        for target in ("new", "admin", "student" if who == "teacher" else "teacher"):
            assert world.create(who, teacher_id=world.ids[target]).status_code == 403
    assert world.every_class() == []


def test_the_server_refuses_a_class_for_a_person_with_no_standing_and_says_why(world):
    world.add("former", ["teacher"])
    world.repo.update_user(world.ids["former"], roles=["student"])
    world.add("suspended", ["teacher"])
    world.repo.update_user(world.ids["suspended"], status="inactive")

    for target in (world.ids["student"], world.ids["former"], world.ids["suspended"], 99999):
        answer = world.create("admin", teacher_id=target)
        assert answer.status_code == 400
        assert answer.json()["detail"] == "這個人現在不是老師，不能替他開課程"
    assert world.every_class() == []


def test_a_class_with_no_teacher_id_or_with_the_persons_own_id_is_their_own(world):
    for who in ("teacher", "admin"):
        assert world.create(who).status_code == 200
        assert world.create(who, teacher_id=world.ids[who]).status_code == 200
        assert world.my_classes(who) == ["新課程", "新課程"]
    assert world.create("student").status_code == 403
    assert world.create("student", teacher_id=world.ids["student"]).status_code == 403
