"""Server-rendered Authorization Page (ADR 0094), in the Portal's monochrome tokens (ADR 0045).

Every value from a request is HTML-escaped. No page carries a key.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from urllib.parse import urlsplit

from src.application.use_cases.oauth_use_case import AuthorizationRequest
from src.application.use_cases.standing import StudentStanding

# The Portal nav wordmark's pixel V (portal.html), so both surfaces carry the same brand.
_WORDMARK_V = (
    '<svg class="wordmark-v" viewBox="0 0 12 14" shape-rendering="crispEdges" aria-hidden="true"><rect x="0" y="0" width="3" height="3" fill="currentColor"/><rect x="9" y="0" width="3" height="3" fill="currentColor"/><rect x="0" y="4" width="3" height="1" fill="currentColor"/><rect x="9" y="4" width="3" height="1" fill="currentColor"/><rect x="1" y="5" width="3" height="1" fill="currentColor"/><rect x="8" y="5" width="3" height="1" fill="currentColor"/><rect x="1" y="6" width="3" height="1" fill="currentColor"/><rect x="8" y="6" width="3" height="1" fill="currentColor"/><rect x="2" y="7" width="3" height="1" fill="currentColor"/><rect x="7" y="7" width="3" height="1" fill="currentColor"/><rect x="2" y="8" width="3" height="1" fill="currentColor"/><rect x="7" y="8" width="3" height="1" fill="currentColor"/><rect x="3" y="9" width="3" height="1" fill="currentColor"/><rect x="6" y="9" width="3" height="1" fill="currentColor"/><path d="M4 10h4v4h-4zM5 11v2h2v-2z" fill="#ff3d9a" fill-rule="evenodd"/></svg>'
)

_STYLE = """
:root {
  --font-ui: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
  --font-wordmark: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
  --radius: 6px;
  --bg-base: #ffffff; --bg-card: #ffffff; --bg-muted: #f3f4f6;
  --border: #e5e7eb; --border-strong: #d1d5db;
  --text-primary: #111827; --text-muted: #4b5563;
  --accent: #111111; --accent-fg: #ffffff; --accent-hover: #2b2b2b;
  --focus-ring: rgba(17, 24, 39, 0.3);
  --error-fg: #b91c1c; --error-bg: rgba(220, 38, 38, 0.08); --error-border: rgba(220, 38, 38, 0.3);
  color-scheme: light;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg-base: #0a0a0a; --bg-card: #0a0a0a; --bg-muted: #18181b;
    --border: #27272a; --border-strong: #3f3f46;
    --text-primary: #fafafa; --text-muted: #a1a1aa;
    --accent: #fafafa; --accent-fg: #0a0a0a; --accent-hover: #e4e4e7;
    --focus-ring: rgba(250, 250, 250, 0.35);
    --error-fg: #fca5a5; --error-bg: rgba(248, 113, 113, 0.1); --error-border: rgba(248, 113, 113, 0.35);
    color-scheme: dark;
  }
}
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
  padding: 24px 16px; background: var(--bg-base); color: var(--text-primary);
  font-family: var(--font-ui); line-height: 1.5; }
main { width: 100%; max-width: 400px; background: var(--bg-card); border: 1px solid var(--border);
  border-radius: 12px; padding: 32px 28px; }
