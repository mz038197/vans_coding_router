import re
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.portal_use_case import PortalUseCase
from src.domain.auto_tier import TierSelection
from src.domain.session_model_allowlist import template_model_ids
from src.infrastructure.auth.google_oauth import GoogleOAuthService, GoogleUserClaims
from src.infrastructure.vscode.merge_chat_language_models import load_vans_template
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.error_handlers import register_error_handlers
from src.presentation.fastapi.routers.portal_router import create_portal_router
from src.presentation.fastapi.routers.sign_in_router import create_sign_in_router


def _settings(
    tmp_path,
    *,
    google_client_id: str = "",
    google_client_secret: str = "",
    dev_auth_enabled: bool = True,
    open_registration: bool = True,
) -> RouterSettings:
    return RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url="http://testserver",
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@school.edu",),
            session_secret="test-session-secret",
            google_client_id=google_client_id,
            google_client_secret=google_client_secret,
            dev_auth_enabled=dev_auth_enabled,
            open_registration=open_registration,
        ),
    )


def _client(tmp_path, llm_gateway=None, base_url="http://127.0.0.1", **settings_kwargs):
    settings = _settings(tmp_path, **settings_kwargs)
    repo = SqliteRouterRepository(settings.database.path, settings)
    app = FastAPI()
    portal = PortalUseCase(repo, settings, llm_gateway=llm_gateway)
    app.include_router(create_portal_router(portal, settings))
    app.include_router(create_sign_in_router(portal, settings))
    return (
        TestClient(
            app,
            base_url=base_url,
            headers={"Origin": settings.public_url.rstrip("/")},
        ),
        repo,
        settings,
    )


def _portal_cookie(repo, user: dict) -> dict[str, str]:
    token, _ = repo.create_router_sign_in(user["id"], "Test browser")
    return {"vcr_portal_session": token}


def test_google_oauth_state_roundtrip():
    service = GoogleOAuthService(
        client_id="client-id",
        client_secret="client-secret",
        redirect_uri="http://testserver/auth/google/callback",
        session_secret="secret",
    )
    state = service.create_state()
    assert service.verify_state(state)


def test_google_oauth_state_rejects_tampered_signature():
    service = GoogleOAuthService(
        client_id="client-id",
        client_secret="client-secret",
        redirect_uri="http://testserver/auth/google/callback",
        session_secret="secret",
    )
    state = service.create_state()
    assert not service.verify_state(state + "x")


def test_google_oauth_state_names_its_return_place_and_a_changed_one_fails():
    service = GoogleOAuthService(
        client_id="client-id",
        client_secret="client-secret",
        redirect_uri="http://testserver/auth/google/callback",
        session_secret="secret",
    )
    state = service.create_state("authorize")
    assert service.state_return(state) == "authorize"
    assert service.state_return(state.replace(":authorize:", ":portal:")) is None


def test_google_oauth_state_rejects_expired_state():
    service = GoogleOAuthService(
        client_id="client-id",
        client_secret="client-secret",
        redirect_uri="http://testserver/auth/google/callback",
        session_secret="secret",
    )
    with patch("src.infrastructure.auth.google_oauth.time.time", return_value=time.time() - 700):
        state = service.create_state()
    assert not service.verify_state(state)


def test_auth_config_reports_oauth_disabled(tmp_path):
    client, _, _ = _client(tmp_path)
    response = client.get("/auth/config")
    assert response.status_code == 200
    assert response.json() == {
        "oauth_enabled": False,
        "redirect_uri": None,
        "public_url": "http://testserver",
        "open_registration": True,
    }


def test_auth_config_reports_oauth_enabled(tmp_path):
    client, _, _ = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    response = client.get("/auth/config")
    assert response.status_code == 200
    assert response.json() == {
        "oauth_enabled": True,
        "redirect_uri": "http://testserver/auth/google/callback",
        "public_url": "http://testserver",
        "open_registration": True,
    }


def test_auth_config_reports_closed_registration(tmp_path):
    client, _, _ = _client(tmp_path, open_registration=False)
    assert client.get("/auth/config").json()["open_registration"] is False


def test_portal_brand_icon_served_and_character_logo_gone(tmp_path):
    client, _, _ = _client(tmp_path)
    response = client.get("/portal/static/brand-icon.svg")
    assert response.status_code == 200
    assert "image/svg+xml" in response.headers.get("content-type", "")
    assert "<svg" in response.text
    # The route V's magenta node (ADR 0084).
    assert "#ff3d9a" in response.text
    assert client.get("/portal/static/brand-logo.png").status_code == 404


