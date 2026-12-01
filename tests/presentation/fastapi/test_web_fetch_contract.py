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
from src.infrastructure.search.tavily_web_fetch import TavilyWebFetch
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


def test_fetch_with_a_bad_address_and_a_bad_query_refuses_the_addresses_first(tmp_path):
    client, repo, fetch = _app_client(tmp_path)

    response = client.post(
        "/v1/fetch", headers=_personal_headers(repo), json={"query": "", "urls": ["ftp://example.com/file"]}
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_urls"
    assert response.json()["error"]["message"] == "urls 必須是 1 到 3 個 http 或 https 的完整網址"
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


def _sitting(client, repo):
    """A teacher opens a sitting through the Portal and a student redeems its invite."""
    teacher = _teacher(repo)
    token, _ = repo.create_portal_session(teacher["id"], "Test browser")
    cookies = {"vcr_portal_session": token}
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    created = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    assert created.status_code == 200
    session = created.json()
    student = repo.upsert_google_user("student@gmail.com", "Student")
    redeem = repo.redeem_invite(session["invite_code"], student["id"])
    headers = {"Authorization": f"Bearer {redeem['api_key']}"}
    return teacher, klass, session, cookies, headers


def _set_web_search(client, klass, session, cookies, enabled: bool):
    response = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
        json={"web_search_enabled": enabled},
    )
    assert response.status_code == 200
    return response.json()


def test_classroom_api_key_fetch_follows_the_web_search_switch(tmp_path):
    client, repo, fetch = _app_client(tmp_path)
    _teacher_row, klass, session, cookies, headers = _sitting(client, repo)
    assert not session["web_search_enabled"]

    blocked = client.post("/v1/fetch", headers=headers, json=BODY)
    assert blocked.status_code == 403
    assert blocked.json() == {
        "error": {
            "message": "此課堂未開放網路搜尋與讀取",
            "type": "invalid_request_error",
            "param": None,
            "code": "web_fetch_disabled",
        }
    }
    assert fetch.calls == []

    _set_web_search(client, klass, session, cookies, True)
    opened = client.post("/v1/fetch", headers=headers, json=BODY)
    assert opened.status_code == 200
    assert opened.json()["results"][0]["ok"] is True

    _set_web_search(client, klass, session, cookies, False)
    closed = client.post("/v1/fetch", headers=headers, json=BODY)
    assert closed.status_code == 403
    assert closed.json()["error"]["code"] == "web_fetch_disabled"
    assert fetch.calls == [([PAGE], None)]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer vcr_sk_not-a-key"}])
def test_fetch_without_a_valid_key_is_refused(tmp_path, headers):
    client, _repo, fetch = _app_client(tmp_path)

    response = client.post("/v1/fetch", headers=headers, json=BODY)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert fetch.calls == []


def test_fetch_is_unavailable_when_no_provider_key_is_configured(tmp_path):
    client, repo, _fetch = _app_client(tmp_path, web_fetch=NO_FETCH_KEY)

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json=BODY)

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "message": "網路讀取目前無法使用",
            "type": "server_error",
            "param": None,
            "code": "web_fetch_unavailable",
        }
    }


def test_a_switched_off_sitting_is_refused_before_a_missing_provider_key(tmp_path):
    client, repo, _fetch = _app_client(tmp_path, web_fetch=NO_FETCH_KEY)
    _teacher_row, _klass, _session, _cookies, headers = _sitting(client, repo)

    response = client.post("/v1/fetch", headers=headers, json=BODY)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "web_fetch_disabled"


def test_fetch_backend_failure_uses_the_upstream_failure_shape(tmp_path):
    fetch = FakeWebFetch()
    client, repo, _fetch = _app_client(tmp_path, web_fetch=fetch)
    headers = _personal_headers(repo)

    fetch.error = UpstreamServiceError(status_code=500, backend="tavily", body={"error": "extract exploded"})
    failed = client.post("/v1/fetch", headers=headers, json=BODY)
    assert failed.status_code == 500
    assert failed.json() == {
        "error": {"message": "extract exploded", "type": "server_error", "param": None, "code": None}
    }

    fetch.error = UpstreamServiceError(status_code=401, backend="tavily", body={"error": "bad key"})
    refused = client.post("/v1/fetch", headers=headers, json=BODY)
    assert refused.status_code == 502
    assert refused.json()["error"]["code"] == "upstream_authentication_error"
    assert "bad key" not in refused.text

    fetch.error = ServiceUnavailableError("tavily unavailable: request timed out")
    unreachable = client.post("/v1/fetch", headers=headers, json=BODY)
    assert unreachable.status_code == 503
    assert unreachable.json()["error"] == {
        "message": "tavily unavailable: request timed out",
        "type": "server_error",
        "param": None,
        "code": None,
    }


def test_a_page_without_a_query_is_cut_at_twenty_thousand_characters(tmp_path):
    fetch = FakeWebFetch()
    fetch.texts = {PAGE: "長" * 20_001, OTHER: "短" * 20_000}
    client, repo, _fetch = _app_client(tmp_path, web_fetch=fetch)

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE, OTHER]})

    assert response.status_code == 200
    cut, whole = response.json()["results"]
    assert cut["text"] == "長" * 20_000
    assert cut["truncated"] is True
    assert whole["text"] == "短" * 20_000
    assert whole["truncated"] is False