.wordmark { font-family: var(--font-wordmark); font-weight: 700; font-size: 20px; line-height: 1.2; white-space: nowrap; margin: 0 0 24px; }
/* The Portal nav's pixel V (ADR 0084): a 12x14 grid sized to the top of the C. */
.wordmark-v { width: calc(0.72em * 12 / 14); height: 0.72em; margin-right: -1px; vertical-align: baseline; }
.sr-only { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden;
  clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
h1 { font-size: 22px; font-weight: 650; margin: 0 0 8px; }
p { margin: 0 0 16px; }
.muted { color: var(--text-muted); font-size: 14px; }
label { display: block; font-size: 14px; font-weight: 550; margin: 16px 0 6px; }
input[type=text] { width: 100%; height: 40px; padding: 0 12px; font: inherit; font-size: 16px;
  color: var(--text-primary); background: var(--bg-card); border: 1px solid var(--border-strong); border-radius: var(--radius); }
input[type=text]:focus-visible, button:focus-visible, a:focus-visible { outline: 3px solid var(--focus-ring); outline-offset: 1px; }
.code { font-family: "Fira Code", ui-monospace, "SF Mono", Consolas, monospace; text-transform: uppercase; letter-spacing: 0.08em; }
button, .button { display: flex; align-items: center; justify-content: center; width: 100%; height: 42px; margin-top: 20px;
  font: inherit; font-size: 15px; font-weight: 600; border-radius: var(--radius); cursor: pointer; text-decoration: none; }
.primary { background: var(--accent); color: var(--accent-fg); border: 1px solid var(--accent); }
.primary:hover { background: var(--accent-hover); }
.secondary { background: transparent; color: var(--text-primary); border: 1px solid var(--border-strong); }
.secondary:hover { background: var(--bg-muted); }
.divider { display: flex; align-items: center; gap: 12px; margin: 20px 0 0; color: var(--text-muted); font-size: 13px; }
.divider::before, .divider::after { content: ""; flex: 1; border-top: 1px solid var(--border); }
.divider + button { margin-top: 12px; }
.error { color: var(--error-fg); background: var(--error-bg); border: 1px solid var(--error-border);
  border-radius: var(--radius); padding: 10px 12px; font-size: 14px; margin: 0 0 16px; }
.hint { color: var(--text-muted); font-size: 13px; margin: 8px 0 0; }
details.invite { margin-top: 20px; border-top: 1px solid var(--border); padding-top: 12px; }
details.invite > summary { cursor: pointer; font-size: 15px; font-weight: 600; padding: 8px 0; }
details.invite > summary:focus-visible { outline: 3px solid var(--focus-ring); outline-offset: 1px; }
"""


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="referrer" content="same-origin" />
  <title>{escape(title)} · VCRouter</title>
  <style>{_STYLE}</style>
</head>
<body>
  <main>
    <p class="wordmark"><span class="sr-only">V</span>{_WORDMARK_V}CRouter</p>
{body}
  </main>
</body>
</html>
"""


def _error(message: str | None) -> str:
    if not message:
        return ""
    return f'    <p class="error" role="alert">{escape(message)}</p>\n'


def _hidden(request: AuthorizationRequest) -> str:
    return "\n".join(
        f'      <input type="hidden" name="{escape(name)}" value="{escape(value)}" />'
        for name, value in request.parameters().items()
    )


def _registered_note(request: AuthorizationRequest) -> str:
    """For a Registered Client: nobody checked its name, and where it runs (ADR 0106)."""
    if not request.client.registered:
        return ""
    host = urlsplit(request.redirect_uri).hostname
    if request.redirects_to_this_computer:
        where = "它在這台電腦上執行。"
    elif host in ("vscode.dev", "insiders.vscode.dev"):
        where = "它在 VS Code 網頁版執行。"
    else:
        where = f"完成後會回到 {host or request.redirect_uri}。"
    return f'    <p class="hint">這個程式是自己登記的，VCRouter 沒有確認它的名字。{escape(where)}</p>\n'


# What a student request asks for (ADR 0109): the key, or only who the student is.
_KEY_PURPOSE = "要取得你在這堂課的 Classroom API Key。"
_IDENTITY_PURPOSE = "要確認你是哪一位學生、在哪一堂課。"


def _student_purpose(request: AuthorizationRequest) -> str:
    return _KEY_PURPOSE if request.gives_key else _IDENTITY_PURPOSE


def _google_block(label: str, kind: str, hint: str = "") -> str:
    """The one Google button of a Sign-in Page form, with its notes (VC-249).

    The caller puts it in the same form as the Invite Code, so a typed code goes along with it.
    The caller also puts it after 「以暱稱加入」, so Enter in a field still presses 「以暱稱加入」.
    The button skips the form's checks (``formnovalidate``): the router decides if Google needs the code.
    """
    hint_line = f'\n      <p class="hint">{hint}</p>' if hint else ""
    return f"""
      <div class="divider">或</div>
      <button class="{kind}" type="submit" name="method" value="google" formnovalidate>{label}</button>{hint_line}
      <p class="hint">暱稱和 Google 帳號是兩位不同的學生，請每次用同一種方式加入。</p>"""


def _invite_fields(invite_code: str, nickname: str, *, signed_in_as: str | None = None) -> str:
    """The Invite Code, then Nickname Redeem: the one copy of this block (ADR 0113).

    The Sign-in Page uses it in Portal mode and in student mode, and puts its one Google
    button after it. With ``signed_in_as`` (student mode, after 「用其他邀請碼」) the person
    who is signed in takes the seat first, with no Google and no nickname (``method=current``);
    a nickname makes another student.
    """
    invite = f"""      <label for="invite_code">邀請碼</label>
      <input id="invite_code" class="code" type="text" name="invite_code" value="{escape(invite_code)}"
        autocomplete="off" autocapitalize="characters" spellcheck="false" required />"""
    nickname_fields = f"""      <label for="nickname">暱稱</label>
      <input id="nickname" type="text" name="nickname" value="{escape(nickname)}" maxlength="64"
        autocomplete="nickname" spellcheck="false" />
      <p class="hint">同一堂課用同一個暱稱，就是同一位學生。大小寫不同就是不同的暱稱。</p>"""
    if signed_in_as is None:
        return f"""{invite}
{nickname_fields}
      <button class="primary" type="submit" name="method" value="nickname">以暱稱加入</button>"""
    return f"""{invite}
      <button class="primary" type="submit" name="method" value="current">以 {escape(signed_in_as)} 加入</button>
      <p class="hint">你目前以「{escape(signed_in_as)}」登入。用暱稱的學生，只能這樣加入自己班級的課堂。</p>
      <div class="divider">或以另一位學生加入</div>
{nickname_fields}
      <button class="secondary" type="submit" name="method" value="nickname">以暱稱加入</button>"""


SIGN_IN_PATH = "/signin"
EXPIRED_NOTICE = "登入已過期，請重新登入"


def sign_in_page(
    *,
    google: bool,
    error: str | None = None,
    invite_code: str = "",
    nickname: str = "",
    expired: bool = False,
) -> str:
    """The Sign-in Page in Portal mode (ADR 0113): 「用邀請碼加入」, then one Google button.

    「用邀請碼加入」 opens the Invite Code, then Nickname Redeem. The Google button (VC-249)
    joins the sitting of a typed Invite Code; with no code it only signs in. One form holds
    both, and it posts only to the Sign-in Page.

    ``expired`` (VC-265) shows the fixed 「登入已過期」 notice when no other notice shows.
    """
    if expired and not error:
        error = EXPIRED_NOTICE
    opened = " open" if (invite_code or nickname or not google) else ""
    google_choice = (
        _google_block(
            "以 Google 帳號登入",
            "primary",
            "老師直接按這個按鈕登入。學生有填邀請碼，就用 Google 帳號加入那堂課；沒填，就只登入。",
        )
        if google
        else ""
    )
    body = f"""    <h1>登入</h1>
    <p class="muted">登入後回到 VCRouter Portal。</p>
{_error(error)}    <form method="post" action="{SIGN_IN_PATH}">
      <details class="invite"{opened}>
        <summary>用邀請碼加入</summary>
{_invite_fields(invite_code, nickname)}
      </details>{google_choice}
    </form>"""
    return _page("登入", body)


AUTHORIZE_SIGN_IN_PATH = "/oauth/signin"


def authorize_sign_in_page(
    request: AuthorizationRequest,
    pending_id: str,
    *,
    google: bool,
    error: str | None = None,
    invite_code: str = "",
    nickname: str = "",
    signed_in_as: str | None = None,
) -> str:
    """The Sign-in Page for one OAuth Client's request (ADR 0113).

    It names the client and what the client gets. A Registered Client's name is marked
    unverified, with where it runs. This text is the person's consent for a fresh sign-in,
    so the Authorization Page then sends the result without a second page.

    - **student mode** (``student`` in the scope): the Invite Code, then Nickname Redeem, then one
      Google button, which also needs the Invite Code.
      With ``signed_in_as``, the signed-in person may also take the seat directly.
    - **teacher mode** (``teacher``): Google only.

    Each form carries the id of its pending request, and posts only to the Sign-in Page.
    """
    pending = f'      <input type="hidden" name="pending" value="{escape(pending_id)}" />'
    client = _client_label(request)
    if request.is_student:
        body = f"""    <h1>加入課堂</h1>
    <p class="muted">{client}{escape(_student_purpose(request))}請輸入老師給的邀請碼，再用暱稱加入。</p>
{_registered_note(request)}{_error(error)}    <form method="post" action="{AUTHORIZE_SIGN_IN_PATH}">
{pending}
{_invite_fields(invite_code, nickname, signed_in_as=signed_in_as)}{_google_block("以 Google 帳號加入", "secondary") if google else ""}
    </form>"""
        return _page("加入課堂", body)
    body = f"""    <h1>教師登入</h1>
    <p class="muted">{client}要確認你是 VCRouter 的教師。只有教師或管理員帳號可以登入。</p>
{_registered_note(request)}{_error(error)}    <form method="post" action="{AUTHORIZE_SIGN_IN_PATH}">
{pending}
      <button class="primary" type="submit" name="method" value="google">以 Google 帳號登入</button>
    </form>"""
    return _page("教師登入", body)


@dataclass(frozen=True)
class ConfirmOption:
    """One "以 … 繼續" button: its label line and the form fields it sends."""

    label: str
    fields: tuple[tuple[str, str], ...]


def student_choice_options(standings: Sequence[StudentStanding]) -> list[ConfirmOption]:
    """One button for each student Standing of the signed-in user (ADR 0113)."""
    return [
        ConfirmOption(
            label=f"以 {s.display_name} 繼續（{s.class_name}・{s.session_name}）",
            fields=(("method", "continue"), ("class_session_id", str(s.class_session_id))),
        )
        for s in standings
    ]


def _client_label(request: AuthorizationRequest) -> str:
    """The client's name in quotes; a Registered Client's name is marked unverified (ADR 0106, 0108)."""
    label = f"「{escape(request.client_name)}」"
    return f"{label}（未經驗證的名稱）" if request.client.registered else label


def _button_form(request: AuthorizationRequest, fields: Sequence[tuple[str, str]], label: str, kind: str) -> str:
    return f"""    <form method="post" action="/oauth/authorize">
{_hidden(request)}
{_fields(fields)}
      <button class="{kind}" type="submit">{escape(label)}</button>
    </form>"""


def confirm_page(
    request: AuthorizationRequest,
    options: Sequence[ConfirmOption],
    *,
    signed_in_as: str,
    other_invite: bool,
    purpose: str | None = None,
    error: str | None = None,
) -> str:
    """The confirmation page for a Router Sign-in that existed before this request (ADR 0113).

    Each option is its own form, so a button sends only its own fields. 「用其他邀請碼」
    (``method=other_invite``) opens the Sign-in Page for the same request. 「不是我」
    (``method=not_me``) is a Sign-out, then the Sign-in Page for the same request.
    """
    buttons = [_button_form(request, option.fields, option.label, "primary") for option in options]
    if other_invite:
        buttons.append(_button_form(request, (("method", "other_invite"),), "用其他邀請碼", "secondary"))
    buttons.append(_button_form(request, (("method", "not_me"),), "不是我", "secondary"))
    if purpose is None:
        purpose = _student_purpose(request)
    who = f"目前登入的是「{escape(signed_in_as)}」。" if signed_in_as else ""
    none_left = "" if options or not other_invite else '    <p class="hint">你目前沒有進行中的課堂可以繼續。</p>\n'
    body = f"""    <h1>確認身分</h1>
    <p class="muted">{_client_label(request)}{escape(purpose)}{who}請確認你是誰。</p>
{_registered_note(request)}{_error(error)}{none_left}{chr(10).join(buttons)}"""
    return _page("確認身分", body)


def student_confirm_page(
    request: AuthorizationRequest,
    standings: Sequence[StudentStanding],
    signed_in_as: str,
    *,
    error: str | None = None,
) -> str:
    """The confirmation page for a student request: one button for each student Standing (ADR 0113)."""
    return confirm_page(
        request, student_choice_options(standings), signed_in_as=signed_in_as, other_invite=True, error=error
    )


def teacher_confirm_page(request: AuthorizationRequest, display_name: str, *, error: str | None = None) -> str:
    """The confirmation page for ``openid teacher`` when the Router Sign-in's user has a teacher or admin Standing."""
    return confirm_page(
        request,
        [ConfirmOption(label=f"以 {display_name} 繼續", fields=(("method", "continue"),))],
        signed_in_as="",
        other_invite=False,
        purpose="要確認你是 VCRouter 的教師。",
        error=error,
    )


def _fields(fields: Sequence[tuple[str, str]]) -> str:
    return "\n".join(
        f'      <input type="hidden" name="{escape(name)}" value="{escape(value)}" />' for name, value in fields
    )


def teacher_only_page(request: AuthorizationRequest, display_name: str, back_url: str) -> str:
    who = f"「{escape(display_name)}」" if display_name else "這個帳號"
    body = f"""    <h1>此登入僅限教師</h1>
    <p class="error" role="alert">你登入的 Google 帳號{who}不是 VCRouter 的教師或管理員，無法登入「{escape(request.client_name)}」。</p>
    <p class="muted">若你是教師，請改用學校的教師 Google 帳號，或請管理員為你開通教師身分。</p>
    <a class="button secondary" href="{escape(back_url)}">返回「{escape(request.client_name)}」</a>"""
    return _page("此登入僅限教師", body)


def refusal_page(message: str) -> str:
    body = f"""    <h1>無法完成授權</h1>
    <p class="error" role="alert">{escape(message)}</p>
    <p class="muted">請回到原本的應用程式重新開始；若一直看到這個畫面，請告訴老師。</p>"""
    return _page("無法完成授權", body)


def _script_string(value: str) -> str:
    """``value`` as a JavaScript string literal that is safe inside an inline ``<script>``."""
    return json.dumps(value).replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")


def return_page(callback_url: str, *, failed: bool = False) -> str:
    """The Return Page: hand the result to an editor callback that a browser tab cannot show.

    The page opens ``callback_url`` when it loads; the button opens the same URL
    if the browser does not. It shows no code, Display Name, or Class name.
    With ``failed``, the callback carries an error and the page says the join did not complete.
    """
    title = "無法完成加入" if failed else "已加入課堂"
    message = "無法完成加入，請回到 VS Code 查看原因。" if failed else "正在開啟 VS Code。若沒有自動開啟，請按下方按鈕。"
    hint = "" if failed else '\n    <p class="hint">完成後可以關閉這個分頁。</p>'
    body = f"""    <h1>{title}</h1>
    <p class="muted">{message}</p>
    <a class="button primary" href="{escape(callback_url)}">開啟 VS Code</a>{hint}
    <script>window.location.href = {_script_string(callback_url)};</script>"""
    return _page(title, body)