def test_portal_page_uses_brand_icon_as_favicon(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert '<link rel="icon" href="/portal/static/brand-icon.svg"' in html
    assert "brand-logo.png" not in html
    assert "fa-route" not in html


def test_portal_page_has_theme_toggle_and_bootstrap(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    toggle = r"<button[^>]*data-theme-toggle"
    # The login shell has the only toggle; after the sign-in the Theme choice is in the avatar menu.
    assert len(re.findall(toggle, _login_shell(html))) == 1
    assert len(re.findall(toggle, html)) == 1
    assert "portal-theme" in html
    assert 'data-theme' in html


def test_portal_serves_the_avatar_menu_script(tmp_path):
    client, _, _ = _client(tmp_path)
    script = client.get("/portal/static/avatar_menu.js")
    assert script.status_code == 200
    assert "javascript" in script.headers.get("content-type", "")
    assert "VansAvatarMenu" in script.text


def test_portal_serves_and_bootstraps_webmcp_progressive_enhancement(tmp_path):
    client, _, _ = _client(tmp_path)

    script = client.get("/portal/static/portal_webmcp.js")
    html = client.get("/portal").text

    assert script.status_code == 200
    assert "javascript" in script.headers.get("content-type", "")
    assert 'src="/portal/static/portal_webmcp.js"' in html
    assert "function getPortalWorkingContext()" in html
    assert "VansPortalWebMcp.enhance" in html
    assert html.index("const me = await api('/auth/me')") < html.index("enhancePortalWithWebMcp();")


def test_portal_catalog_modal_uses_structured_fields(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert 'id="catalogFormRoot"' in html
    assert 'id="catalogActionsList"' in html
    assert 'id="catalogSnippetsList"' in html
    assert 'id="editCatalogYaml"' not in html
    assert "onEditCatalogBackdropClick" not in html
    assert "js-yaml" in html


def test_portal_catalog_modal_edits_actions_and_snippets_as_tabs(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert html.index('id="catalogDropzone"') < html.index('id="catalogFormRoot"')
    assert html.index('id="catalogFormRoot"') < html.index('id="catalogSaveMsg"')
    assert 'id="catalogActionsTab"' in html
    assert 'id="catalogSnippetsTab"' in html
    assert 'id="catalogActionsTabCount"' in html
    assert 'id="catalogSnippetsTabCount"' in html
    assert 'id="catalogActionsPanel"' in html
    assert 'id="catalogSnippetsPanel"' in html
    assert 'id="catalogAddActionBtn"' in html
    assert 'id="catalogAddSnippetBtn"' in html
    assert 'class="catalog-section-title"' not in html
    assert "showCatalogEditorTab('actions')" in html
    assert "showCatalogEditorTab('snippets')" in html
    assert 'id="catalogSnippetsPanel" class="catalog-tab-panel hidden"' in html
    assert 'id="catalogActionsTab" class="tab-active"' in html or 'class="tab-active" id="catalogActionsTab"' in html


def test_portal_teacher_rail_home_is_classroom_invite_redeem(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    nav = html.split('id="teacherMenu"', 1)[1].split("teacher-menu-backdrop", 1)[0]
    assert nav.index('sidebar-section-label">學生') < nav.index("課堂邀請碼") < nav.index('sidebar-section-label">老師') < nav.index("個人 API Key")
    assert 'class="sidebar-nav-btn tab-active" data-tab="inviteTab"' in nav
    assert 'data-tab="keyTab"' in nav
    assert "tab-active" not in nav.split('data-tab="inviteTab"', 1)[1]
    invite_panel = html.split('id="inviteTab"', 1)[1].split('id="keyTab"', 1)[0]
    assert 'id="student"' in invite_panel
    assert 'id="invite"' in invite_panel
    assert "有效 Key" in invite_panel
    assert "VS Code 一鍵設定" in invite_panel
    assert "const TEACHER_TAB_IDS = ['inviteTab', 'keyTab', 'classTab', 'monitorTab', 'probeTab', 'adminTab'];" in html
    assert "return TEACHER_TAB_IDS.includes(id) ? id : 'inviteTab';" in html


def test_portal_teacher_menu_is_a_full_height_rail_and_a_hamburger(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    css = client.get("/portal/static/portal.css").text
    assert 'id="teacherMenuButton"' in html
    assert 'aria-controls="teacherMenu"' in html
    assert 'id="teacherMenu"' in html
    assert "has-teacher-menu" in html
    assert "setTeacherMenuOpen" in html
    assert "@media (max-width: 900px)" in css
    assert ".teacher-menu-button { display: inline-flex; }" in css
    assert "translateX(-105%)" in css
    assert "setTeacherMenuOpen(false)" in html


def _media_css(css: str, max_width: int) -> str:
    # Every `@media (max-width: <max_width>px)` block, joined. Blocks hold flat rules only.
    blocks = re.findall(rf"@media \(max-width: {max_width}px\) \{{(.*?)\n    \}}", css, re.S)
    return "\n".join(blocks)


def test_portal_nav_keeps_one_row_when_narrow_and_the_page_starts_below_it(tmp_path):
    # VC-279: the name and the role tags are in the avatar menu, so a narrow bar needs no second row.
    client, _, _ = _client(tmp_path)
    css = client.get("/portal/static/portal.css").text
    narrow = _media_css(css, 900)
    page_main = css[css.index(".page-main {"):].split("}", 1)[0]
    assert "padding: calc(var(--nav-height) + 24px) 16px 32px;" in page_main
    assert "--nav-height: 64px;" in css and "--nav-height:" not in narrow
    assert ".nav-user { flex-wrap: nowrap;" in narrow
    assert ".site-nav button { margin: 0; }" in narrow
    assert "max-width: 60%" not in css
    # The Lobby shares the bar, so it starts below it too.
    lobby_shell = css[css.index(".lobby-shell {"):].split("}", 1)[0]
    assert "padding-top: var(--nav-height);" in lobby_shell
    assert "100vh - 64px" not in css


def test_portal_nav_fits_a_small_phone(tmp_path):
    # VC-151: at 320px the bar needs a smaller wordmark, and the Lobby drops its page name from 640px down.
    client, _, _ = _client(tmp_path)
    css = client.get("/portal/static/portal.css").text
    assert ".nav-page-name { display: none; }" in _media_css(css, 640)
    small = _media_css(css, 359)
    assert ".nav-wordmark { font-size: 16px; }" in small


def test_portal_upstream_tiles_wrap_on_a_phone(tmp_path):
    # VC-151: the tiles keep their sideways scroll on a tablet, but wrap in two columns on a phone.
    client, _, _ = _client(tmp_path)
    phone = _media_css(client.get("/portal/static/portal.css").text, 640)
    assert ".upstream-kpi-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); overflow-x: visible; }" in phone
    assert ".upstream-kpi { flex: none; }" in phone


def test_portal_session_list_tags_use_the_three_status_tag(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    css = client.get("/portal/static/portal.css").text
    admin = html[html.index("function renderSessionTable("):html.index("function sessionInProgressAt(")]
    assert "sessionStatusMark(session, course)" in admin
    assert "isSessionActive(" not in admin
    # 未開始 is neutral (colour means status only, ADR 0045) and does not look like 已結束.
    upcoming = css[css.index(".tag-upcoming {"):].split("}", 1)[0]
    ended = css[css.index(".tag-ended {"):].split("}", 1)[0]
    assert "transparent" in upcoming
    assert "var(--text-primary)" in upcoming
    assert "var(--border-strong)" in upcoming
    assert upcoming.split("{", 1)[1] != ended.split("{", 1)[1]


def test_portal_course_toolbar_matches_the_compact_prototype(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert 'id="addCourseBtn"' in html
    assert "openAddCourse" in html
    assert "closeAddCourse" in html
    assert "session-form-compact" in html
    assert "end-course-btn" in html
    assert "新課堂名稱" in html


def test_portal_my_courses_shows_one_card_per_class_session(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    css = client.get("/portal/static/portal.css").text
    class_tab = html.split('id="classTab"', 1)[1].split('id="monitorTab"', 1)[0]
    assert class_tab.index('id="upstreamKpi"') < class_tab.index('class="course-toolbar"') < class_tab.index('id="courseDetail"')
    panel = html[html.index("function renderCourseDetailPanel("):html.index("function monitorSessionOptionLabel(")]
    assert panel.index("endCourseButtonHtml(course)") < panel.index('id="courseTotals"') < panel.index("session-form-compact") < panel.index('id="sessions-panel"')
    loader = html[html.index("async function loadClassSessions("):html.index("function sessionLayoutState(")]
    assert "renderCourseCards(" in loader
    assert "renderSessionTable(" not in loader
    card = html[html.index("function courseCardHtml("):html.index("function renderCourseCards(")]
    assert "sessionFieldsHtml(classId, session, { course, allowOwnerActions: true, showRedemptions: true, showHead: false })" in card
    # The rename pencil and status tag come before the toggle button opens, so they sit beside it.
    summary = card[card.index('class="course-card-summary"'):card.index("${body}")]
    toggle_at = summary.index('class="course-card-toggle"')
    assert summary.index("sessionNameCell(classId, session, true, { withTime: false })") < toggle_at
    assert summary.index("sessionStatusCell(classId, session, course)") < toggle_at
    assert summary.index("${escapeHtml(when)}") > toggle_at
    # The admin list's inspector keeps its name and status head row.
    admin = html[html.index("function renderSessionTable("):html.index("function sessionInProgressAt(")]
    assert "showHead" not in admin
    assert "學生用量" in card
    assert "最新紀錄" in card
    assert "此課堂未記錄 Prompt 內容" in html
    assert "showPromptDetail" not in card
    assert ".course-card-body" in css
    assert "@container (max-width: 760px)" in css


def test_portal_session_list_uses_wide_inspector_and_narrow_rows(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert "session-layout-split" in html
    assert "session-layout-bands" in html
    assert "selectSessionLayout" in html
    assert "toggleSessionLayoutBand" in html
    assert "return width >= 700" in html
    assert "width >= 640" in html
    assert "session-model-list" in html
    assert "尚未勾選對話模型" in html
    assert "<th>課堂座位</th>" not in html


def test_portal_session_row_shows_occupied_seats_versus_limit(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert "sessionSeatLimitCell" in html
    assert "<th>暱稱座位</th>" not in html
    assert "<th>已領取</th>" not in html
    assert "sessionSeatLimitCell" in html
    assert "beginEditSessionSeatLimit" in html
    assert "toggleRedemptions" in html
    assert "nickname_seat_count" not in html
    assert "redemption_count" in html
    assert "seat_limit" in html
    assert '{"seat_limit"' in html or "{ seat_limit" in html
    assert "該席仍佔用課堂座位" in html
    fields = html[html.index("function sessionFieldsHtml("):html.index("function renderSessionTable(")]
    assert fields.index('session-kicker">座位') < fields.index('session-kicker">課堂時段') < fields.index("${redemptionBox}") < fields.index('session-kicker">安裝清單')
    assert "${sessionSeatLimitCell(classId, session)}</div>" in fields
    assert "${sessionSeatLimitCell(classId, session)}${redemptionBox}" not in html
    assert 'class="session-field session-field-wide session-redemptions hidden"' in html
    assert 'class="roster-nowrap"' in html
    css = client.get("/portal/static/portal.css").text
    fields_css = css[css.index(".session-fields {"):css.index(".session-field {")]
    assert "align-items: stretch;" in fields_css
    assert ".session-field.session-redemptions { margin-top: 0; min-width: 0; overflow: hidden; }" in css
    assert ".session-redemptions .roster-nowrap { white-space: nowrap; }" in css


def test_portal_session_row_shows_model_allowlist_editor(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert "session-layout" in html
    assert "sessionModelAllowlistCell" in html
    assert "openModelSettings(" in html
    assert 'id="modelSettingsPage"' in html
    assert "全不選" in html
    assert "session_chat_language_models" in html
    assert "downloadInstallScript" in html
    assert "lastRedeemedKey" in html


def test_portal_css_defines_light_and_dark_themes(tmp_path):
    client, _, _ = _client(tmp_path)
    css = client.get("/portal/static/portal.css").text
    # Monochrome shadcn tokens (ADR 0045): black on white, white on near-black.
    assert "--accent: #111111" in css
    assert "--bg-base: #ffffff" in css
    assert "--code-text: #111827" in css
    assert 'data-theme="dark"' in css
    assert "--accent: #fafafa" in css
    assert "--bg-base: #0a0a0a" in css
    assert "--code-text: #e4e4e7" in css
    assert "color: var(--code-text)" in css
    assert "color: #d7f5e9" not in css


def test_portal_css_error_uses_theme_tokens_with_readable_light_contrast(tmp_path):
    client, _, _ = _client(tmp_path)
    css = client.get("/portal/static/portal.css").text
    assert "--error-fg:" in css
    assert "--error-bg:" in css
    assert "--error-border:" in css
    error_rule = re.search(r"(?m)^\s*\.error\s*\{([^}]+)\}", css)
    assert error_rule, "missing .error rule"
    body = error_rule.group(1)
    assert "color: var(--error-fg)" in body
    assert "background: var(--error-bg)" in body
    assert "border:" in body and "var(--error-border)" in body
    # Light Theme must not keep the dark-oriented pale pink text.
    assert re.search(r"(?m)^\s*:root\s*\{[^}]*--error-fg:\s*#b91c1c", css, re.S)
    assert "#fca5a5" not in re.search(r"(?m)^\s*:root\s*\{([^}]+)\}", css, re.S).group(1)


def test_portal_page_has_collapsible_active_keys_section(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert 'id="activeKeysSection"' in html
    assert "toggleActiveKeys" in html
    assert 'aria-expanded="false"' in html
    assert "有效 Key" in html
    css = client.get("/portal/static/portal.css").text
    assert "max-height: 240px" in css
    assert ".active-keys-section.is-collapsed" in css or ".is-collapsed" in css


def test_portal_oauth_btn_matches_primary_in_light_keeps_white_in_dark(tmp_path):
    client, _, _ = _client(tmp_path)
    css = client.get("/portal/static/portal.css").text
    light = re.search(r"(?m)^\s*\.oauth-btn\s*\{([^}]+)\}", css)
    light_hover = re.search(r"(?m)^\s*\.oauth-btn:hover\s*\{([^}]+)\}", css)
    dark = re.search(
        r'(?m)^\s*html\[data-theme="dark"\]\s*\.oauth-btn\s*\{([^}]+)\}', css
    )
    dark_hover = re.search(
        r'(?m)^\s*html\[data-theme="dark"\]\s*\.oauth-btn:hover\s*\{([^}]+)\}',
        css,
    )
    assert light, "missing .oauth-btn rule"
    assert light_hover, "missing .oauth-btn:hover rule"
    assert "background: var(--accent)" in light.group(1)
    assert "color: var(--accent-fg)" in light.group(1)
    assert "box-shadow: var(--btn-shadow)" in light.group(1)
    assert "background: var(--accent-hover)" in light_hover.group(1)
    assert "transform: translateY(-2px)" in light_hover.group(1)
    # Dark Theme: --accent is near-white and --accent-fg near-black, so the button stays white.
    assert dark, 'missing html[data-theme="dark"] .oauth-btn rule'
    assert dark_hover, 'missing html[data-theme="dark"] .oauth-btn:hover rule'
    assert "background: var(--accent)" in dark.group(1)
    assert "color: var(--accent-fg)" in dark.group(1)
    assert "background: var(--accent-hover)" in dark_hover.group(1)
    assert re.search(r'html\[data-theme="dark"\]\s*\{[^}]*--accent: #fafafa;[^}]*--accent-fg: #0a0a0a;', css, re.S)


def _login_shell(html: str) -> str:
    start = html.index('<div id="loginShell">')
    return html[start:html.index('id="appShell"', start)]


def test_portal_login_is_a_split_page_with_brand_panel_and_no_top_nav(tmp_path):
    client, _, _ = _client(tmp_path)
    shell = _login_shell(client.get("/portal").text)
    assert "site-nav" not in shell
    assert "data-theme-toggle" in shell
    panel = shell[shell.index('class="login-brand-panel"'):shell.index('id="login"')]
    assert 'id="loginNetworkRoot"' in panel
    # The route V stands in for the V of VCRouter; no separate mark above the words (ADR 0084).
    assert 'class="login-brand-v"' in panel
    assert "CRouter</p>" in panel
    assert '<span class="sr-only">V</span>' in panel  # read as VCRouter
    assert "<img" not in panel
    pane = shell[shell.index('id="login"'):]
    assert "<h1>歡迎回來</h1>" in pane
    assert "VCRouter" not in pane and "CRouter" not in pane
    # ADR 0113: one 登入 button opens the Sign-in Page; the Portal has no Google button.
    assert 'href="/signin"' in pane
    assert "/auth/google/login" not in pane
    # Only shown when /auth/config says registration is open.
    assert 'id="loginHint" class="login-hint hidden"' in pane


def test_portal_shows_the_product_as_vcrouter(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert "<title>VCRouter Portal</title>" in html
    assert "Vans Coding" not in html


def _nav_wordmark(html: str) -> str:
    start = html.index('class="nav-wordmark"')
    return html[start:html.index("CRouter</span>", start)]


def test_portal_nav_logo_is_the_login_wordmark_static_black_or_white_by_theme(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    nav = html[html.index('<header class="site-nav"'):]
    assert "<img" not in nav[:nav.index("</header>")]
    mark = _nav_wordmark(nav)
    assert '<span class="sr-only">V</span>' in mark  # reads VCRouter
    assert 'class="nav-brand-v"' in mark
    assert "#ff3d9a" in mark  # the route node
    assert "<animate" not in mark
    assert mark.count('width="3" height="1" fill="currentColor"') == 12  # arms 3 wide, to match the bold word
    css = client.get("/portal/static/portal.css").text
    light = css[css.index(".nav-wordmark {"):]
    assert "color: #000000" in light[:light.index("}")]
    # Segoe UI, not system-ui: on zh-TW Windows system-ui is Microsoft JhengHei UI, thin at any weight.
    assert '--font-wordmark: "Segoe UI"' in css
    login = css[css.index(".login-brand-title {"):]
    for rule in (light[:light.index("}")], login[:login.index("}")]):  # nav and login page alike
        assert "font-family: var(--font-wordmark)" in rule
        assert "font-weight: 700" in rule
    for glyph in (".nav-brand-v {", ".login-brand-v {"):
        rule = css[css.index(glyph):]
        assert "height: 0.72em" in rule[:rule.index("}")]  # as tall as the C
    dark = css[css.index('html[data-theme="dark"] .nav-wordmark {'):]
    assert "color: #ffffff" in dark[:dark.index("}")]


def test_portal_login_brand_v_routes_with_a_runner_that_rests_under_reduced_motion(tmp_path):
    client, _, _ = _client(tmp_path)
    shell = _login_shell(client.get("/portal").text)
    glyph = shell[shell.index('class="login-brand-v"'):shell.index("CRouter</p>")]
    assert "#ff3d9a" in glyph  # the route node
    assert 'class="route-runner"' in glyph
    assert glyph.count('width="3" height="1" fill="currentColor"') == 12  # arms 3 wide
    assert '<rect width="3" height="1" fill="#ff3d9a">' in glyph  # the runner fills the arm
    assert "<animate " in glyph
    css = client.get("/portal/static/portal.css").text
    reduced = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".route-runner" in reduced


def test_portal_login_network_is_a_dithered_swirl_without_three_js(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    assert "three.min.js" not in html
    assert "getContext('webgl'" in html
    assert "bayer4" in html
    # Same swirl palette on both Themes: deep purple and gold (ADR 0084).
    assert "'#220011'" in html
    assert "'#ffc53d'" in html
    assert "#00ffff" not in html
    assert "#00ffff" not in client.get("/portal/static/portal.css").text
    assert "prefers-reduced-motion" in html


def test_portal_login_brand_panel_dissolves_into_the_login_pane(tmp_path):
    client, _, _ = _client(tmp_path)
    html = client.get("/portal").text
    # Magenta rim along the swirl arms where the panel dissolves (ADR 0049).
    assert "'#5c1a3d'" in html
    # Calm eye behind the brand words.
    assert "u_eyeCenter" in html
    css = client.get("/portal/static/portal.css").text
    # The panel drops its solid background only while the swirl is drawn; without WebGL it stays.
    assert ".login-brand-panel.has-swirl" in css


def test_dev_google_login_works_when_oauth_disabled(tmp_path):
    client, repo, _ = _client(tmp_path)
    response = client.post("/auth/google", json={"email": "student@gmail.com", "name": "Student"})
    assert response.status_code == 200
    user = response.json()["user"]
    assert user["email"] == "student@gmail.com"
    token = response.cookies.get("vcr_portal_session")
    assert token
    session = repo.authenticate_router_sign_in(token)
    assert session is not None
    assert session.user_id == user["id"]
    assert response.cookies.get("session_user_id") is None
    assert repo.get_user_by_email("student@gmail.com") is not None


def test_login_stores_normalized_browser_description(tmp_path):
    client, repo, _ = _client(tmp_path)
    response = client.post(
        "/auth/google",
        json={"email": "student@gmail.com", "name": "Student"},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/123.0"},
    )
    session = repo.authenticate_router_sign_in(response.cookies.get("vcr_portal_session"))
    assert session is not None
    assert session.browser_description == "Chrome on Windows"


def test_https_portal_uses_host_prefixed_secure_cookie(tmp_path):
    settings = _settings(
        tmp_path,
        google_client_id="cid",
        google_client_secret="csecret",
        dev_auth_enabled=False,
    )
    settings = replace(settings, public_url="https://portal.example.com")
    repo = SqliteRouterRepository(settings.database.path, settings)
    app = FastAPI()
    portal = PortalUseCase(repo, settings)
    app.include_router(create_portal_router(portal, settings))
    app.include_router(create_sign_in_router(portal, settings))
    client = TestClient(app, base_url=settings.public_url)
    oauth = GoogleOAuthService(
        client_id="cid",
        client_secret="csecret",
        redirect_uri="https://portal.example.com/auth/google/callback",
        session_secret=settings.auth.session_secret,
    )
    state = oauth.create_state()
    claims = GoogleUserClaims(email="student@gmail.com", name="Student", google_sub="sub")

    with patch(
        "src.presentation.fastapi.routers.portal_router.GoogleOAuthService.exchange_code",
        new=AsyncMock(return_value=claims),
    ):
        response = client.get(
            f"/auth/google/callback?code=fake&state={state}",
            cookies={"oauth_state": state},
            follow_redirects=False,
        )

    cookie = response.headers.get("set-cookie") or ""
    assert "__Host-vcr_portal_session=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Secure" in cookie
    assert "Path=/" in cookie
    assert "Domain=" not in cookie


@pytest.mark.parametrize("oauth_client", [None, "authorize"])
def test_google_login_sets_a_portal_session_cookie_that_ends_with_the_browser(tmp_path, oauth_client):
    settings = _settings(
        tmp_path,
        google_client_id="cid",
        google_client_secret="csecret",
        dev_auth_enabled=False,
    )
    settings = replace(settings, public_url="https://portal.example.com")
    repo = SqliteRouterRepository(settings.database.path, settings)
    app = FastAPI()
    portal = PortalUseCase(repo, settings)
    app.include_router(create_portal_router(portal, settings))
    app.include_router(create_sign_in_router(portal, settings))
    client = TestClient(app, base_url=settings.public_url)
    oauth = GoogleOAuthService(
        client_id="cid",
        client_secret="csecret",
        redirect_uri="https://portal.example.com/auth/google/callback",
        session_secret=settings.auth.session_secret,
    )
    state = oauth.create_state()
    claims = GoogleUserClaims(email="teacher@school.edu", name="Teacher", google_sub="sub")
    cookies = {"oauth_state": state}
    if oauth_client:
        cookies["oauth_client"] = oauth_client

    with patch(
        "src.presentation.fastapi.routers.portal_router.GoogleOAuthService.exchange_code",
        new=AsyncMock(return_value=claims),
    ):
        response = client.get(
            f"/auth/google/callback?code=fake&state={state}",
            cookies=cookies,
            follow_redirects=False,
        )

    session_cookies = [
        value
        for value in response.headers.get_list("set-cookie")
        if value.startswith("__Host-vcr_portal_session=")
    ]
    assert len(session_cookies) == 1
    cookie = session_cookies[0]
    assert "max-age" not in cookie.lower()
    assert "expires" not in cookie.lower()
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Secure" in cookie
    assert "Path=/" in cookie


def test_dev_google_login_blocked_when_oauth_enabled(tmp_path):
    client, _, _ = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    response = client.post("/auth/google", json={"email": "student@gmail.com", "name": "Student"})
    assert response.status_code == 403


def test_google_login_start_redirects_when_configured(tmp_path):
    client, _, _ = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    response = client.get("/auth/google/login", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert response.cookies.get("oauth_state")


def test_google_login_start_returns_503_when_not_configured(tmp_path):
    client, _, _ = _client(tmp_path)
    response = client.get("/auth/google/login")
    assert response.status_code == 503


def test_google_callback_sets_session_cookie(tmp_path):
    client, repo, settings = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    oauth = GoogleOAuthService(
        client_id=settings.auth.google_client_id,
        client_secret=settings.auth.google_client_secret,
        redirect_uri="http://testserver/auth/google/callback",
        session_secret=settings.auth.session_secret,
    )
    state = oauth.create_state()
    claims = GoogleUserClaims(email="student@gmail.com", name="Student", google_sub="google-sub-1")

    with patch(
        "src.presentation.fastapi.routers.portal_router.GoogleOAuthService.exchange_code",
        new=AsyncMock(return_value=claims),
    ):
        response = client.get(
            f"/auth/google/callback?code=fake-code&state={state}",
            cookies={"oauth_state": state},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == "/portal"
    token = response.cookies.get("vcr_portal_session")
    assert token
    assert token != "1"
    session = repo.authenticate_router_sign_in(token)
    assert session is not None
    assert session.user_id == 1
    assert response.cookies.get("session_user_id") is None
    saved = repo.get_user_by_email("student@gmail.com")
    assert saved is not None
    assert saved["google_sub"] == "google-sub-1"


def test_google_callback_rejects_invalid_state(tmp_path):
    client, _, settings = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    oauth = GoogleOAuthService(
        client_id=settings.auth.google_client_id,
        client_secret=settings.auth.google_client_secret,
        redirect_uri="http://testserver/auth/google/callback",
        session_secret=settings.auth.session_secret,
    )
    state = oauth.create_state()
    response = client.get(
        f"/auth/google/callback?code=fake-code&state={state}",
        cookies={"oauth_state": "wrong-state"},
        follow_redirects=False,
    )
    # The Sign-in Page shows the notice itself; no text goes into the address (ADR 0113).
    assert response.status_code == 400
    assert "Google 登入狀態驗證失敗" in response.text
    assert "vcr_portal_session" not in response.cookies


def test_auth_me_rejects_forged_legacy_user_id_cookie(tmp_path):
    client, repo, _ = _client(tmp_path)
    user = repo.upsert_google_user("student@example.com", "Student")

    response = client.get(
        "/auth/me",
        cookies={"session_user_id": str(user["id"])},
    )

    assert response.status_code == 401


def test_auth_me_accepts_server_issued_portal_session(tmp_path):
    client, repo, _ = _client(tmp_path)
    user = repo.upsert_google_user("student@example.com", "Student")
    token, _ = repo.create_router_sign_in(user["id"], "Test browser")

    response = client.get(
        "/auth/me",
        cookies={"vcr_portal_session": token},
    )

    assert response.status_code == 200
    assert response.json()["id"] == user["id"]


def test_auth_me_gives_the_portal_session_expiry_two_hours_after_the_sign_in(tmp_path):
    client, repo, _ = _client(tmp_path)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")
    signed_in_at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=30)
    token, _ = repo.create_router_sign_in(user["id"], "Test browser", now=signed_in_at)

    response = client.get("/auth/me", cookies={"vcr_portal_session": token})

    assert response.status_code == 200
    expires_at = response.json()["session_expires_at"]
    assert expires_at.endswith("Z")
    assert datetime.fromisoformat(expires_at) == signed_in_at + timedelta(hours=2)


def test_logout_revokes_current_portal_session(tmp_path):
    client, repo, _ = _client(tmp_path)
    user = repo.upsert_google_user("student@example.com", "Student")
    token, _ = repo.create_router_sign_in(user["id"], "Test browser")
    client.cookies.set("vcr_portal_session", token)

    response = client.post("/auth/logout")

    assert response.status_code == 200
    assert repo.authenticate_router_sign_in(token) is None
    assert client.get("/auth/me").status_code == 401


def test_logout_names_no_google_logout_url_when_google_login_is_configured(tmp_path):
    client, repo, _ = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    user = repo.upsert_google_user("student@example.com", "Student")
    token, _ = repo.create_router_sign_in(user["id"], "Test browser")
    client.cookies.set("vcr_portal_session", token)

    response = client.post("/auth/logout")

    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert repo.authenticate_router_sign_in(token) is None
    assert client.get("/auth/me").status_code == 401


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/auth/sessions"), ("POST", "/auth/sessions/revoke-others"), ("DELETE", "/auth/sessions/1"),
])
def test_the_router_has_no_sign_in_list_api(tmp_path, method, path):
    # ADR 0111 (VC-279): a person ends only the Router Sign-in of the current browser, with 登出.
    client, repo, _ = _client(tmp_path)
    user = repo.upsert_google_user("student@example.com", "Student")
    client.cookies.update(_portal_cookie(repo, user))
    assert client.request(method, path).status_code == 404
    assert client.get("/auth/me").status_code == 200


def test_admin_endpoint_rejects_forged_legacy_admin_cookie(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")

    response = client.get(
        "/admin/users",
        cookies={"session_user_id": str(admin["id"])},
    )

    assert response.status_code == 401


def test_admin_endpoint_accepts_server_issued_portal_session(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    token, _ = repo.create_router_sign_in(admin["id"], "Test browser")

    response = client.get(
        "/admin/users",
        cookies={"vcr_portal_session": token},
    )

    assert response.status_code == 200


def test_admin_mutation_rejects_cross_site_origin(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    student = repo.upsert_google_user("student@example.com", "Student")

    response = client.patch(
        f"/admin/users/{student['id']}",
        cookies=_portal_cookie(repo, admin),
        headers={"Origin": "https://evil.example"},
        json={"status": "inactive"},
    )

    assert response.status_code == 403
    assert repo.get_user(student["id"])["status"] == "active"


def test_portal_permission_error_returns_403(tmp_path):
    client, repo, _ = _client(tmp_path)
    student = repo.upsert_google_user("student@example.com", "Student")

    response = client.get("/admin/users", cookies=_portal_cookie(repo, student))

    assert response.status_code == 403
    assert response.json()["detail"] == "權限不足"


def test_dev_google_login_requires_explicit_enablement(tmp_path):
    client, _, _ = _client(tmp_path, dev_auth_enabled=False)

    response = client.post(
        "/auth/google",
        json={"email": "student@gmail.com", "name": "Student"},
    )

    assert response.status_code == 403


def test_dev_google_login_requires_loopback_request_host(tmp_path):
    client, _, _ = _client(tmp_path, base_url="http://public.example")

    response = client.post(
        "/auth/google",
        json={"email": "student@gmail.com", "name": "Student"},
    )

    assert response.status_code == 403


def test_admin_archive_run_endpoint(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")

    response = client.post("/admin/archive/run", cookies=_portal_cookie(repo, admin))

    assert response.status_code == 200
    assert response.json() == {"archived": 0, "deleted": 0}


def test_admin_update_settings_endpoint(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")

    response = client.patch(
        "/admin/settings",
        cookies=_portal_cookie(repo, admin),
        json={
            "archive_after_days": 10,
            "delete_after_days": 20,
            "open_registration": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["prompt_logs"]["archive_after_days"] == 10
    assert payload["prompt_logs"]["delete_after_days"] == 20
    assert "student_default_ttl_hours" not in payload
    assert payload["auth"]["open_registration"] is False
    assert repo.get_runtime_settings()["archive_after_days"] == "10"
    assert repo.get_runtime_settings()["delete_after_days"] == "20"


def test_admin_clear_archive_endpoint(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    ended = repo.create_class(teacher["id"], "Ended", None)
    session = repo.create_class_session(ended["id"], teacher["id"], "Session")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    context = repo.verify_api_key_context(key)
    assert context is not None
    repo.log_prompt(context, "ended log", "ended log", "fake-model", "ok", None)
    repo.set_class_status(ended["id"], "ended")
    with repo._connect() as conn:
        conn.execute(
            "UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?",
            ("2026-05-01T00:00:00+00:00", "ended log"),
        )
    repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC))

    response = client.post(
        "/admin/archive/clear",
        cookies=_portal_cookie(repo, admin),
    )

    assert response.status_code == 200
    assert response.json()["deleted"] == 1


def test_admin_prompt_log_usage_and_delete_by_user(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    user_a = repo.upsert_google_user("a@example.com", "A")
    user_b = repo.upsert_google_user("b@example.com", "B")
    klass = repo.create_class(teacher["id"], "Class", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    key_a = repo.redeem_invite(session["invite_code"], user_a["id"])["api_key"]
    key_b = repo.redeem_invite(session["invite_code"], user_b["id"])["api_key"]
    ctx_a = repo.verify_api_key_context(key_a)
    ctx_b = repo.verify_api_key_context(key_b)
    assert ctx_a is not None and ctx_b is not None
    repo.log_prompt(ctx_a, "a log", "a log", "fake-model", "ok", None)
    repo.log_prompt(ctx_b, "b log", "b log", "fake-model", "ok", None)

    forbidden = client.get(
        "/admin/prompt-logs/usage",
        cookies=_portal_cookie(repo, teacher),
    )
    assert forbidden.status_code == 403

    usage_response = client.get(
        "/admin/prompt-logs/usage",
        cookies=_portal_cookie(repo, admin),
    )
    assert usage_response.status_code == 200
    usage = {item["user_id"]: item for item in usage_response.json()["items"]}
    assert usage[user_a["id"]]["live_count"] == 1
    assert usage[user_b["id"]]["live_count"] == 1

    empty = client.post(
        "/admin/prompt-logs/delete",
        cookies=_portal_cookie(repo, admin),
        json={"user_ids": []},
    )
    assert empty.status_code == 400

    delete_response = client.post(
        "/admin/prompt-logs/delete",
        cookies=_portal_cookie(repo, admin),
        json={"user_ids": [user_a["id"]]},
    )
    assert delete_response.status_code == 200
    assert delete_response.json() == {"deleted_live": 1, "deleted_archive": 0, "deleted_token_usage": 0}

    remaining = repo.list_prompt_logs(teacher["id"], klass["id"])
    assert [row["raw_prompt"] for row in remaining] == ["b log"]


def test_admin_update_user_roles_endpoint(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    student = repo.upsert_google_user("student@example.com", "Student")

    response = client.patch(
        f"/admin/users/{student['id']}",
        cookies=_portal_cookie(repo, admin),
        json={"roles": ["student", "teacher"]},
    )

    assert response.status_code == 200
    payload = response.json()
    assert set(payload["roles"]) == {"student", "teacher"}


def test_admin_update_user_status_endpoint(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    student = repo.upsert_google_user("student@example.com", "Student")

    response = client.patch(
        f"/admin/users/{student['id']}",
        cookies=_portal_cookie(repo, admin),
        json={"status": "inactive"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "inactive"


def test_admin_update_class_endpoint(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)

    response = client.patch(
        f"/admin/classes/{klass['id']}",
        cookies=_portal_cookie(repo, admin),
        json={"status": "ended"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ended"


def _teacher_class_status(client, repo, teacher, class_id):
    response = client.get("/teacher/classes", cookies=_portal_cookie(repo, teacher))
    assert response.status_code == 200
    return next(item["status"] for item in response.json()["items"] if item["id"] == class_id)


def test_teacher_ends_own_course(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)

    response = client.patch(
        f"/teacher/classes/{klass['id']}",
        cookies=_portal_cookie(repo, teacher),
        json={"status": "ended"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ended"
    assert _teacher_class_status(client, repo, teacher, klass["id"]) == "ended"


def test_teacher_cannot_end_another_teachers_course(tmp_path):
    client, repo, _ = _client(tmp_path)
    owner = repo.upsert_google_user("owner@example.com", "Owner")
    repo.update_user(owner["id"], role="teacher")
    other = repo.upsert_google_user("other@example.com", "Other")
    repo.update_user(other["id"], role="teacher")
    klass = repo.create_class(owner["id"], "AI", None)

    response = client.patch(
        f"/teacher/classes/{klass['id']}",
        cookies=_portal_cookie(repo, other),
        json={"status": "ended"},
    )

    assert response.status_code == 404
    assert _teacher_class_status(client, repo, owner, klass["id"]) == "active"


@pytest.mark.parametrize("status", ["active", "archived"])
def test_teacher_end_course_accepts_only_ended(tmp_path, status):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    repo.set_class_status(klass["id"], "ended")

    response = client.patch(
        f"/teacher/classes/{klass['id']}",
        cookies=_portal_cookie(repo, teacher),
        json={"status": status},
    )

    assert response.status_code == 400
    assert _teacher_class_status(client, repo, teacher, klass["id"]) == "ended"


def test_admin_still_reopens_course_a_teacher_ended(tmp_path):
    client, repo, _ = _client(tmp_path)
    admin = repo.upsert_google_user("admin@example.com", "Admin")
    repo.update_user(admin["id"], role="admin")
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    client.patch(
        f"/teacher/classes/{klass['id']}",
        cookies=_portal_cookie(repo, teacher),
        json={"status": "ended"},
    )

    response = client.patch(
        f"/admin/classes/{klass['id']}",
        cookies=_portal_cookie(repo, admin),
        json={"status": "active"},
    )

    assert response.status_code == 200
    assert _teacher_class_status(client, repo, teacher, klass["id"]) == "active"


def test_prompt_logs_endpoint_returns_preview_without_raw_prompt(tmp_path):
    from src.domain.entities.auth import AuthContext

    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    auth_context = AuthContext(
        user_id=teacher["id"],
        email=teacher["email"],
        name=teacher["name"],
        class_id=klass["id"],
    )
    repo.log_prompt(
        auth=auth_context,
        raw_prompt="user: <userRequest>hello portal</userRequest>",
        final_prompt="user: <userRequest>hello portal</userRequest>",
        model="openrouter@test",
        status="ok",
        client_ip="127.0.0.1",
        message_preview="hello portal",
        response_preview="assistant reply",
        api_endpoint="/v1/responses",
        messages_json='[{"role":"user","content":"<userRequest>hello portal</userRequest>"},{"role":"assistant","content":"assistant reply"}]',
    )

    response = client.get(
        f"/teacher/classes/{klass['id']}/prompt-logs",
        cookies=_portal_cookie(repo, teacher),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["limit"] == 10
    assert payload["has_filter"] is False
    assert payload["items"][0]["message_preview"] == "hello portal"
    assert payload["items"][0]["response_preview"] == "assistant reply"
    assert payload["items"][0]["api_endpoint"] == "/v1/responses"
    assert "raw_prompt" not in payload["items"][0]


def test_teacher_prompt_logs_carry_the_tier_name_and_confidence(tmp_path):
    from src.domain.entities.auth import AuthContext

    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    auth_context = AuthContext(user_id=teacher["id"], email=teacher["email"], name=teacher["name"], class_id=klass["id"])
    repo.log_prompt(
        auth=auth_context,
        raw_prompt="hi",
        final_prompt="hi",
        model="openrouter@vendor/strong",
        status="ok",
        client_ip="127.0.0.1",
        tier=TierSelection("t-strong", "進階", 0.92),
    )

    response = client.get(f"/teacher/classes/{klass['id']}/prompt-logs", cookies=_portal_cookie(repo, teacher))

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert (item["model"], item["tier_name"], item["tier_confidence"]) == ("openrouter@vendor/strong", "進階", 0.92)


def test_prompt_logs_can_filter_by_session_id(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session_a = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    session_b = repo.create_class_session(klass["id"], teacher["id"], "第二堂")
    context_a = repo.verify_api_key_context(repo.redeem_invite(session_a["invite_code"], student["id"])["api_key"])
    context_b = repo.verify_api_key_context(repo.redeem_invite(session_b["invite_code"], student["id"])["api_key"])
    assert context_a is not None and context_b is not None

    repo.log_prompt(
        auth=context_a,
        raw_prompt="session a",
        final_prompt="session a",
        model="openrouter@test",
        status="ok",
        client_ip="127.0.0.1",
        message_preview="from session a",
    )
    repo.log_prompt(
        auth=context_b,
        raw_prompt="session b",
        final_prompt="session b",
        model="openrouter@test",
        status="ok",
        client_ip="127.0.0.1",
        message_preview="from session b",
    )

    cookies = _portal_cookie(repo, teacher)
    filtered = client.get(
        f"/teacher/classes/{klass['id']}/prompt-logs",
        params={"session_id": session_a["id"]},
        cookies=cookies,
    )

    assert filtered.status_code == 200
    payload = filtered.json()
    assert payload["has_filter"] is True
    assert len(payload["items"]) == 1
    assert payload["items"][0]["message_preview"] == "from session a"
    assert payload["items"][0]["session_id"] == session_a["id"]


def test_prompt_log_detail_endpoint(tmp_path):
    from src.domain.entities.auth import AuthContext

    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    auth_context = AuthContext(
        user_id=teacher["id"],
        email=teacher["email"],
        name=teacher["name"],
        class_id=klass["id"],
    )
    repo.log_prompt(
        auth=auth_context,
        raw_prompt="ignored",
        final_prompt="ignored",
        model="openrouter@test",
        status="ok",
        client_ip="127.0.0.1",
        message_preview="detail me",
        response_preview="agent says hi",
        api_endpoint="/v1/chat/completions",
        messages_json='[{"role":"user","content":"detail me"},{"role":"assistant","content":"agent says hi"}]',
    )
    log_id = repo.list_prompt_logs(teacher["id"], klass["id"], limit=1)[0]["id"]

    response = client.get(
        f"/teacher/classes/{klass['id']}/prompt-logs/{log_id}",
        cookies=_portal_cookie(repo, teacher),
    )

    assert response.status_code == 200
    assert response.json() == {
        "messages": [
            {"role": "user", "content": "detail me"},
            {"role": "assistant", "content": "agent says hi"},
        ],
        "api_endpoint": "/v1/chat/completions",
        "response_preview": "agent says hi",
    }


def test_list_classes_requires_teacher_and_returns_owned_classes(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    owned = repo.create_class(teacher["id"], "AI 素養", None)

    response = client.get("/teacher/classes", cookies=_portal_cookie(repo, teacher))
    forbidden = client.get("/teacher/classes", cookies=_portal_cookie(repo, student))

    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == owned["id"]
    assert forbidden.status_code == 403


def test_create_session_requires_start_and_end(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    url = f"/teacher/classes/{klass['id']}/sessions"
    start = "2026-06-21T14:00:00+00:00"

    no_end = client.post(url, cookies=cookies, json={"name": "第一堂", "session_at": start})
    no_start = client.post(url, cookies=cookies, json={"name": "第一堂", "expires_at": start})
    end_not_after_start = client.post(
        url, cookies=cookies, json={"name": "第一堂", "session_at": start, "expires_at": start}
    )

    assert no_end.status_code == 400
    assert no_start.status_code == 400
    assert end_not_after_start.status_code == 400
    assert end_not_after_start.json()["detail"] == "結束時間必須晚於開始時間"
    assert client.get(url, cookies=cookies).json()["items"] == []


def test_list_and_create_class_sessions(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    session_at = "2026-06-21T14:00:00+00:00"

    create = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": session_at, "expires_at": "2026-06-21T17:30:00+00:00"},
    )
    assert create.status_code == 200
    created = create.json()
    assert created["session_at"] == session_at
    assert created["name"] == "第一堂"
    assert created["expires_at"] == "2026-06-21T17:30:00+00:00"

    listing = client.get(f"/teacher/classes/{klass['id']}/sessions", cookies=cookies)
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 1
    assert listing.json()["items"][0]["invite_code"]
    assert listing.json()["items"][0]["name"] == "第一堂"

    patch = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{created['id']}",
        cookies=cookies,
        json={"name": "第二堂"},
    )
    assert patch.status_code == 200
    assert patch.json()["name"] == "第二堂"


def test_get_class_session_enforces_portal_authorization_and_missing_target(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    other = repo.upsert_google_user("other@school.edu", "Other")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")

    found = client.get(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher),
    )
    unauthenticated = client.get(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}"
    )
    forbidden = client.get(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, other),
    )
    missing = client.get(
        f"/teacher/classes/{klass['id']}/sessions/999999",
        cookies=_portal_cookie(repo, teacher),
    )

    assert found.status_code == 200
    assert found.json()["id"] == session["id"]
    assert found.json()["class_id"] == klass["id"]
    assert unauthenticated.status_code == 401
    assert forbidden.status_code == 403
    assert missing.status_code == 404


def test_webmcp_session_write_http_contracts_are_explicit_authorized_and_partial(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    target_class = repo.create_class(teacher["id"], "指定班級", None)
    teacher_cookie = _portal_cookie(repo, teacher)

    created = client.post(
        f"/teacher/classes/{target_class['id']}/sessions",
        cookies=teacher_cookie,
        json={"name": "指定課堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    assert created.status_code == 200
    session_id = created.json()["id"]

    capabilities = client.patch(
        f"/teacher/classes/{target_class['id']}/sessions/{session_id}",
        cookies=teacher_cookie,
        json={
            "image_generation_enabled": False,
            "speech_transcription_enabled": True,
        },
    )
    assert capabilities.status_code == 200
    assert capabilities.json()["image_generation_enabled"] == 0
    assert capabilities.json()["speech_transcription_enabled"] == 1
    assert capabilities.json()["tts_enabled"] == 1
    assert capabilities.json()["prompt_logging_enabled"] == 1

    expiry = client.patch(
        f"/teacher/classes/{target_class['id']}/sessions/{session_id}",
        cookies=teacher_cookie,
        json={"expires_at": "2026-09-30T16:00:00+00:00"},
    )
    seat_limit = client.patch(
        f"/teacher/classes/{target_class['id']}/sessions/{session_id}",
        cookies=teacher_cookie,
        json={"seat_limit": 75},
    )
    assert expiry.status_code == 200
    assert expiry.json()["expires_at"] == "2026-09-30T16:00:00+00:00"
    assert seat_limit.status_code == 200
    assert seat_limit.json()["seat_limit"] == 75

    path = f"/teacher/classes/{target_class['id']}/sessions/{session_id}"
    assert client.patch(path, json={"seat_limit": 80}).status_code == 401
    assert client.patch(
        path,
        cookies=_portal_cookie(repo, student),
        json={"seat_limit": 80},
    ).status_code == 403
    assert client.patch(
        f"/teacher/classes/{target_class['id']}/sessions/999999",
        cookies=teacher_cookie,
        json={"seat_limit": 80},
    ).status_code == 404
    invalid = client.patch(
        path,
        cookies=teacher_cookie,
        json={"seat_limit": 0},
    )
    assert invalid.status_code == 400
    assert invalid.json() == {"detail": "座位上限必須為正整數"}


def test_successful_webmcp_session_mutations_create_agent_action_audits(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    teacher_cookie = _portal_cookie(repo, teacher)
    webmcp_headers = {"X-Vans-Invocation-Channel": "webmcp"}

    created = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=teacher_cookie,
        headers=webmcp_headers,
        json={
            "name": "第一堂",
            "session_at": "2026-09-10T01:00:00+00:00",
            "expires_at": "2026-09-10T04:00:00+00:00",
        },
    )
    assert created.status_code == 200
    session_id = created.json()["id"]

    updated = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=teacher_cookie,
        headers=webmcp_headers,
        json={
            "image_generation_enabled": False,
            "speech_transcription_enabled": True,
        },
    )
    assert updated.status_code == 200

    expiry = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=teacher_cookie,
        headers=webmcp_headers,
        json={"expires_at": "2026-09-30T16:00:00+00:00"},
    )
    seat_limit = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=teacher_cookie,
        headers=webmcp_headers,
        json={"seat_limit": 75},
    )
    assert expiry.status_code == 200
    assert seat_limit.status_code == 200

    audits = repo.list_agent_action_audits()
    assert len(audits) == 4
    seat_audit, expiry_audit, update_audit, create_audit = audits
    assert create_audit["actor_user_id"] == teacher["id"]
    assert create_audit["action"] == "create_class_session"
    assert create_audit["class_id"] == klass["id"]
    assert create_audit["session_id"] == session_id
    assert create_audit["arguments"] == {
        "name": "第一堂",
        "session_at": "2026-09-10T01:00:00+00:00",
        "expires_at": "2026-09-10T04:00:00+00:00",
    }
    assert create_audit["invocation_channel"] == "webmcp"
    assert create_audit["occurred_at"]
    assert update_audit["actor_user_id"] == teacher["id"]
    assert update_audit["action"] == "update_session_capabilities"
    assert update_audit["class_id"] == klass["id"]
    assert update_audit["session_id"] == session_id
    assert update_audit["arguments"] == {
        "image_generation_enabled": False,
        "speech_transcription_enabled": True,
    }
    assert update_audit["invocation_channel"] == "webmcp"
    assert update_audit["occurred_at"]
    assert expiry_audit["action"] == "change_session_expiry"
    assert expiry_audit["class_id"] == klass["id"]
    assert expiry_audit["session_id"] == session_id
    assert expiry_audit["arguments"] == {"expires_at": "2026-09-30T16:00:00+00:00"}
    assert expiry_audit["invocation_channel"] == "webmcp"
    assert seat_audit["action"] == "change_session_seat_limit"
    assert seat_audit["class_id"] == klass["id"]
    assert seat_audit["session_id"] == session_id
    assert seat_audit["arguments"] == {"seat_limit": 75}
    assert seat_audit["invocation_channel"] == "webmcp"


def test_failed_or_non_webmcp_mutations_do_not_create_agent_action_audits(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    other = repo.upsert_google_user("other@school.edu", "Other")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    teacher_cookie = _portal_cookie(repo, teacher)
    other_cookie = _portal_cookie(repo, other)
    path = f"/teacher/classes/{klass['id']}/sessions"
    webmcp_headers = {"X-Vans-Invocation-Channel": "webmcp"}

    ordinary = client.post(path, cookies=teacher_cookie, json={"name": "人工建立", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"})
    forbidden = client.post(
        path,
        cookies=other_cookie,
        headers=webmcp_headers,
        json={"name": "不應建立", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    invalid = client.post(
        path,
        cookies=teacher_cookie,
        headers=webmcp_headers,
        json={"name": ""},
    )
    session_id = ordinary.json()["id"]
    failed_update = client.patch(
        f"{path}/{session_id}",
        cookies=teacher_cookie,
        headers=webmcp_headers,
        json={"seat_limit": 0},
    )
    forbidden_update = client.patch(
        f"{path}/{session_id}",
        cookies=other_cookie,
        headers=webmcp_headers,
        json={"seat_limit": 80},
    )

    assert ordinary.status_code == 200
    assert forbidden.status_code == 403
    assert invalid.status_code == 400
    assert failed_update.status_code == 400
    assert forbidden_update.status_code == 403
    assert repo.list_agent_action_audits() == []


def test_read_only_class_session_and_usage_http_contracts(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    teacher_cookie = _portal_cookie(repo, teacher)
    student_cookie = _portal_cookie(repo, student)

    sessions = client.get(
        f"/teacher/classes/{klass['id']}/sessions", cookies=teacher_cookie
    )
    usage = client.get(f"/teacher/classes/{klass['id']}/usage", cookies=teacher_cookie)

    assert sessions.status_code == 200
    assert sessions.json()["items"][0]["id"] == session["id"]
    assert usage.status_code == 200
    assert usage.json() == {"items": []}

    for path in (
        f"/teacher/classes/{klass['id']}/sessions",
        f"/teacher/classes/{klass['id']}/usage",
    ):
        assert client.get(path).status_code == 401
        assert client.get(path, cookies=student_cookie).status_code == 403

    validation = client.get("/teacher/classes/not-an-id/sessions", cookies=teacher_cookie)
    missing_sessions = client.get("/teacher/classes/999999/sessions", cookies=teacher_cookie)
    missing_usage = client.get("/teacher/classes/999999/usage", cookies=teacher_cookie)
    assert validation.status_code == 422
    assert missing_sessions.status_code == 404
    assert missing_usage.status_code == 404


def test_new_class_session_has_seat_limit_60(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)

    created = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    listing = client.get(f"/teacher/classes/{klass['id']}/sessions", cookies=cookies)

    assert created.status_code == 200
    assert created.json()["seat_limit"] == 60
    assert created.json()["session_chat_language_models"] == load_vans_template()
    assert created.json()["model_allowlist"] == template_model_ids(load_vans_template())
    assert listing.json()["items"][0]["seat_limit"] == 60
    assert "nickname_seat_count" not in listing.json()["items"][0]
    assert listing.json()["items"][0]["redemption_count"] == 0
    assert listing.json()["items"][0]["session_chat_language_models"] == load_vans_template()
    assert listing.json()["items"][0]["model_allowlist"] == template_model_ids(load_vans_template())


def test_owner_and_admin_can_change_session_seat_limit(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    admin = repo.upsert_google_user("admin@school.edu", "Admin")
    other = repo.upsert_google_user("other@school.edu", "Other")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    teacher_cookies = _portal_cookie(repo, teacher)
    admin_cookies = _portal_cookie(repo, admin)
    other_cookies = _portal_cookie(repo, other)

    by_owner = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=teacher_cookies,
        json={"seat_limit": 12},
    )
    assert by_owner.status_code == 200
    assert by_owner.json()["seat_limit"] == 12

    by_admin = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=admin_cookies,
        json={"seat_limit": 8},
    )
    assert by_admin.status_code == 200
    assert by_admin.json()["seat_limit"] == 8

    listing = client.get(f"/teacher/classes/{klass['id']}/sessions", cookies=teacher_cookies)
    assert listing.json()["items"][0]["seat_limit"] == 8

    forbidden = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=other_cookies,
        json={"seat_limit": 99},
    )
    assert forbidden.status_code == 403


def test_session_seat_limit_rejects_non_positive_values(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    cookies = _portal_cookie(repo, teacher)

    zero = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
        json={"seat_limit": 0},
    )
    negative = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=cookies,
        json={"seat_limit": -1},
    )

    assert zero.status_code == 400
    assert zero.json()["detail"] == "座位上限必須為正整數"
    assert negative.status_code == 400
    assert negative.json()["detail"] == "座位上限必須為正整數"


def test_session_image_generation_toggle(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)

    create = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    session_id = create.json()["id"]
    assert repo.is_image_generation_enabled(session_id) is True

    disable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"image_generation_enabled": False},
    )
    assert disable.status_code == 200
    assert repo.is_image_generation_enabled(session_id) is False

    enable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"image_generation_enabled": True},
    )
    assert enable.status_code == 200
    assert repo.is_image_generation_enabled(session_id) is True


def test_session_tts_toggle(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)

    create = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    session_id = create.json()["id"]
    assert repo.is_tts_enabled(session_id) is True

    disable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"tts_enabled": False},
    )
    assert disable.status_code == 200
    assert repo.is_tts_enabled(session_id) is False

    enable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"tts_enabled": True},
    )
    assert enable.status_code == 200
    assert repo.is_tts_enabled(session_id) is True


def test_session_speech_transcription_toggle(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)

    create = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    session_id = create.json()["id"]
    assert repo.is_speech_transcription_enabled(session_id) is False

    enable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"speech_transcription_enabled": True},
    )
    assert enable.status_code == 200
    assert repo.is_speech_transcription_enabled(session_id) is True

    disable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"speech_transcription_enabled": False},
    )
    assert disable.status_code == 200
    assert repo.is_speech_transcription_enabled(session_id) is False


def test_new_session_decision_model_is_empty(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)

    create = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    assert create.status_code == 200
    body = create.json()
    assert body["decision_model"] == ""
    assert "decision_enabled" not in body
    assert "decision_model_allowlist" not in body


def test_teacher_checks_models_onto_the_decision_shelf(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    session_id = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    ).json()["id"]
    checked_ollama = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={
            "session_chat_language_models": [
                {
                    "name": "VCRouter",
                    "vendor": "customendpoint",
                    "models": [
                        {"id": "ollama_cloud@kimi-k3:cloud", "name": "Kimi", "decisionShelf": True},
                    ],
                }
            ]
        },
    )
    assert checked_ollama.status_code == 200
    assert checked_ollama.json()["session_chat_language_models"][0]["models"][0]["decisionShelf"] is True

    document = [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [
                {"id": "openrouter@minimax/minimax-m3", "name": "Minimax"},
                {"id": "openrouter@anthropic/claude-sonnet", "name": "Claude", "decisionShelf": True},
                {"id": "openrouter@typesafe/jev-1.13", "name": "Jev", "decisionShelf": True},
                {"id": "ollama_cloud@kimi-k3:cloud", "name": "Kimi"},
            ],
        }
    ]
    seeded = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"session_chat_language_models": document},
    )
    assert seeded.status_code == 200
    saved_models = {
        model["id"]: model
        for model in seeded.json()["session_chat_language_models"][0]["models"]
    }
    assert saved_models["openrouter@anthropic/claude-sonnet"]["decisionShelf"] is True
    assert saved_models["openrouter@typesafe/jev-1.13"]["decisionShelf"] is True
    assert "decisionShelf" not in saved_models["openrouter@minimax/minimax-m3"]
    assert "decisionShelf" not in saved_models["ollama_cloud@kimi-k3:cloud"]
    assert seeded.json()["decision_model"] == ""

    ignored = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"decision_model": "openrouter@minimax/minimax-m3"},
    )
    assert ignored.status_code == 200
    assert ignored.json()["decision_model"] == ""

    rejected_flag = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"decision_enabled": True},
    )
    assert rejected_flag.status_code == 400

    student = repo.upsert_google_user("student@school.edu", "Student")
    student_cookies = _portal_cookie(repo, student)
    forbidden = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=student_cookies,
        json={"decision_model": "openrouter@minimax/minimax-m3"},
    )
    assert forbidden.status_code == 403


def _realtime_document(*realtime_ids: str, flag: str = "realtimeShelf") -> list[dict]:
    return [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [
                {"id": "openrouter@minimax/minimax-m3", "name": "Minimax"},
                *({"id": model_id, "name": model_id, flag: True} for model_id in realtime_ids),
            ],
        }
    ]


def _realtime_ids(document: list[dict], flag: str = "realtimeShelf") -> list[str]:
    return [model["id"] for model in document[0]["models"] if model.get(flag) is True]


@pytest.mark.parametrize("flag", ["realtimeShelf", "realtimeTranscriptionShelf", "realtimeTranslationShelf"])
def test_a_sitting_keeps_its_realtime_shelf_in_the_saved_order(tmp_path, flag):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    created = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    ).json()
    assert _realtime_ids(created["session_chat_language_models"], flag) == []
    url = f"/teacher/classes/{klass['id']}/sessions/{created['id']}"
    full, mini = "openai@gpt-realtime-2.1", "openai@gpt-realtime-2.1-mini"

    for checked in ([full, mini], [mini, full], [mini], []):
        saved = client.patch(url, cookies=cookies, json={"session_chat_language_models": _realtime_document(*checked, flag=flag)})
        assert saved.status_code == 200
        reopened = client.get(url, cookies=cookies).json()
        assert _realtime_ids(reopened["session_chat_language_models"], flag) == checked
        assert reopened["model_allowlist"] == ["openrouter@minimax/minimax-m3"]

    two_shelves = _realtime_document(full, flag=flag)
    two_shelves[0]["models"][1]["speechShelf"] = True
    refused = client.patch(url, cookies=cookies, json={"session_chat_language_models": two_shelves})
    assert refused.status_code == 400


@pytest.mark.parametrize("flag", ["realtimeShelf", "realtimeTranscriptionShelf", "realtimeTranslationShelf"])
def test_a_new_sitting_copies_the_realtime_shelf_of_the_teachers_template(tmp_path, flag):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    assert _realtime_ids(client.get("/teacher/router-model-template", cookies=cookies).json(), flag) == []

    checked = ["openai@gpt-realtime-2.1-mini", "openai@gpt-realtime-2.1"]
    saved = client.put(
        "/teacher/router-model-template",
        cookies=cookies,
        json={"router_model_template": _realtime_document(*checked, flag=flag)},
    )
    assert saved.status_code == 200
    assert _realtime_ids(client.get("/teacher/router-model-template", cookies=cookies).json(), flag) == checked
    created = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    assert _realtime_ids(created.json()["session_chat_language_models"], flag) == checked


def test_chat_allowlist_does_not_drop_decision_shelf_models(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    session_id = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    ).json()["id"]
    seeded = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={
            "session_chat_language_models": [
                {
                    "name": "VCRouter",
                    "vendor": "customendpoint",
                    "models": [
                        {"id": "openrouter@typesafe/jev-1.13", "name": "Jev", "decisionShelf": True},
                        {"id": "openrouter@minimax/minimax-m3", "name": "Minimax"},
                    ],
                }
            ]
        },
    )
    assert seeded.status_code == 200
    assert seeded.json()["model_allowlist"] == ["openrouter@minimax/minimax-m3"]

    narrowed = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"model_allowlist": ["openrouter@minimax/minimax-m3"]},
    )
    assert narrowed.status_code == 200
    remaining = [model["id"] for model in narrowed.json()["session_chat_language_models"][0]["models"]]
    assert remaining == ["openrouter@typesafe/jev-1.13", "openrouter@minimax/minimax-m3"]
    assert narrowed.json()["model_allowlist"] == ["openrouter@minimax/minimax-m3"]


def test_removing_decision_model_from_openrouter_list_clears_it(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    session_id = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    ).json()["id"]
    with_decision = [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [
                {"id": "openrouter@typesafe/jev-1.13", "name": "Jev", "decisionShelf": True},
                {"id": "openrouter@minimax/minimax-m3", "name": "Minimax"},
            ],
        }
    ]
    client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"session_chat_language_models": with_decision},
    )
    without_jev = [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "models": [{"id": "openrouter@minimax/minimax-m3", "name": "Minimax"}],
        }
    ]
    saved = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"session_chat_language_models": without_jev},
    )
    assert saved.status_code == 200
    assert saved.json()["decision_model"] == ""
    assert saved.json().get("decision_model_warning") is None
    remaining = [model["id"] for model in saved.json()["session_chat_language_models"][0]["models"]]
    assert remaining == ["openrouter@minimax/minimax-m3"]


def test_session_prompt_logging_toggle(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)

    create = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "第一堂", "session_at": "2026-01-01T00:00:00+00:00", "expires_at": "2099-01-01T00:00:00+00:00"},
    )
    session_id = create.json()["id"]
    assert repo.is_prompt_logging_enabled(session_id) is True

    disable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"prompt_logging_enabled": False},
    )
    assert disable.status_code == 200
    assert repo.is_prompt_logging_enabled(session_id) is False

    enable = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session_id}",
        cookies=cookies,
        json={"prompt_logging_enabled": True},
    )
    assert enable.status_code == 200
    assert repo.is_prompt_logging_enabled(session_id) is True


