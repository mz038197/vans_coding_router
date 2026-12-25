import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const portalHtml = readFileSync(
  new URL("../../../src/presentation/fastapi/web/portal.html", import.meta.url),
  "utf8",
);

function extractNamedFunction(source, name) {
  const needle = `function ${name}(`;
  const at = source.indexOf(needle);
  if (at < 0) throw new Error(`missing function ${name}`);
  const asyncPrefix = "async ";
  const start =
    at >= asyncPrefix.length && source.slice(at - asyncPrefix.length, at) === asyncPrefix
      ? at - asyncPrefix.length
      : at;
  // The body brace follows ") {"; a default such as `options = {}` comes before it.
  const brace = source.indexOf(") {", at) + 2;
  let depth = 0;
  for (let i = brace; i < source.length; i += 1) {
    if (source[i] === "{") depth += 1;
    else if (source[i] === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error(`unclosed function ${name}`);
}

function load(names, context = {}) {
  vm.createContext(context);
  for (const name of names) vm.runInContext(extractNamedFunction(portalHtml, name), context);
  return context;
}

const EXPIRES_AT = "2026-12-14T12:00:00Z";
const at = (iso) => new Date(iso).getTime();

// ---- The notice 5 minutes before the end ----

function notice(now) {
  const { portalSessionNotice } = load(["portalSessionEndTime", "portalSessionNotice"]);
  // Plain copy, so deepEqual does not compare objects across vm realms.
  return JSON.parse(JSON.stringify(portalSessionNotice(EXPIRES_AT, now)));
}

test("no notice while more than 5 minutes remain", () => {
  assert.equal(notice(at("2026-12-14T11:54:59Z")), null);
  assert.equal(notice(at("2026-12-14T10:00:00Z")), null);
});

test("the expiring notice shows when 5 minutes or less remain", () => {
  const expected = { kind: "expiring", message: "登入將在 5 分鐘後過期", action: "重新登入" };
  assert.deepEqual(notice(at("2026-12-14T11:55:00Z")), expected);
  assert.deepEqual(notice(at("2026-12-14T11:59:59Z")), expected);
});

test("no 登入已過期 notice after the end: the Portal leaves for the Sign-in Page", () => {
  assert.equal(notice(at("2026-12-14T12:00:00Z")), null);
  assert.equal(notice(at("2026-12-14T13:00:00Z")), null);
  assert.doesNotMatch(portalHtml, /'登入已過期'/);
});

test("no notice when the Portal does not know the expiry", () => {
  const { portalSessionNotice } = load(["portalSessionEndTime", "portalSessionNotice"]);
  assert.equal(portalSessionNotice(null, at("2026-12-14T11:59:00Z")), null);
});

function fakeElement() {
  return {
    hidden: true,
    textContent: "",
    innerHTML: "",
    href: "",
    attributes: {},
    setAttribute(k, v) {
      this.attributes[k] = v;
    },
  };
}

test("the expiring notice button opens the Sign-in Page, which returns to /portal", () => {
  const elements = {
    portalSessionNotice: fakeElement(),
    portalSessionNoticeText: fakeElement(),
    portalSessionNoticeAction: fakeElement(),
  };
  const context = load(["renderPortalSessionNotice"], {
    document: { getElementById: (id) => elements[id] ?? null },
  });
  context.renderPortalSessionNotice({ kind: "expiring", message: "登入將在 5 分鐘後過期", action: "重新登入" });
  assert.equal(elements.portalSessionNotice.hidden, false);
  assert.equal(elements.portalSessionNotice.attributes.role, "status");
  assert.equal(elements.portalSessionNoticeText.textContent, "登入將在 5 分鐘後過期");
  assert.equal(elements.portalSessionNoticeAction.textContent, "重新登入");
  assert.equal(elements.portalSessionNoticeAction.href, "/signin");
  context.renderPortalSessionNotice(null);
  assert.equal(elements.portalSessionNotice.hidden, true);
});

// ---- Leave for the Sign-in Page after the end (ADR 0111, VC-261) ----

function fakeShell(hidden) {
  const classes = new Set(hidden ? ["hidden"] : []);
  return {
    ...fakeElement(),
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
    },
  };
}

function fakeSessionStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    store,
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
}

