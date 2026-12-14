from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.lobby_use_case import LobbyHostUseCase
from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.lobby.registry import ConnectionHub, RoomRegistry
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.lobby_router import create_lobby_router
from src.presentation.fastapi.routers.portal_router import create_portal_router


def _settings(tmp_path: Path) -> RouterSettings:
    return RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@school.edu",),
            session_secret="test-session-secret",
        ),
    )


def _lobby_client(tmp_path: Path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    portal = PortalUseCase(repo, settings)
    workspace = tmp_path / "lobby"
    registry = RoomRegistry(workspace)
    registry.load_from_disk()
    hub = ConnectionHub()
    lobby = LobbyHostUseCase(workspace, registry, hub)
    app = FastAPI()
    app.include_router(create_portal_router(portal, settings))
    app.include_router(create_lobby_router(lobby, portal, settings))
    return TestClient(app, headers={"Origin": settings.public_url}), repo


def _teacher_cookie(client: TestClient, repo) -> dict[str, str]:
    user = repo.upsert_google_user(email="teacher@school.edu", name="Teacher")
    repo.update_user(user["id"], roles=["teacher"])
    token, _ = repo.create_router_sign_in(user["id"], "Test browser")
    return {"vcr_portal_session": token}


def _student_cookie(client: TestClient, repo) -> dict[str, str]:
    user = repo.upsert_google_user(email="student@gmail.com", name="Student")
    token, _ = repo.create_router_sign_in(user["id"], "Test browser")
    return {"vcr_portal_session": token}


def test_lobby_page_requires_teacher(tmp_path):
    client, repo = _lobby_client(tmp_path)
    assert client.get("/lobby").status_code == 401
    assert client.get("/lobby", cookies=_student_cookie(client, repo)).status_code == 403
    response = client.get("/lobby", cookies=_teacher_cookie(client, repo))
    assert response.status_code == 200
    assert "Agent Lobby" in response.text or "Agent" in response.text
    assert 'class="nav-wordmark"' in response.text
    assert 'class="nav-brand-v"' in response.text
    assert "<img" not in response.text
    assert '<link rel="icon" href="/portal/static/brand-icon.svg"' in response.text
    assert "fa-route" not in response.text
    assert 'class="nav-theme-toggle"' in response.text
    assert "portal-theme" in response.text


def test_lobby_rejects_legacy_user_id_cookie(tmp_path):
    client, repo = _lobby_client(tmp_path)
    teacher = repo.upsert_google_user(email="teacher@school.edu", name="Teacher")
    repo.update_user(teacher["id"], roles=["teacher"])

    response = client.get(
        "/lobby/api/rooms",
        cookies={"session_user_id": str(teacher["id"])},
    )

    assert response.status_code == 401


def test_lobby_mutation_rejects_cross_site_origin(tmp_path):
    client, repo = _lobby_client(tmp_path)
    response = client.post(
        "/lobby/api/rooms",
        json={"room_id": "ROOM-EVIL"},
        cookies=_teacher_cookie(client, repo),
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403


def test_create_and_list_rooms_creator_only(tmp_path):
    client, repo = _lobby_client(tmp_path)
    teacher_cookies = _teacher_cookie(client, repo)
    other = repo.upsert_google_user(email="other@school.edu", name="Other")
    repo.update_user(other["id"], roles=["teacher"])

    create = client.post("/lobby/api/rooms", json={"room_id": "ROOM-A"}, cookies=teacher_cookies)
    assert create.status_code == 200

    listed = client.get("/lobby/api/rooms", cookies=teacher_cookies)
    assert listed.status_code == 200
    assert [r["room_id"] for r in listed.json()["items"]] == ["ROOM-A"]

    other_token, _ = repo.create_router_sign_in(other["id"], "Test browser")
    other_list = client.get("/lobby/api/rooms", cookies={"vcr_portal_session": other_token})
    assert other_list.json()["items"] == []


def test_host_actions_return_401_after_the_portal_session_stops(tmp_path):
    client, repo = _lobby_client(tmp_path)
    teacher_cookies = _teacher_cookie(client, repo)
    assert client.post("/lobby/api/rooms", json={"room_id": "ROOM-A"}, cookies=teacher_cookies).status_code == 200
    teacher = repo.upsert_google_user(email="teacher@school.edu", name="Teacher")
    old_token, _ = repo.create_router_sign_in(
        teacher["id"], "Test browser", now=datetime.now(UTC) - timedelta(hours=2, seconds=1)
    )
    old_cookies = {"vcr_portal_session": old_token}

    responses = [
        client.get("/lobby/api/rooms", cookies=old_cookies),
        client.post("/lobby/api/rooms", json={"room_id": "ROOM-B"}, cookies=old_cookies),
        client.get("/lobby/api/rooms/ROOM-A", cookies=old_cookies),
        client.patch("/lobby/api/rooms/ROOM-A/config", json={}, cookies=old_cookies),
        client.post("/lobby/api/rooms/ROOM-A/start", cookies=old_cookies),
        client.post("/lobby/api/rooms/ROOM-A/broadcast", json={"text": "hi"}, cookies=old_cookies),
        client.delete("/lobby/api/rooms/ROOM-A", cookies=old_cookies),
    ]

    assert [response.status_code for response in responses] == [401] * len(responses)


def test_admin_sees_all_rooms(tmp_path):
    client, repo = _lobby_client(tmp_path)
    teacher_cookies = _teacher_cookie(client, repo)
    client.post("/lobby/api/rooms", json={"room_id": "ROOM-X"}, cookies=teacher_cookies)

    admin = repo.upsert_google_user(email="admin@school.edu", name="Admin")
    admin_token, _ = repo.create_router_sign_in(admin["id"], "Test browser")
    admin_list = client.get("/lobby/api/rooms", cookies={"vcr_portal_session": admin_token})
    assert admin_list.status_code == 200
    assert [r["room_id"] for r in admin_list.json()["items"]] == ["ROOM-X"]


def test_portal_css_served(tmp_path):
    client, _ = _lobby_client(tmp_path)
    response = client.get("/portal/static/portal.css")
    assert response.status_code == 200
    assert "--accent:" in response.text


def _legacy_teacher_cookie(tmp_path: Path, repo) -> dict[str, str]:
    """A teacher named only by the legacy users.role column: no teacher Standing (ADR 0113)."""
    import sqlite3

    user = repo.upsert_google_user(email="legacy@example.com", name="Legacy")
    repo.update_user(user["id"], role="teacher")
    token, _ = repo.create_router_sign_in(user["id"], "Test browser")
    with sqlite3.connect(tmp_path / "router.db") as conn:
        conn.execute("DELETE FROM user_roles WHERE user_id = ?", (user["id"],))
    return {"vcr_portal_session": token}


def test_lobby_host_needs_a_teacher_or_admin_standing_from_the_role_table(tmp_path):
    client, repo = _lobby_client(tmp_path)
    cookies = _legacy_teacher_cookie(tmp_path, repo)

    assert client.get("/lobby", cookies=cookies).status_code == 403
    assert client.get("/lobby/api/rooms", cookies=cookies).status_code == 403
    assert client.post("/lobby/api/rooms", json={"room_id": "ROOM-L"}, cookies=cookies).status_code == 403


def test_lobby_host_websocket_needs_a_teacher_or_admin_standing(tmp_path):
    from starlette.websockets import WebSocketDisconnect

    client, repo = _lobby_client(tmp_path)
    teacher_cookies = _teacher_cookie(client, repo)
    assert client.post("/lobby/api/rooms", json={"room_id": "ROOM-W"}, cookies=teacher_cookies).status_code == 200
    client.cookies.update(teacher_cookies)
    with client.websocket_connect("/lobby/admin/ws/ROOM-W", headers={"Origin": "http://testserver"}):
        pass
    teacher = repo.get_user_by_email("teacher@school.edu")
    import sqlite3

    with sqlite3.connect(tmp_path / "router.db") as conn:
        conn.execute("DELETE FROM user_roles WHERE user_id = ?", (teacher["id"],))
    # Deleting role rows directly does not revoke the Router Sign-in, so only Standing stops it.
    client.cookies.update(teacher_cookies)

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/lobby/admin/ws/ROOM-W", headers={"Origin": "http://testserver"}) as ws:
            ws.receive_text()