def test_install_vscode_models_download_requires_login(tmp_path):
    client, _, _ = _client(tmp_path)
    response = client.get("/portal/download/install-vscode-models.ps1")
    assert response.status_code == 401


def test_install_vscode_models_download_returns_script(tmp_path):
    client, repo, _ = _client(tmp_path)
    student = repo.upsert_google_user("student@example.com", "Student")
    response = client.get(
        "/portal/download/install-vscode-models.ps1",
        cookies=_portal_cookie(repo, student),
    )
    assert response.status_code == 200
    assert "install-vscode-models.ps1" in response.headers["content-disposition"]
    assert "VCRouter" in response.text
    assert "Merge-ChatLanguageModels" in response.text
    assert '"id": "vcr-auto"' in response.text
    assert "ollama_cloud@minimax-m3:cloud" not in response.text


def test_install_vscode_models_download_embeds_session_allowlist(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "Demo", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    allowed = "ollama_cloud@minimax-m3:cloud"
    other = "openrouter@minimax/minimax-m3"
    client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=_portal_cookie(repo, teacher),
        json={"model_allowlist": [allowed]},
    )
    login = client.post("/auth/google", json={"email": "student@gmail.com", "name": "Student"})
    redeem = client.post("/sessions/redeem", json={"invite_code": session["invite_code"]})
    api_key = redeem.json()["api_key"]
    student = repo.get_user_by_email("student@gmail.com")
    response = client.get(
        "/portal/download/install-vscode-models.ps1",
        cookies=_portal_cookie(repo, student),
        headers={"Authorization": f"Bearer {api_key}"},
    )
    assert response.status_code == 200
    assert '"id": "vcr-auto"' in response.text
    assert allowed not in response.text
    assert other not in response.text