def test_a_page_the_provider_cannot_open_is_answered_as_that_page_failure(tmp_path):
    fetch = FakeWebFetch()
    fetch.failures = {OTHER: "Failed to fetch url"}
    client, repo, _fetch = _app_client(tmp_path, web_fetch=fetch)

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE, OTHER]})

    assert response.status_code == 200
    assert response.json()["results"] == [
        {"url": PAGE, "ok": True, "text": f"# {PAGE}\n\n頁面內文", "truncated": False, "error": None},
        {"url": OTHER, "ok": False, "text": None, "truncated": False, "error": "Failed to fetch url"},
    ]


def test_fetch_has_no_per_minute_limit_and_does_not_spend_the_search_limit(tmp_path):
    client, repo, fetch = _app_client(tmp_path)
    headers = _personal_headers(repo)

    for _ in range(25):
        assert client.post("/v1/fetch", headers=headers, json=BODY).status_code == 200
    assert len(fetch.calls) == 25

    for _ in range(10):
        assert client.post("/v1/search", headers=headers, json={"queries": ["台中"]}).status_code == 200
    assert client.post("/v1/search", headers=headers, json={"queries": ["台中"]}).status_code == 429


def _student_usage(repo, teacher, klass) -> tuple[int, int]:
    """The student's Token Usage for the Class as (total tokens, request count)."""
    student = repo.upsert_google_user("student@gmail.com", "Student")
    rows = [r for r in repo.class_usage(teacher["id"], klass["id"]) if r["user_id"] == student["id"]]
    if not rows:
        return (0, 0)
    [row] = rows
    return (row["total_tokens"], row["request_count"])


@pytest.mark.parametrize("prompt_logging", [True, False])
def test_a_classroom_fetch_adds_one_token_usage_record_without_tokens(tmp_path, prompt_logging):
    client, repo, _fetch = _app_client(tmp_path)
    teacher, klass, session, cookies, headers = _sitting(client, repo)
    _set_web_search(client, klass, session, cookies, True)
    repo.update_class_session(klass["id"], session["id"], prompt_logging_enabled=prompt_logging)

    assert client.post("/v1/fetch", headers=headers, json={"urls": [PAGE, OTHER]}).status_code == 200

    assert _student_usage(repo, teacher, klass) == (0, 1)


def test_a_classroom_fetch_stores_a_prompt_log_of_addresses_and_page_outcomes(tmp_path):
    fetch = FakeWebFetch()
    fetch.texts = {PAGE: "長" * 25_000}
    fetch.failures = {OTHER: "Failed to fetch url"}
    third = "https://example.net/c"
    client, repo, _fetch = _app_client(tmp_path, web_fetch=fetch)
    teacher, klass, session, cookies, headers = _sitting(client, repo)
    _set_web_search(client, klass, session, cookies, True)

    response = client.post("/v1/fetch", headers=headers, json={"urls": [PAGE, OTHER, third]})

    assert response.status_code == 200
    [log] = repo.list_prompt_logs(teacher["id"], klass["id"])
    assert log["model"] == "web-fetch"
    messages = repo.get_prompt_log(teacher["id"], klass["id"], log["id"])["messages"]
    assert messages == [
        {"role": "user", "content": f"{PAGE}\n{OTHER}\n{third}"},
        {
            "role": "assistant",
            "content": (
                f"{PAGE}\n讀取成功，20000 字（已截斷）\n\n"
                f"{OTHER}\n讀取失敗：Failed to fetch url\n\n"
                f"{third}\n讀取成功，29 字"
            ),
        },
    ]
    stored = json.dumps([log, messages], ensure_ascii=False, default=str)
    assert "頁面內文" not in stored
    assert "長長" not in stored


def test_a_classroom_fetch_with_prompt_logging_off_stores_no_prompt_log(tmp_path):
    client, repo, _fetch = _app_client(tmp_path)
    teacher, klass, session, cookies, headers = _sitting(client, repo)
    _set_web_search(client, klass, session, cookies, True)
    repo.update_class_session(klass["id"], session["id"], prompt_logging_enabled=False)

    assert client.post("/v1/fetch", headers=headers, json=BODY).status_code == 200

    assert repo.list_prompt_logs(teacher["id"], klass["id"]) == []


def test_refused_and_failed_fetches_record_nothing(tmp_path):
    fetch = FakeWebFetch()
    client, repo, _fetch = _app_client(tmp_path, web_fetch=fetch)
    teacher, klass, session, cookies, headers = _sitting(client, repo)

    assert client.post("/v1/fetch", headers=headers, json=BODY).status_code == 403
    _set_web_search(client, klass, session, cookies, True)
    fetch.error = ServiceUnavailableError("tavily unavailable: request timed out")
    assert client.post("/v1/fetch", headers=headers, json=BODY).status_code == 503

    assert repo.list_prompt_logs(teacher["id"], klass["id"]) == []
    assert _student_usage(repo, teacher, klass) == (0, 0)