const LEAVE_FUNCTIONS = [
  "api",
  "notePortalApiStatus",
  "forgetProbeApiKey",
  "leaveForSignIn",
  "stopUpstreamPoolsPoll",
  "stopCourseCardTimer",
  "portalSessionEndTime",
  "portalSessionNotice",
  "portalSessionEnded",
  "renderPortalSessionNotice",
  "updatePortalSessionNotice",
  "checkPortalSession",
  "showLoginShell",
  "showAppShell",
  "currentTeacherTabId",
];

// A fake browser for the Portal page. `respond(url)` gives the status and the body of each call.
function portalPage({ respond, now = at("2026-12-14T10:00:00Z"), activeTab = "inviteTab" }) {
  const replaced = [];
  const fetched = [];
  const alerts = [];
  const cleared = [];
  const elements = {
    appShell: fakeShell(false),
    loginShell: fakeShell(true),
    portalSessionNotice: fakeElement(),
    portalSessionNoticeText: fakeElement(),
    portalSessionNoticeAction: fakeElement(),
  };
  const avatar = { name: "王老師", clear() { this.name = ""; } };
  class FakeDate extends Date {
    static now() {
      return now;
    }
  }
  const sessionStorage = fakeSessionStorage({ vcr_probe_api_key: "probe-key-placeholder" });
  const context = load(LEAVE_FUNCTIONS, {
    Date: FakeDate,
    avatarMenu: avatar,
    portalSignedIn: false,
    portalLeaving: false,
    modelSettingsPage: null,
    portalSessionExpiresAt: null,
    upstreamPoolsTimer: 11,
    courseCardTimer: 12,
    portalSessionCheckTimer: 13,
    sessionStorage,
    location: { replace: (url) => replaced.push(url) },
    alert: (msg) => alerts.push(msg),
    clearInterval: (id) => cleared.push(id),
    startLoginNetwork() {},
    stopLoginNetwork() {},
    TEACHER_TAB_IDS: ["inviteTab", "keyTab", "classTab", "monitorTab", "probeTab", "adminTab"],
    PORTAL_TAB_KEY: "vcr_portal_tab",
    PROBE_API_KEY_STORAGE_KEY: "vcr_probe_api_key",
    document: {
      getElementById: (id) => elements[id] ?? null,
      // The menu button of the current tab.
      querySelector: (selector) =>
        String(selector).includes("tab-active") ? { dataset: { tab: activeTab } } : null,
    },
    async fetch(url) {
      fetched.push(url);
      const { status, body } = respond(url);
      const text = body === undefined ? "" : JSON.stringify(body);
      return { ok: status >= 200 && status < 300, status, statusText: String(status), async text() { return text; } };
    },
  });
  return { context, replaced, fetched, alerts, cleared, elements, sessionStorage, avatar };
}

const ME = { id: 1, roles: ["teacher"], session_expires_at: EXPIRES_AT };

// Resolves "pending" when the promise has not settled after the event loop runs.
async function settledState(promise) {
  const marker = Symbol("pending");
  const result = await Promise.race([
    promise.then(() => "resolved", () => "rejected"),
    new Promise((resolve) => setTimeout(() => resolve(marker), 20)),
  ]);
  return result === marker ? "pending" : result;
}

function signedInThenEnds() {
  let ended = false;
  const page = portalPage({
    respond: (url) => {
      if (ended) return { status: 401, body: { detail: "尚未登入" } };
      return { status: 200, body: url === "/auth/me" ? ME : {} };
    },
  });
  return { ...page, end: () => (ended = true) };
}

test("after the sign-in, a 401 replaces the page with /signin?expired=1 one time only", async () => {
  const page = signedInThenEnds();
  await page.context.api("/auth/me");
  page.end();
  const calls = [page.context.api("/me/sittings"), page.context.api("/teacher/classes"), page.context.api("/me/logs")];
  await Promise.all(calls.map(settledState));
  assert.deepEqual(page.replaced, ["/signin?expired=1"]);
});

test("the Portal hides the app, and the callers get no error and no alert", async () => {
  const page = signedInThenEnds();
  await page.context.api("/auth/me");
  page.end();
  const state = await settledState(page.context.api("/me/sittings"));
  assert.equal(state, "pending");
  assert.equal(page.elements.appShell.classList.contains("hidden"), true);
  assert.equal(page.avatar.name, "");
  assert.equal(page.elements.loginShell.classList.contains("hidden"), true);
  assert.deepEqual(page.alerts, []);
  // A call after the Portal left does not go to the server.
  const before = page.fetched.length;
  assert.equal(await settledState(page.context.api("/me/logs")), "pending");
  assert.equal(page.fetched.length, before);
});