def test_install_vscode_models_zip_download(tmp_path):
    client, repo, _ = _client(tmp_path)
    student = repo.upsert_google_user("student@example.com", "Student")
    response = client.get(
        "/portal/download/install-vscode-models.zip",
        cookies=_portal_cookie(repo, student),
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "install-vscode-models.zip" in response.headers["content-disposition"]
    assert response.content[:2] == b"PK"


def test_install_vscode_models_cmd_download(tmp_path):
    client, repo, _ = _client(tmp_path)
    student = repo.upsert_google_user("student@example.com", "Student")
    response = client.get(
        "/portal/download/install-vscode-models.cmd",
        cookies=_portal_cookie(repo, student),
    )
    assert response.status_code == 200
    assert "install-vscode-models.cmd" in response.headers["content-disposition"]
    assert "ExecutionPolicy Bypass" in response.text


def test_install_vscode_models_command_download_requires_login(tmp_path):
    client, _, _ = _client(tmp_path)
    response = client.get("/portal/download/install-vscode-models.command")
    assert response.status_code == 401


def test_install_vscode_models_command_download(tmp_path):
    client, repo, _ = _client(tmp_path)
    student = repo.upsert_google_user("student@example.com", "Student")
    response = client.get(
        "/portal/download/install-vscode-models.command",
        cookies=_portal_cookie(repo, student),
    )
    assert response.status_code == 200
    assert "install-vscode-models.command" in response.headers["content-disposition"]
    assert response.text.startswith("#!/bin/bash")
    assert "python3" in response.text


def test_teacher_edits_the_session_window_after_creating_it(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    created = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={
            "name": "第一堂",
            "session_at": "2026-06-21T09:00:00+00:00",
            "expires_at": "2026-06-21T11:00:00+00:00",
        },
    ).json()
    url = f"/teacher/classes/{klass['id']}/sessions/{created['id']}"

    start_only = client.patch(url, cookies=cookies, json={"session_at": "2026-06-21T08:30:00+00:00"})
    assert start_only.status_code == 200
    assert start_only.json()["session_at"] == "2026-06-21T08:30:00+00:00"
    assert start_only.json()["expires_at"] == "2026-06-21T11:00:00+00:00"

    both = client.patch(
        url,
        cookies=cookies,
        json={"session_at": "2026-06-22T09:00:00+00:00", "expires_at": "2026-06-22T12:00:00+00:00"},
    )
    assert both.status_code == 200
    assert both.json()["session_at"] == "2026-06-22T09:00:00+00:00"
    assert both.json()["expires_at"] == "2026-06-22T12:00:00+00:00"

    start_after_end = client.patch(url, cookies=cookies, json={"session_at": "2026-06-22T12:00:00+00:00"})
    end_before_start = client.patch(url, cookies=cookies, json={"expires_at": "2026-06-22T08:00:00+00:00"})
    cleared = client.patch(url, cookies=cookies, json={"session_at": ""})
    assert start_after_end.status_code == 400
    assert start_after_end.json()["detail"] == "結束時間必須晚於開始時間"
    assert end_before_start.status_code == 400
    assert cleared.status_code == 400

    listed = client.get(f"/teacher/classes/{klass['id']}/sessions", cookies=cookies).json()["items"][0]
    assert listed["session_at"] == "2026-06-22T09:00:00+00:00"
    assert listed["expires_at"] == "2026-06-22T12:00:00+00:00"


def test_ending_a_session_that_has_not_started_yet(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    cookies = _portal_cookie(repo, teacher)
    created = client.post(
        f"/teacher/classes/{klass['id']}/sessions",
        cookies=cookies,
        json={"name": "下週", "session_at": "2099-01-01T09:00:00+00:00", "expires_at": "2099-01-01T11:00:00+00:00"},
    ).json()

    ended = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{created['id']}", cookies=cookies, json={"status": "ended"}
    )

    assert ended.status_code == 200
    assert ended.json()["status"] == "ended"


def test_owner_and_admin_can_end_session_and_edit_expires(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    admin = repo.upsert_google_user("admin@school.edu", "Admin")
    other = repo.upsert_google_user("other@school.edu", "Other")
    klass = repo.create_class(teacher["id"], "AI 素養", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    teacher_cookies = _portal_cookie(repo, teacher)
    admin_cookies = _portal_cookie(repo, admin)
    other_cookies = _portal_cookie(repo, other)

    end = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=teacher_cookies,
        json={"status": "ended"},
    )
    assert end.status_code == 200
    assert end.json()["status"] == "ended"
    assert end.json()["expires_at"]

    reopen_without_expires = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=admin_cookies,
        json={"status": "active"},
    )
    assert reopen_without_expires.status_code == 400

    expires = "2026-12-31T15:00:00+00:00"
    patch_expires = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=admin_cookies,
        json={"expires_at": expires},
    )
    assert patch_expires.status_code == 200
    assert patch_expires.json()["expires_at"].startswith("2026-12-31T15:00:00")
    assert patch_expires.json()["status"] == "active"

    listing = client.get(f"/teacher/classes/{klass['id']}/sessions", cookies=admin_cookies)
    assert listing.status_code == 200
    assert listing.json()["items"][0]["status"] == "active"

    forbidden = client.patch(
        f"/teacher/classes/{klass['id']}/sessions/{session['id']}",
        cookies=other_cookies,
        json={"status": "ended"},
    )
    assert forbidden.status_code == 403