def test_a_personal_api_key_fetch_is_recorded_like_a_personal_search(tmp_path):
    client, repo, _fetch = _app_client(tmp_path)
    teacher = _teacher(repo)

    assert client.post("/v1/fetch", headers=_personal_headers(repo), json=BODY).status_code == 200

    assert repo.delete_prompt_logs_for_users([teacher["id"]])["deleted_token_usage"] == 1


def _tavily(handler) -> TavilyWebFetch:
    """The Tavily Extract adapter over a transport that never leaves this process."""
    return TavilyWebFetch("tvly-test", transport=httpx.MockTransport(handler))


def test_tavily_extract_is_asked_for_basic_markdown_and_answers_in_request_order(tmp_path):
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "results": [{"url": OTHER, "raw_content": "# B", "images": []}],
                "failed_results": [{"url": PAGE, "error": "Failed to fetch url"}],
                "response_time": 0.5,
            },
        )

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE, OTHER]})

    assert response.status_code == 200
    assert response.json()["results"] == [
        {"url": PAGE, "ok": False, "text": None, "truncated": False, "error": "Failed to fetch url"},
        {"url": OTHER, "ok": True, "text": "# B", "truncated": False, "error": None},
    ]
    [request] = sent
    assert str(request.url) == "https://api.tavily.com/extract"
    assert request.headers["Authorization"] == "Bearer tvly-test"
    assert json.loads(request.content) == {
        "urls": [PAGE, OTHER],
        "extract_depth": "basic",
        "format": "markdown",
    }


def test_tavily_extract_with_a_query_asks_for_three_chunks_per_page(tmp_path):
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [{"url": PAGE, "raw_content": "片段一 [...] 片段二"}]})

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post(
        "/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE], "query": "營業時間"}
    )

    assert response.status_code == 200
    assert response.json()["results"][0]["text"] == "片段一 [...] 片段二"
    assert sent == [
        {
            "urls": [PAGE],
            "extract_depth": "basic",
            "format": "markdown",
            "query": "營業時間",
            "chunks_per_source": 3,
        }
    ]


def test_tavily_extract_answering_under_another_spelling_still_answers_that_page(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"url": PAGE + "/", "raw_content": "# A"}]})

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE, OTHER]})

    assert response.status_code == 200
    assert response.json()["results"] == [
        {"url": PAGE, "ok": True, "text": "# A", "truncated": False, "error": None},
        {"url": OTHER, "ok": False, "text": None, "truncated": False, "error": "提供者沒有回覆這個網址"},
    ]


def test_tavily_extract_answering_two_pages_under_other_spellings_matches_each_by_address(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://example.org:443/b#top", "raw_content": "# B"},
                    {"url": "HTTPS://Example.COM/a/", "raw_content": "# A"},
                ]
            },
        )

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE, OTHER]})

    assert response.status_code == 200
    assert response.json()["results"] == [
        {"url": PAGE, "ok": True, "text": "# A", "truncated": False, "error": None},
        {"url": OTHER, "ok": True, "text": "# B", "truncated": False, "error": None},
    ]


def test_tavily_extract_omitting_one_page_and_respelling_the_other_does_not_guess(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"url": OTHER + "/", "raw_content": "# B"}]})

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json={"urls": [PAGE, OTHER]})

    assert response.status_code == 200
    assert response.json()["results"] == [
        {"url": PAGE, "ok": False, "text": None, "truncated": False, "error": "提供者沒有回覆這個網址"},
        {"url": OTHER, "ok": True, "text": "# B", "truncated": False, "error": None},
    ]


def test_tavily_extract_answering_under_an_unknown_address_answers_no_page(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"url": "https://redirected.example/x", "raw_content": "# ?"}]})

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json=BODY)

    assert response.json()["results"] == [
        {"url": PAGE, "ok": False, "text": None, "truncated": False, "error": "提供者沒有回覆這個網址"},
    ]


@pytest.mark.parametrize(
    "reply",
    [{}, {"results": None}, {"results": "oops"}, {"results": [], "failed_results": 7}, ["not", "an", "object"]],
)
def test_an_unreadable_tavily_extract_reply_uses_the_upstream_failure_shape(tmp_path, reply):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=reply)

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json=BODY)

    assert response.status_code == 502
    assert response.json()["error"] == {
        "message": "Tavily returned an unreadable extract reply",
        "type": "server_error",
        "param": None,
        "code": None,
    }


def test_a_tavily_extract_error_uses_the_upstream_failure_shape(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": {"error": "extract exploded"}})

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json=BODY)

    assert response.status_code == 500
    assert response.json()["error"]["message"] == "extract exploded"


def test_a_tavily_extract_timeout_says_that_the_fetch_timed_out(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("", request=request)

    client, repo, _fetch = _app_client(tmp_path, web_fetch=_tavily(handler))

    response = client.post("/v1/fetch", headers=_personal_headers(repo), json=BODY)

    assert response.status_code == 503
    assert response.json()["error"]["message"] == "tavily unavailable: request timed out"