test("before it leaves, the Portal deletes the Probe API Key and stops the poll timers", async () => {
  const page = signedInThenEnds();
  await page.context.api("/auth/me");
  page.end();
  await settledState(page.context.api("/me/sittings"));
  assert.equal(page.sessionStorage.getItem("vcr_probe_api_key"), null);
  assert.deepEqual([...page.cleared].sort(), [11, 12, 13]);
});

test("before it leaves, the Portal saves the id of the current tab (VC-268)", async () => {
  for (const tab of ["classTab", "monitorTab", "adminTab"]) {
    let ended = false;
    const page = portalPage({
      activeTab: tab,
      respond: (url) => (ended ? { status: 401, body: {} } : { status: 200, body: url === "/auth/me" ? ME : {} }),
    });
    await page.context.api("/auth/me");
    assert.equal(page.sessionStorage.getItem("vcr_portal_tab"), null);
    ended = true;
    await settledState(page.context.api("/me/sittings"));
    assert.equal(page.sessionStorage.getItem("vcr_portal_tab"), tab);
    assert.deepEqual(page.replaced, ["/signin?expired=1"]);
  }
});

test("a 401 when the page opens shows the signed-out screen and does not leave", async () => {
  const page = portalPage({ respond: () => ({ status: 401, body: { detail: "尚未登入" } }) });
  const refresh = async () => {
    await page.context.api("/auth/me");
    page.context.showAppShell();
    page.avatar.name = "王老師";
  };
  page.elements.appShell.classList.add("hidden");
  page.avatar.name = "";
  // The page starts as `refresh().catch(() => showLoginShell())`.
  await refresh().catch(() => page.context.showLoginShell());
  assert.deepEqual(page.replaced, []);
  assert.equal(page.elements.loginShell.classList.contains("hidden"), false);
  assert.equal(page.elements.appShell.classList.contains("hidden"), true);
  assert.equal(page.avatar.name, "");
});

test("a 403 after the sign-in does not leave, and the caller gets the error", async () => {
  const page = portalPage({
    respond: (url) =>
      url === "/auth/me" ? { status: 200, body: ME } : { status: 403, body: { detail: "沒有權限" } },
  });
  await page.context.api("/auth/me");
  await assert.rejects(page.context.api("/admin/users"), /沒有權限/);
  assert.deepEqual(page.replaced, []);
  assert.equal(page.elements.appShell.classList.contains("hidden"), false);
});

function clockPage(meStatus, now) {
  return portalPage({
    now,
    respond: (url) => (url === "/auth/me" ? { status: meStatus, body: meStatus === 200 ? ME : { detail: "尚未登入" } } : { status: 200, body: {} }),
  });
}

test("after the end time, the check asks /auth/me and leaves at a 401", async () => {
  const page = clockPage(401, at("2026-12-14T12:00:01Z"));
  page.context.portalSignedIn = true;
  page.context.portalSessionExpiresAt = EXPIRES_AT;
  await settledState(page.context.checkPortalSession());
  assert.deepEqual(page.fetched, ["/auth/me"]);
  assert.deepEqual(page.replaced, ["/signin?expired=1"]);
});

test("after the end time, a 200 from /auth/me does not leave", async () => {
  const page = clockPage(200, at("2026-12-14T12:00:01Z"));
  page.context.portalSignedIn = true;
  page.context.portalSessionExpiresAt = EXPIRES_AT;
  await page.context.checkPortalSession();
  assert.deepEqual(page.fetched, ["/auth/me"]);
  assert.deepEqual(page.replaced, []);
});

test("before the end time, the check does not call the server", async () => {
  const page = clockPage(401, at("2026-12-14T11:56:00Z"));
  page.context.portalSignedIn = true;
  page.context.portalSessionExpiresAt = EXPIRES_AT;
  await page.context.checkPortalSession();
  assert.deepEqual(page.fetched, []);
  assert.deepEqual(page.replaced, []);
  assert.equal(page.elements.portalSessionNoticeText.textContent, "登入將在 5 分鐘後過期");
});

test("the Probe tab's own /v1 calls do not use api(), so a wrong API Key does not leave", () => {
  const v1Fetch = extractNamedFunction(portalHtml, "v1Fetch");
  assert.doesNotMatch(v1Fetch, /\bapi\(/);
});