class _FakePoolGateway:
    def __init__(self, *, quarantined: bool = True):
        self.released: list[tuple[str, int]] = []
        self.quarantined = quarantined

    def pool_status(self):
        return {
            "providers": {
                "ollama_cloud": {
                    "pool": {
                        "key_count": 2,
                        "max_concurrent_per_key": 3,
                        "capacity": 6,
                        "in_flight_total": 3,
                        "waiting": 0,
                        "busy_total": 1,
                        "keys": [
                            {
                                "index": 0,
                                "label": "OLLAMA_CLOUD 1",
                                "in_flight": 2,
                                "cap": 3,
                                "quarantined": self.quarantined,
                                "quarantine_remaining_sec": 1200.0 if self.quarantined else None,
                            },
                            {
                                "index": 1,
                                "label": "OLLAMA_CLOUD 2",
                                "in_flight": 1,
                                "cap": 3,
                                "quarantined": False,
                                "quarantine_remaining_sec": None,
                            },
                        ],
                    }
                }
            }
        }

    async def release_key_quarantine(self, provider: str, index: int) -> None:
        self.released.append((provider, index))


class _ReleaseOnlyGateway:
    def __init__(self):
        self.released: list[tuple[str, int]] = []

    async def release_key_quarantine(self, provider: str, index: int) -> None:
        self.released.append((provider, index))


