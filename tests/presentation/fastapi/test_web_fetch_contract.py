"""Web Fetch reads named pages through the search provider, under the Web Search switch (ADR-0099)."""

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fakes import FakeLLMGateway, FakeRequestLogger, FakeWebFetch, FakeWebSearch
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.application.use_cases.portal_use_case import PortalUseCase
from src.domain.errors import ServiceUnavailableError, UpstreamServiceError
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.middleware.api_key_middleware import ApiKeyMiddleware
from src.presentation.fastapi.routers.api_router import create_api_router
from src.presentation.fastapi.routers.portal_router import create_portal_router

NO_FETCH_KEY = object()
PAGE = "https://example.com/a"
OTHER = "https://example.org/b"
BODY = {"urls": [PAGE]}


def _settings(tmp_path) -> RouterSettings:
    return RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(teacher_domain="school.edu", session_secret="test-secret"),
    )


def _app_client(tmp_path, web_fetch=None):
    """The API and the Portal on one app, with the fetch backend swapped for a fake."""
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    fetch = None if web_fetch is NO_FETCH_KEY else (web_fetch or FakeWebFetch())
    api_use_case = ApiUseCase(
        gateway=FakeLLMGateway(),
        api_key_repo=repo,
        logger=FakeRequestLogger(),
        web_search_backend=FakeWebSearch(),
        web_fetch_backend=fetch,
    )
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(ApiKeyMiddleware, auth_use_case=AuthUseCase(api_key_repo=repo))
    app.include_router(create_api_router(api_use_case))
    app.include_router(create_portal_router(PortalUseCase(repo, settings), settings))
    client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://testserver"})
    return client, repo, fetch


def _teacher(repo):
    return repo.upsert_google_user("teacher@school.edu", "Teacher")


def _personal_headers(repo):
    return {"Authorization": f"Bearer {repo.issue_long_lived_key(_teacher(repo)['id'])}"}


def test_personal_api_key_fetch_answers_each_page_as_markdown(tmp_path):
    client, repo, fetch = _app_client(tmp_path)

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE, OTHER]})

    assert response.status_code == 200
    assert response.json() == {
        "results": [
            {"url": PAGE, "ok": True, "text": f"# {PAGE}\n\n頁面內文", "truncated": False, "error": None},
            {"url": OTHER, "ok": True, "text": f"# {OTHER}\n\n頁面內文", "truncated": False, "error": None},
        ]
    }
    assert fetch.calls == [([PAGE, OTHER], None)]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"urls": []},
        {"urls": [PAGE, OTHER, "https://example.net/c", "https://example.net/d"]},
        {"urls": PAGE},
        {"urls": [42]},
        {"urls": ["   "]},
        {"urls": ["example.com/no-scheme"]},
        {"urls": ["ftp://example.com/file"]},
        {"urls": ["https://"]},
        {"urls": ["https://example.com/" + "x" * 2048]},
    ],
)
def test_fetch_refuses_a_bad_address_list(tmp_path, body):
    client, repo, fetch = _app_client(tmp_path)

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json=body)

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert response.json()["error"]["code"] == "invalid_urls"
    assert response.json()["error"]["param"] == "urls"
    assert fetch.calls == []


@pytest.mark.parametrize("query", ["", "   ", 42, "x" * 1001])
def test_fetch_refuses_a_bad_query(tmp_path, query):
    client, repo, fetch = _app_client(tmp_path)

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE], "query": query})

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert response.json()["error"]["code"] == "invalid_query"
    assert response.json()["error"]["param"] == "query"
    assert fetch.calls == []


def test_fetch_accepts_three_addresses_and_a_query(tmp_path):
    client, repo, fetch = _app_client(tmp_path)
    urls = [PAGE, OTHER, "http://example.net/c?q=1"]

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": urls, "query": "營業時間"})

    assert response.status_code == 200
    assert [page["url"] for page in response.json()["results"]] == urls
    assert fetch.calls == [(urls, "營業時間")]


@pytest.mark.parametrize("content", [b"{not json", json.dumps([PAGE]).encode()])
def test_fetch_refuses_a_body_that_is_not_a_json_object(tmp_path, content):
    client, repo, fetch = _app_client(tmp_path)

    response = client.post(
        "/v1/fetch",
        headers={**_personal_headers(repo), "Content-Type": "application/json"},
        content=content,
    )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert response.json()["error"]["code"] == "invalid_json_body"
    assert fetch.calls == []