def test_teacher_upstream_pools_returns_every_provider_with_keys(tmp_path, monkeypatch):
    from src.infrastructure.config import ProviderSettings
    from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
    from src.infrastructure.gateways.routing_gateway import RoutingGateway

    monkeypatch.setenv("FAKE_OLLAMA_KEY_1", "fake-ollama-key-one")
    monkeypatch.setenv("FAKE_OLLAMA_KEY_2", "fake-ollama-key-two")
    monkeypatch.setenv("FAKE_OPENAI_KEY_1", "fake-openai-key-one")
    monkeypatch.setenv("FAKE_OPENAI_KEY_2", "fake-openai-key-two")
    monkeypatch.delenv("FAKE_OPENROUTER_KEY", raising=False)

    def _gateway(name, envs, cap):
        return OpenAICompatibleGateway(
            ProviderSettings(
                name=name,
                type="openai_compatible",
                base_url="https://upstream.invalid/v1",
                api_key_envs=envs,
                max_concurrent_per_key=cap,
            ),
            timeout=30.0,
        )

    routing = RoutingGateway(
        {
            "ollama_cloud": _gateway("ollama_cloud", ("FAKE_OLLAMA_KEY_1", "FAKE_OLLAMA_KEY_2"), 3),
            "openai": _gateway("openai", ("FAKE_OPENAI_KEY_1", "FAKE_OPENAI_KEY_2"), 0),
            "openrouter": _gateway("openrouter", ("FAKE_OPENROUTER_KEY",), 0),
        }
    )
    client, repo, _ = _client(tmp_path, llm_gateway=routing)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = client.get("/teacher/upstream-pools", cookies=_portal_cookie(repo, teacher))
    assert response.status_code == 200
    payload = response.json()
    assert set(payload["providers"]) == {"ollama_cloud", "openai"}
    ollama_keys = payload["providers"]["ollama_cloud"]["pool"]["keys"]
    assert [item["cap"] for item in ollama_keys] == [3, 3]
    openai_pool = payload["providers"]["openai"]["pool"]
    assert openai_pool["capacity"] is None
    assert [item["index"] for item in openai_pool["keys"]] == [0, 1]
    assert [item["cap"] for item in openai_pool["keys"]] == [None, None]
    assert [item["quarantined"] for item in openai_pool["keys"]] == [False, False]
    assert "fake-ollama-key" not in response.text
    assert "fake-openai-key" not in response.text


def test_teacher_upstream_pools_shows_quarantine_state(tmp_path):
    client, repo, _ = _client(tmp_path, llm_gateway=_FakePoolGateway())
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = client.get("/teacher/upstream-pools", cookies=_portal_cookie(repo, teacher))
    assert response.status_code == 200
    keys = response.json()["providers"]["ollama_cloud"]["pool"]["keys"]
    assert [item["label"] for item in keys] == ["OLLAMA_CLOUD 1", "OLLAMA_CLOUD 2"]
    assert keys[0]["quarantined"] is True
    assert keys[0]["quarantine_remaining_sec"] == 1200.0


def test_unauthenticated_upstream_pools_unauthorized(tmp_path):
    client, _, _ = _client(tmp_path, llm_gateway=_FakePoolGateway())
    response = client.get("/teacher/upstream-pools")
    assert response.status_code == 401


def test_student_upstream_pools_forbidden(tmp_path):
    client, repo, _ = _client(tmp_path, llm_gateway=_FakePoolGateway())
    student = repo.upsert_google_user("student@gmail.com", "Student")
    response = client.get("/teacher/upstream-pools", cookies=_portal_cookie(repo, student))
    assert response.status_code == 403


def test_teacher_can_release_key_quarantine(tmp_path):
    gateway = _FakePoolGateway()
    client, repo, _ = _client(tmp_path, llm_gateway=gateway)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = client.post(
        "/teacher/upstream-pools/ollama_cloud/keys/0/quarantine-release",
        cookies=_portal_cookie(repo, teacher),
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "provider": "ollama_cloud", "index": 0}
    assert gateway.released == [("ollama_cloud", 0)]
    assert repo.list_agent_action_audits() == []


def test_agent_can_release_quarantine_with_audit_and_cooldown(tmp_path):
    gateway = _FakePoolGateway()
    client, repo, _ = _client(tmp_path, llm_gateway=gateway)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    headers = {"X-Vans-Invocation-Channel": "webmcp"}
    path = "/teacher/upstream-pools/ollama_cloud/keys/0/quarantine-release"

    first = client.post(
        path,
        cookies=_portal_cookie(repo, teacher),
        headers=headers,
        json={"reason": "Teacher confirmed provider recovery"},
    )
    second = client.post(
        path,
        cookies=_portal_cookie(repo, teacher),
        headers=headers,
        json={"reason": "Teacher confirmed provider recovery"},
    )

    assert first.status_code == 200
    assert first.json() == {"ok": True, "provider": "ollama_cloud", "index": 0}
    assert second.status_code == 429
    assert gateway.released == [("ollama_cloud", 0)]
    audits = repo.list_agent_action_audits()
    assert len(audits) == 1
    assert audits[0]["actor_user_id"] == teacher["id"]
    assert audits[0]["action"] == "release_key_quarantine"
    assert audits[0]["class_id"] is None
    assert audits[0]["session_id"] is None
    assert audits[0]["arguments"] == {
        "key_index": 0,
        "provider": "ollama_cloud",
        "reason": "Teacher confirmed provider recovery",
    }
    assert audits[0]["invocation_channel"] == "webmcp"
    assert audits[0]["occurred_at"]


def test_agent_quarantine_release_cooldown_uses_persisted_audit(tmp_path):
    first_gateway = _FakePoolGateway()
    first_client, first_repo, _ = _client(tmp_path, llm_gateway=first_gateway)
    teacher = first_repo.upsert_google_user("teacher@school.edu", "Teacher")
    path = "/teacher/upstream-pools/ollama_cloud/keys/0/quarantine-release"
    headers = {"X-Vans-Invocation-Channel": "webmcp"}

    first = first_client.post(
        path,
        cookies=_portal_cookie(first_repo, teacher),
        headers=headers,
    )
    second_gateway = _FakePoolGateway()
    second_client, second_repo, _ = _client(tmp_path, llm_gateway=second_gateway)
    second = second_client.post(
        path,
        cookies=_portal_cookie(second_repo, teacher),
        headers=headers,
    )

    assert first.status_code == 200
    assert second.status_code == 429
    assert second_gateway.released == []
    assert len(second_repo.list_agent_action_audits()) == 1


def test_agent_cannot_release_a_key_that_is_not_quarantined(tmp_path):
    gateway = _FakePoolGateway(quarantined=False)
    client, repo, _ = _client(tmp_path, llm_gateway=gateway)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = client.post(
        "/teacher/upstream-pools/ollama_cloud/keys/0/quarantine-release",
        cookies=_portal_cookie(repo, teacher),
        headers={"X-Vans-Invocation-Channel": "webmcp"},
    )
    assert response.status_code == 400
    assert gateway.released == []
    assert repo.list_agent_action_audits() == []


def test_agent_release_fails_closed_without_quarantine_status(tmp_path):
    gateway = _ReleaseOnlyGateway()
    client, repo, _ = _client(tmp_path, llm_gateway=gateway)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = client.post(
        "/teacher/upstream-pools/ollama_cloud/keys/0/quarantine-release",
        cookies=_portal_cookie(repo, teacher),
        headers={"X-Vans-Invocation-Channel": "webmcp"},
    )
    assert response.status_code == 400
    assert gateway.released == []
    assert repo.list_agent_action_audits() == []


def test_student_cannot_release_key_quarantine(tmp_path):
    client, repo, _ = _client(tmp_path, llm_gateway=_FakePoolGateway())
    student = repo.upsert_google_user("student@gmail.com", "Student")
    response = client.post(
        "/teacher/upstream-pools/ollama_cloud/keys/0/quarantine-release",
        cookies=_portal_cookie(repo, student),
        headers={"X-Vans-Invocation-Channel": "webmcp"},
    )
    assert response.status_code == 403
    assert repo.list_agent_action_audits() == []


def _ollama_usage_router(tmp_path, monkeypatch, handler, envs: dict[str, str]):
    from src.infrastructure.config import ProviderSettings
    from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
    from src.infrastructure.gateways.routing_gateway import RoutingGateway

    for name, value in envs.items():
        monkeypatch.setenv(name, value)
    usage_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=2.0)
    ollama = OpenAICompatibleGateway(
        ProviderSettings(
            name="ollama_cloud",
            type="openai_compatible",
            base_url="https://ollama.com/v1",
            api_key_envs=tuple(envs),
            max_concurrent_per_key=3,
        ),
        timeout=30.0,
        usage_client=usage_client,
    )
    client, repo, _settings = _client(tmp_path, llm_gateway=RoutingGateway({"ollama_cloud": ollama}))
    return client, repo


def _meter_documents(request: httpx.Request, used_usd: float) -> httpx.Response:
    from datetime import datetime, timezone

    url = str(request.url)
    if url == "https://ollama.com/api/me":
        return httpx.Response(
            200,
            json={"Plan": "pro", "renews_at": "2020-01-01T00:00:00Z"},
        )
    if url == "https://ollama.com/api/usage?range=30d":
        start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return httpx.Response(
            200,
            json={
                "from": "2020-01-01T00:00:00Z",
                "buckets": [{"from": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "usage_usd": used_usd}],
            },
        )
    return httpx.Response(404, json={"error": "unexpected"})


def test_teacher_upstream_pools_include_included_monthly_usage(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        key = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
        used = 2.14271 if key == "secret-a" else 0
        return _meter_documents(request, used)

    http, repo = _ollama_usage_router(
        tmp_path,
        monkeypatch,
        handler,
        {"OLLAMA_CLOUD_API_KEY": "secret-a", "OLLAMA_CLOUD_API_KEY_2": "secret-b"},
    )
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = http.get("/teacher/upstream-pools", cookies=_portal_cookie(repo, teacher))
    assert response.status_code == 200
    keys = response.json()["providers"]["ollama_cloud"]["pool"]["keys"]
    assert [item["included_monthly_usage"]["summary"] for item in keys] == [
        "$2.14 of $60 used",
        "$0 of $60 used",
    ]
    assert "included_weekly_usage" not in keys[0]
    assert [item["in_flight"] for item in keys] == [0, 0]
    assert [item["quarantined"] for item in keys] == [False, False]
    text = response.text
    assert "secret-a" not in text
    assert "secret-b" not in text


def test_teacher_upstream_pools_include_account_credit_remaining(tmp_path, monkeypatch):
    from src.infrastructure.config import ProviderSettings
    from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
    from src.infrastructure.gateways.routing_gateway import RoutingGateway

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        key = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
        if url == "https://openrouter.ai/api/v1/credits":
            if key == "or-secret-a":
                return httpx.Response(401, json={"error": "unauthorized"})
            return httpx.Response(200, json={"data": {"total_credits": 10, "total_usage": 10.5, "limit_remaining": 1}})
        if url == "https://openrouter.ai/api/v1/key":
            if key == "or-secret-a":
                return httpx.Response(200, json={"data": {"limit": 20, "limit_reset": "monthly", "limit_remaining": 15}})
            return httpx.Response(200, json={"data": {"limit": None, "limit_reset": None, "limit_remaining": None}})
        if url.startswith("https://ollama.com/api/"):
            return _meter_documents(request, 2.5)
        return httpx.Response(404, json={"error": "unexpected"})

    for name, value in {
        "OPENROUTER_API_KEY": "or-secret-a",
        "OPENROUTER_API_KEY_2": "or-secret-b",
        "OLLAMA_CLOUD_API_KEY": "ollama-secret",
    }.items():
        monkeypatch.setenv(name, value)
    usage_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=2.0)
    openrouter = OpenAICompatibleGateway(
        ProviderSettings(
            name="openrouter",
            type="openai_compatible",
            base_url="https://openrouter.ai/api/v1",
            api_key_envs=("OPENROUTER_API_KEY", "OPENROUTER_API_KEY_2"),
            max_concurrent_per_key=6,
        ),
        timeout=30.0,
        usage_client=usage_client,
    )
    ollama = OpenAICompatibleGateway(
        ProviderSettings(
            name="ollama_cloud",
            type="openai_compatible",
            base_url="https://ollama.com/v1",
            api_key_envs=("OLLAMA_CLOUD_API_KEY",),
            max_concurrent_per_key=3,
        ),
        timeout=30.0,
        usage_client=usage_client,
    )
    http, repo, _settings = _client(
        tmp_path,
        llm_gateway=RoutingGateway({"openrouter": openrouter, "ollama_cloud": ollama}),
    )
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = http.get("/teacher/upstream-pools", cookies=_portal_cookie(repo, teacher))
    assert response.status_code == 200
    body = response.json()
    openrouter_keys = body["providers"]["openrouter"]["pool"]["keys"]
    ollama_keys = body["providers"]["ollama_cloud"]["pool"]["keys"]
    assert [item["account_credit_remaining"] for item in openrouter_keys] == [None, -0.5]
    assert openrouter_keys[0]["key_monthly_limit"]["summary"] == "$5 of $20 used"
    assert openrouter_keys[1]["key_monthly_limit"] is None
    assert "key_monthly_limit" not in ollama_keys[0]
    assert "included_monthly_usage" not in openrouter_keys[1]
    assert [item["in_flight"] for item in openrouter_keys] == [0, 0]
    assert [item["quarantined"] for item in openrouter_keys] == [False, False]
    assert ollama_keys[0]["included_monthly_usage"]["summary"] == "$2.50 of $60 used"
    assert "account_credit_remaining" not in ollama_keys[0]
    text = response.text
    assert "or-secret-a" not in text
    assert "or-secret-b" not in text
    assert "ollama-secret" not in text


@pytest.mark.parametrize("admin_key", ["admin-secret", ""])
def test_teacher_upstream_pools_show_the_openai_spend_only_with_an_admin_key(tmp_path, monkeypatch, admin_key):
    from src.infrastructure.config import ProviderSettings
    from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
    from src.infrastructure.gateways.routing_gateway import RoutingGateway

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer admin-secret"
        if request.url.path == "/v1/organization/costs":
            bucket = {"results": [{"amount": {"value": 12.5, "currency": "usd"}}]}
            return httpx.Response(200, json={"data": [bucket], "has_more": False, "next_page": None})
        return httpx.Response(200, json={"threshold_amount": 10000, "currency": "USD", "interval": "month"})

    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")
    monkeypatch.setenv("OPENAI_ADMIN_KEY", admin_key)
    openai = OpenAICompatibleGateway(
        ProviderSettings(
            name="openai",
            base_url="https://api.openai.com/v1",
            api_key_envs=("OPENAI_API_KEY",),
            admin_api_key_env="OPENAI_ADMIN_KEY",
        ),
        usage_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    http, repo, _settings = _client(tmp_path, llm_gateway=RoutingGateway({"openai": openai}))
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")

    response = http.get("/teacher/upstream-pools", cookies=_portal_cookie(repo, teacher))

    assert response.status_code == 200
    key = response.json()["providers"]["openai"]["pool"]["keys"][0]
    if admin_key:
        assert key["organization_monthly_spend"]["summary"] == "$12.50 of $100"
    else:
        assert "organization_monthly_spend" not in key
    assert "secret" not in response.text


def test_teacher_upstream_pools_isolates_usage_error_per_key(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        key = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
        if key == "secret-a":
            return httpx.Response(401, json={"error": "unauthorized"})
        return _meter_documents(request, 0.08)

    http, repo = _ollama_usage_router(
        tmp_path,
        monkeypatch,
        handler,
        {"OLLAMA_CLOUD_API_KEY": "secret-a", "OLLAMA_CLOUD_API_KEY_2": "secret-b"},
    )
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    response = http.get("/teacher/upstream-pools", cookies=_portal_cookie(repo, teacher))
    assert response.status_code == 200
    keys = response.json()["providers"]["ollama_cloud"]["pool"]["keys"]
    assert keys[0]["included_monthly_usage"] is None
    assert keys[1]["included_monthly_usage"]["summary"] == "$0.08 of $60 used"
    assert [item["in_flight"] for item in keys] == [0, 0]



def test_the_old_model_editor_prototype_is_gone(tmp_path):
    client, _, _ = _client(tmp_path)
    assert client.get("/portal/prototype/model-editor").status_code == 404


TYPE_SCALE_PX = {12, 14, 16, 20, 24, 32}
SPACING_SCALE_PX = {0, 4, 8, 12, 16, 24, 32}


def test_portal_css_font_sizes_sit_on_the_type_scale(tmp_path):
    # ADR 0045 / design-system SKILL.md: type scale 12/14/16/20/24/32, in px.
    client, _, _ = _client(tmp_path)
    css = client.get("/portal/static/portal.css").text
    # ADR 0048: the login brand panel's product name is display type, above the scale on purpose.
    css = re.sub(r"\.login-brand-title\s*\{[^}]*\}", "", css)
    off_scale = []
    for value in re.findall(r"font-size:\s*([^;}\n]+)", css):
        size = value.replace("!important", "").strip()
        if not (re.fullmatch(r"\d+(\.\d+)?px", size) and float(size[:-2]) in TYPE_SCALE_PX):
            off_scale.append(value.strip())
    assert off_scale == []


def test_portal_css_spacing_sits_on_the_spacing_scale(tmp_path):
    # Spacing scale 4/8/12/16/24/32. 1px hairlines and layout offsets above 32px are exempt;
    # rem/em spacing is not allowed.
    client, _, _ = _client(tmp_path)
    css = client.get("/portal/static/portal.css").text
    off_scale = []
    for prop, value in re.findall(r"(?<![\w-])((?:row-|column-)?gap|padding(?:-[a-z]+)?|margin(?:-[a-z]+)?):\s*([^;}\n]+)", css):
        for number, unit in re.findall(r"(-?\d*\.?\d+)(px|rem|em)\b", value):
            size = abs(float(number))
            if unit != "px":
                off_scale.append(f"{prop}: {value.strip()}")
            elif size not in SPACING_SCALE_PX and size != 1 and size <= 32:
                off_scale.append(f"{prop}: {value.strip()}")
    assert off_scale == []


def test_portal_serves_upstream_logos_as_svg(tmp_path):
    client, _, _ = _client(tmp_path)
    for name in ("ollama", "openrouter", "anthropic", "openai"):
        response = client.get(f"/portal/static/provider-{name}.svg")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/svg+xml")
        assert response.text.startswith("<svg")
    assert client.get("/portal/static/provider-other.svg").status_code == 404


def test_portal_malformed_body_keeps_fastapi_default_validation_response(tmp_path):
    """ADR-0098 只改 OpenAI 相容路徑；Portal 仍是 FastAPI 預設的 422。"""
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    app = FastAPI()
    register_error_handlers(app)
    portal = PortalUseCase(repo, settings)
    app.include_router(create_portal_router(portal, settings))
    app.include_router(create_sign_in_router(portal, settings))
    client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://testserver"})

    response = client.post("/auth/google", json={"name": "Teacher"})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail[0]["type"] == "missing"
    assert detail[0]["loc"] == ["body", "email"]


def _personal_log(
    repo, user, raw_prompt, *, message_preview="", response_preview="", api_endpoint="/v1/chat/completions"
):
    from src.domain.entities.auth import AuthContext

    repo.log_prompt(
        AuthContext(user_id=user["id"], email=user["email"], name=user["name"]),
        raw_prompt,
        raw_prompt,
        "fake-model",
        "ok",
        None,
        message_preview=message_preview,
        response_preview=response_preview,
        api_endpoint=api_endpoint,
    )


def _classroom_log(repo, teacher, student, raw_prompt):
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    context = repo.verify_api_key_context(key)
    repo.log_prompt(context, raw_prompt, raw_prompt, "fake-model", "ok", None)
    return klass


def _me_logs_setup(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    other = repo.upsert_google_user("other@example.com", "Other")
    repo.update_user(other["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    return client, repo, teacher, other, student


def test_me_prompt_logs_lists_only_the_holders_own_personal_logs(tmp_path):
    client, repo, teacher, other, student = _me_logs_setup(tmp_path)
    _personal_log(repo, teacher, "mine", message_preview="my preview", response_preview="my reply")
    _personal_log(repo, other, "theirs")
    _classroom_log(repo, teacher, student, "classroom")

    response = client.get("/me/prompt-logs", cookies=_portal_cookie(repo, teacher))

    assert response.status_code == 200
    payload = response.json()
    assert payload["limit"] == 10
    assert payload["has_filter"] is False
    assert len(payload["items"]) == 1
    item = payload["items"][0]
    assert item["message_preview"] == "my preview"
    assert item["response_preview"] == "my reply"
    assert item["api_endpoint"] == "/v1/chat/completions"
    assert "total_tokens" in item
    for hidden in ("raw_prompt", "user_name", "user_email", "class_id", "session_id", "user_id"):
        assert hidden not in item


def test_me_prompt_logs_is_empty_for_a_user_with_no_personal_logs_and_needs_sign_in(tmp_path):
    client, repo, teacher, _other, _student = _me_logs_setup(tmp_path)

    empty = client.get("/me/prompt-logs", cookies=_portal_cookie(repo, teacher))
    anonymous = client.get("/me/prompt-logs")

    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert anonymous.status_code == 401


def test_me_prompt_logs_keyword_matches_prompt_and_previews_but_not_user_name(tmp_path):
    client, repo, teacher, _other, _student = _me_logs_setup(tmp_path)
    _personal_log(repo, teacher, "alpha raw", message_preview="m1", response_preview="r1")
    _personal_log(repo, teacher, "beta raw", message_preview="needle-msg", response_preview="r2")
    _personal_log(repo, teacher, "gamma raw", message_preview="m3", response_preview="needle-reply")
    cookies = _portal_cookie(repo, teacher)

    by_raw = client.get("/me/prompt-logs", params={"keyword": "alpha"}, cookies=cookies).json()
    by_preview = client.get("/me/prompt-logs", params={"keyword": "needle"}, cookies=cookies).json()
    by_name = client.get("/me/prompt-logs", params={"keyword": "Teacher"}, cookies=cookies).json()

    assert len(by_raw["items"]) == 1 and by_raw["limit"] == 100 and by_raw["has_filter"] is True
    assert len(by_preview["items"]) == 2
    assert by_name["items"] == []


def test_me_prompt_logs_time_range_and_limit_rules(tmp_path):
    client, repo, teacher, _other, _student = _me_logs_setup(tmp_path)
    for index in range(12):
        _personal_log(repo, teacher, f"log {index:02d}")
    with repo._connect() as conn:
        for index in range(12):
            conn.execute(
                "UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?",
                (f"2026-06-{index + 1:02d}T00:00:00+00:00", f"log {index:02d}"),
            )
    cookies = _portal_cookie(repo, teacher)

    unfiltered = client.get("/me/prompt-logs", cookies=cookies).json()
    ranged = client.get(
        "/me/prompt-logs",
        params={"start_at": "2026-06-03T00:00:00+00:00", "end_at": "2026-06-05T00:00:00+00:00"},
        cookies=cookies,
    ).json()

    assert len(unfiltered["items"]) == 10
    assert unfiltered["items"][0]["created_at"].startswith("2026-06-12")
    assert len(ranged["items"]) == 3
    assert ranged["limit"] == 100


def test_me_prompt_logs_omits_archived_logs_and_leaves_the_class_list_unchanged(tmp_path):
    client, repo, teacher, _other, student = _me_logs_setup(tmp_path)
    _personal_log(repo, teacher, "old personal")
    _personal_log(repo, teacher, "new personal")
    klass = _classroom_log(repo, teacher, student, "classroom log")
    with repo._connect() as conn:
        conn.execute(
            "UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?",
            ("2026-05-01T00:00:00+00:00", "old personal"),
        )
    repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC), archive_after_days=15)
    cookies = _portal_cookie(repo, teacher)

    mine = client.get("/me/prompt-logs", cookies=cookies).json()["items"]
    class_list = client.get(f"/teacher/classes/{klass['id']}/prompt-logs", cookies=cookies).json()["items"]

    assert len(mine) == 1
    assert len(class_list) == 1
    assert class_list[0]["user_name"] == "Student"


def _personal_log_id(repo, user):
    return repo.list_personal_prompt_logs(user["id"], limit=1)[0]["id"]


def test_me_prompt_log_detail_returns_the_same_shape_as_the_class_detail(tmp_path):
    client, repo, teacher, _other, _student = _me_logs_setup(tmp_path)
    from src.domain.entities.auth import AuthContext

    repo.log_prompt(
        AuthContext(user_id=teacher["id"], email=teacher["email"], name=teacher["name"]),
        "ignored",
        "ignored",
        "fake-model",
        "ok",
        None,
        message_preview="detail me",
        response_preview="agent says hi",
        api_endpoint="/v1/chat/completions",
        messages_json='[{"role":"user","content":"detail me"},{"role":"assistant","content":"agent says hi"}]',
    )

    response = client.get(
        f"/me/prompt-logs/{_personal_log_id(repo, teacher)}", cookies=_portal_cookie(repo, teacher)
    )

    assert response.status_code == 200
    assert response.json() == {
        "messages": [
            {"role": "user", "content": "detail me"},
            {"role": "assistant", "content": "agent says hi"},
        ],
        "api_endpoint": "/v1/chat/completions",
        "response_preview": "agent says hi",
    }


def test_me_prompt_log_detail_returns_one_404_for_missing_other_and_classroom_logs(tmp_path):
    client, repo, teacher, other, student = _me_logs_setup(tmp_path)
    _personal_log(repo, other, "theirs")
    other_id = _personal_log_id(repo, other)
    klass = _classroom_log(repo, teacher, student, "classroom")
    classroom_id = repo.list_prompt_logs(teacher["id"], klass["id"], limit=1)[0]["id"]
    cookies = _portal_cookie(repo, teacher)

    responses = [client.get(f"/me/prompt-logs/{log_id}", cookies=cookies) for log_id in (other_id, classroom_id, 99999)]

    for response in responses:
        assert response.status_code == 404
        assert response.json() == {"detail": "prompt log not found"}
    assert client.get(f"/me/prompt-logs/{other_id}").status_code == 401


def test_log_resource_types_lists_every_type_for_a_signed_in_user(tmp_path):
    client, repo, teacher, _other, _student = _me_logs_setup(tmp_path)

    response = client.get("/me/log-resource-types", cookies=_portal_cookie(repo, teacher))

    assert response.status_code == 200
    keys = [item["key"] for item in response.json()]
    assert keys == ["text", "decision", "image", "transcript", "caption", "translation", "voice", "speech", "embedding", "web"]
    assert response.json()[3] == {"key": "transcript", "label": "語音轉文字（STT）"}
    assert response.json()[4] == {"key": "caption", "label": "即時字幕"}
    assert response.json()[5] == {"key": "translation", "label": "即時口譯"}
    assert client.get("/me/log-resource-types").status_code == 401


def test_me_prompt_logs_filter_by_resource_type(tmp_path):
    client, repo, teacher, _other, _student = _me_logs_setup(tmp_path)
    _personal_log(repo, teacher, "chat", api_endpoint="/v1/chat/completions")
    _personal_log(repo, teacher, "responses", api_endpoint="/v1/responses")
    _personal_log(repo, teacher, "upload", api_endpoint="/v1/audio/transcriptions")
    _personal_log(repo, teacher, "live", api_endpoint="/v1/realtime")
    _personal_log(repo, teacher, "talk", api_endpoint="/v1/realtime/conversation")
    _personal_log(repo, teacher, "translate", api_endpoint="/v1/realtime/translations")
    _personal_log(repo, teacher, "decide", api_endpoint="/v1/decisions")
    cookies = _portal_cookie(repo, teacher)

    text = client.get("/me/prompt-logs", params={"resource_type": "text"}, cookies=cookies).json()
    transcript = client.get("/me/prompt-logs", params={"resource_type": "transcript"}, cookies=cookies).json()
    caption = client.get("/me/prompt-logs", params={"resource_type": "caption"}, cookies=cookies).json()
    voice = client.get("/me/prompt-logs", params={"resource_type": "voice"}, cookies=cookies).json()
    translation = client.get("/me/prompt-logs", params={"resource_type": "translation"}, cookies=cookies).json()
    image = client.get("/me/prompt-logs", params={"resource_type": "image"}, cookies=cookies).json()
    unknown = client.get("/me/prompt-logs", params={"resource_type": "video"}, cookies=cookies)

    assert sorted(item["api_endpoint"] for item in text["items"]) == ["/v1/chat/completions", "/v1/responses"]
    assert text["has_filter"] is True and text["limit"] == 100
    assert [item["api_endpoint"] for item in transcript["items"]] == ["/v1/audio/transcriptions"]
    assert [item["api_endpoint"] for item in caption["items"]] == ["/v1/realtime"]
    assert [item["api_endpoint"] for item in voice["items"]] == ["/v1/realtime/conversation"]
    assert [item["api_endpoint"] for item in translation["items"]] == ["/v1/realtime/translations"]
    assert image["items"] == []
    assert unknown.status_code == 400


def test_teacher_prompt_logs_filter_by_resource_type(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    context = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])
    for endpoint in (
        "/v1/chat/completions",
        "/v1/images",
        "/v1/decisions",
        "/v1/audio/transcriptions",
        "/v1/realtime",
        "/v1/realtime/translations",
    ):
        repo.log_prompt(context, endpoint, endpoint, "openai@m", "ok", None, api_endpoint=endpoint)
    cookies = _portal_cookie(repo, teacher)

    decision = client.get(
        f"/teacher/classes/{klass['id']}/prompt-logs",
        params={"session_id": session["id"], "resource_type": "decision"},
        cookies=cookies,
    )
    caption = client.get(
        f"/teacher/classes/{klass['id']}/prompt-logs",
        params={"session_id": session["id"], "resource_type": "caption"},
        cookies=cookies,
    )
    translation = client.get(
        f"/teacher/classes/{klass['id']}/prompt-logs",
        params={"session_id": session["id"], "resource_type": "translation"},
        cookies=cookies,
    )
    unknown = client.get(
        f"/teacher/classes/{klass['id']}/prompt-logs", params={"resource_type": "video"}, cookies=cookies
    )

    assert decision.status_code == 200
    assert [item["api_endpoint"] for item in decision.json()["items"]] == ["/v1/decisions"]
    assert [item["api_endpoint"] for item in translation.json()["items"]] == ["/v1/realtime/translations"]
    assert [item["api_endpoint"] for item in caption.json()["items"]] == ["/v1/realtime"]
    assert unknown.status_code == 400


def _sitting_in_progress(repo, *, class_name="302 班", session_name="第 3 堂"):
    teacher = repo.get_user_by_email("teacher@school.edu") or repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], class_name, None)
    now = datetime.now(UTC).replace(microsecond=0)
    return repo.create_class_session(
        klass["id"],
        teacher["id"],
        session_name,
        session_at=(now - timedelta(minutes=10)).isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
    )


def test_my_sittings_lists_one_row_for_each_student_standing_with_its_key(tmp_path):
    client, repo, _ = _client(tmp_path)
    sitting = _sitting_in_progress(repo)
    student = repo.upsert_google_user("student@gmail.com", "小明")
    client.cookies.update(_portal_cookie(repo, student))
    redeemed = client.post("/sessions/redeem", json={"invite_code": sitting["invite_code"]}).json()

    listing = client.get("/me/sittings")

    assert listing.status_code == 200
    assert listing.json() == {
        "items": [
            {
                "class_session_id": sitting["id"],
                "class_name": "302 班",
                "session_name": "第 3 堂",
                "display_name": "小明",
                "expires_at": sitting["expires_at"],
            }
        ]
    }
    key = client.post(f"/me/sittings/{sitting['id']}/api-key")
    assert key.status_code == 200
    assert key.json() == {"api_key": redeemed["api_key"]}


def test_a_nickname_student_and_a_google_student_get_the_same_my_sittings_answer(tmp_path):
    client, repo, _ = _client(tmp_path)
    sitting = _sitting_in_progress(repo)
    redeemed = repo.redeem_invite_with_nickname(sitting["invite_code"], "小華")
    nickname_user_id = repo.verify_api_key_context(redeemed["api_key"]).user_id
    token, _ = repo.create_router_sign_in(nickname_user_id, "Test browser", sign_in_method="nickname")
    client.cookies.set("vcr_portal_session", token)

    listing = client.get("/me/sittings").json()["items"]

    assert [(row["class_session_id"], row["display_name"]) for row in listing] == [(sitting["id"], "小華")]
    assert client.post(f"/me/sittings/{sitting['id']}/api-key").json() == {"api_key": redeemed["api_key"]}


def test_a_teacher_with_no_student_role_can_use_the_student_page(tmp_path):
    client, repo, _ = _client(tmp_path)
    sitting = _sitting_in_progress(repo)
    teacher = repo.get_user_by_email("teacher@school.edu")
    repo.update_user(teacher["id"], roles=["teacher"])
    client.cookies.update(_portal_cookie(repo, teacher))

    assert client.post("/sessions/redeem", json={"invite_code": sitting["invite_code"]}).status_code == 200
    assert [row["class_session_id"] for row in client.get("/me/sittings").json()["items"]] == [sitting["id"]]
    assert client.get("/me/prompt-logs").status_code == 200


@pytest.mark.parametrize("end", ["session_ended", "class_ended"])
def test_a_student_standing_disappears_when_its_sitting_or_class_ends(tmp_path, end):
    client, repo, _ = _client(tmp_path)
    sitting = _sitting_in_progress(repo)
    student = repo.upsert_google_user("student@gmail.com", "小明")
    client.cookies.update(_portal_cookie(repo, student))
    assert client.post("/sessions/redeem", json={"invite_code": sitting["invite_code"]}).status_code == 200

    if end == "session_ended":
        repo.update_class_session(sitting["class_id"], sitting["id"], status="ended")
    else:
        repo.set_class_status(sitting["class_id"], "ended")

    assert client.get("/me/sittings").json() == {"items": []}
    assert client.post(f"/me/sittings/{sitting['id']}/api-key").status_code == 404


def test_a_disabled_student_loses_the_router_sign_in_and_the_student_page(tmp_path):
    client, repo, _ = _client(tmp_path)
    sitting = _sitting_in_progress(repo)
    student = repo.upsert_google_user("student@gmail.com", "小明")
    client.cookies.update(_portal_cookie(repo, student))
    assert client.post("/sessions/redeem", json={"invite_code": sitting["invite_code"]}).status_code == 200

    repo.set_class_member_user_status(sitting["class_id"], student["id"], "inactive")

    assert client.get("/me/sittings").status_code == 401


def test_a_sitting_that_has_not_started_is_not_a_student_standing(tmp_path):
    client, repo, _ = _client(tmp_path)
    sitting = _sitting_in_progress(repo)
    student = repo.upsert_google_user("student@gmail.com", "小明")
    repo.redeem_invite(sitting["invite_code"], student["id"])
    now = datetime.now(UTC).replace(microsecond=0)
    # The teacher moves the start later, so the seat's key is not started yet (ADR 0091).
    repo.update_class_session(
        sitting["class_id"],
        sitting["id"],
        session_at=(now + timedelta(hours=1)).isoformat(),
        expires_at=(now + timedelta(hours=2)).isoformat(),
    )
    client.cookies.update(_portal_cookie(repo, student))

    assert client.get("/me/sittings").json() == {"items": []}


def test_another_site_cannot_take_a_key_from_my_sittings(tmp_path):
    client, repo, _ = _client(tmp_path)
    sitting = _sitting_in_progress(repo)
    student = repo.upsert_google_user("student@gmail.com", "小明")
    repo.redeem_invite(sitting["invite_code"], student["id"])
    client.cookies.update(_portal_cookie(repo, student))

    response = client.post(f"/me/sittings/{sitting['id']}/api-key", headers={"Origin": "https://evil.example"})

    assert response.status_code == 403


def _without_role_rows(settings, user_id: int) -> None:
    """A user whose role table is empty, so only the legacy users.role column names a role."""
    import sqlite3

    with sqlite3.connect(settings.database.path) as conn:
        conn.execute("DELETE FROM user_roles WHERE user_id = ?", (user_id,))


@pytest.mark.parametrize(("legacy_role", "path"), [("teacher", "/teacher/classes"), ("admin", "/admin/users")])
def test_teacher_and_admin_endpoints_read_standing_from_the_role_table_only(tmp_path, legacy_role, path):
    client, repo, settings = _client(tmp_path)
    user = repo.upsert_google_user("legacy@example.com", "Legacy")
    repo.update_user(user["id"], role=legacy_role)
    cookies = _portal_cookie(repo, user)
    _without_role_rows(settings, user["id"])

    assert client.get(path, cookies=cookies).status_code == 403
    me = client.get("/auth/me", cookies=cookies).json()
    assert me["standing"] == {"admin": False, "teacher": False}


def test_auth_me_names_the_teacher_and_admin_standing(tmp_path):
    client, repo, _ = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    admin = repo.upsert_google_user("admin@school.edu", "Admin")
    student = repo.upsert_google_user("student@gmail.com", "Student")

    def standing(user):
        return client.get("/auth/me", cookies=_portal_cookie(repo, user)).json()["standing"]

    assert standing(teacher) == {"admin": False, "teacher": True}
    assert standing(admin) == {"admin": True, "teacher": True}
    assert standing(student) == {"admin": False, "teacher": False}


def _google_callback(client, settings, claims):
    oauth = GoogleOAuthService(
        client_id=settings.auth.google_client_id,
        client_secret=settings.auth.google_client_secret,
        redirect_uri="http://testserver/auth/google/callback",
        session_secret=settings.auth.session_secret,
    )
    state = oauth.create_state()
    client.cookies.set("oauth_state", state)
    with patch(
        "src.presentation.fastapi.routers.portal_router.GoogleOAuthService.exchange_code",
        new=AsyncMock(return_value=claims),
    ):
        return client.get(f"/auth/google/callback?code=fake&state={state}", follow_redirects=False)


def _revocation_events(settings) -> list[str]:
    import sqlite3

    with sqlite3.connect(settings.database.path) as conn:
        return [row[0] for row in conn.execute("SELECT event_type FROM portal_session_events WHERE event_type LIKE 'session_revoked_%'")]


def test_a_google_sign_in_as_another_user_signs_out_the_current_router_sign_in(tmp_path):
    client, repo, settings = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    old_token = _portal_cookie(repo, teacher)["vcr_portal_session"]
    client.cookies.set("vcr_portal_session", old_token)

    response = _google_callback(client, settings, GoogleUserClaims(email="student@gmail.com", name="Student", google_sub="s"))

    assert response.status_code == 302
    new_token = response.cookies.get("vcr_portal_session")
    assert new_token and new_token != old_token
    client.cookies.clear()
    assert client.get("/auth/me", cookies={"vcr_portal_session": old_token}).status_code == 401
    assert client.get("/auth/me", cookies={"vcr_portal_session": new_token}).json()["email"] == "student@gmail.com"
    assert _revocation_events(settings) == ["session_revoked_switch_user"]


def test_a_google_sign_in_as_the_same_user_is_not_a_switch(tmp_path):
    client, repo, settings = _client(tmp_path, google_client_id="cid", google_client_secret="csecret")
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    client.cookies.update(_portal_cookie(repo, teacher))

    _google_callback(client, settings, GoogleUserClaims(email="teacher@school.edu", name="Teacher", google_sub="t"))

    assert "session_revoked_switch_user" not in _revocation_events(settings)


def test_a_development_sign_in_as_another_user_signs_out_the_current_router_sign_in(tmp_path):
    client, repo, settings = _client(tmp_path)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    old_token = _portal_cookie(repo, teacher)["vcr_portal_session"]
    client.cookies.set("vcr_portal_session", old_token)

    assert client.post("/auth/google", json={"email": "student@gmail.com", "name": "Student"}).status_code == 200

    client.cookies.clear()
    assert client.get("/auth/me", cookies={"vcr_portal_session": old_token}).status_code == 401
    assert _revocation_events(settings) == ["session_revoked_switch_user"]
