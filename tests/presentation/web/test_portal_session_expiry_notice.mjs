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

function notice(now, lastApiStatus = 200) {
  const { portalSessionNotice } = load(["portalSessionNotice"]);
  // Plain copy, so deepEqual does not compare objects across vm realms.
  return JSON.parse(JSON.stringify(portalSessionNotice(EXPIRES_AT, now, lastApiStatus)));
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

test("the expired notice shows when an API call returns 401", () => {
  assert.deepEqual(notice(at("2026-12-14T10:00:00Z"), 401), {
    kind: "expired",
    message: "登入已過期",
    action: "使用 Google 帳號登入",
  });
});

test("the expired notice shows when the expiry time has passed", () => {
  assert.equal(notice(at("2026-12-14T12:00:00Z")).kind, "expired");
});

test("no notice when the Portal does not know the expiry", () => {
  const { portalSessionNotice } = load(["portalSessionNotice"]);
  assert.equal(portalSessionNotice(null, at("2026-12-14T11:59:00Z"), 200), null);
});

function fakeElement() {
  return { hidden: true, textContent: "", href: "", attributes: {}, setAttribute(k, v) { this.attributes[k] = v; } };
}

function loadRender({ oauthEnabled }) {
  const elements = {
    portalSessionNotice: fakeElement(),
    portalSessionNoticeText: fakeElement(),
    portalSessionNoticeAction: fakeElement(),
  };
  const context = load(["renderPortalSessionNotice"], {
    portalOauthEnabled: oauthEnabled,
    document: { getElementById: (id) => elements[id] ?? null },
  });
  return { context, elements };
}

test("the Google sign-in button returns the user to /portal", () => {
  const { context, elements } = loadRender({ oauthEnabled: true });
  context.renderPortalSessionNotice({ kind: "expired", message: "登入已過期", action: "使用 Google 帳號登入" });
  assert.equal(elements.portalSessionNotice.hidden, false);
  assert.equal(elements.portalSessionNoticeText.textContent, "登入已過期");
  assert.equal(elements.portalSessionNoticeAction.textContent, "使用 Google 帳號登入");
  // Google login always comes back to /portal.
  assert.equal(elements.portalSessionNoticeAction.href, "/auth/google/login");
});

test("with no Google login, the button opens /portal to show the dev sign-in", () => {
  const { context, elements } = loadRender({ oauthEnabled: false });
  context.renderPortalSessionNotice({ kind: "expiring", message: "登入將在 5 分鐘後過期", action: "重新登入" });
  assert.equal(elements.portalSessionNoticeAction.href, "/portal");
});

test("no notice hides the notice", () => {
  const { context, elements } = loadRender({ oauthEnabled: true });
  elements.portalSessionNotice.hidden = false;
  context.renderPortalSessionNotice(null);
  assert.equal(elements.portalSessionNotice.hidden, true);
});

test("api() tells the Portal the status of each response", async () => {
  const statuses = [];
  const context = load(["api"], {
    async fetch() {
      return { ok: false, status: 401, statusText: "Unauthorized", async text() { return '{"detail":"尚未登入"}'; } };
    },
    notePortalApiStatus(status) {
      statuses.push(status);
    },
  });
  await assert.rejects(context.api("/auth/sessions"), /尚未登入/);
  assert.deepEqual(statuses, [401]);
});

function loadNoticeFlow({ expiresAt }) {
  const elements = {
    portalSessionNotice: fakeElement(),
    portalSessionNoticeText: fakeElement(),
    portalSessionNoticeAction: fakeElement(),
  };
  const context = load(
    ["portalSessionNotice", "renderPortalSessionNotice", "updatePortalSessionNotice", "notePortalApiStatus"],
    {
      portalSessionExpiresAt: expiresAt,
      lastPortalApiStatus: null,
      portalOauthEnabled: true,
      document: { getElementById: (id) => elements[id] ?? null },
    },
  );
  return { context, elements };
}

test("a 401 after sign-in shows 登入已過期 with the Google sign-in button", () => {
  const { context, elements } = loadNoticeFlow({ expiresAt: "2999-01-01T00:00:00Z" });
  context.notePortalApiStatus(401);
  assert.equal(elements.portalSessionNotice.hidden, false);
  assert.equal(elements.portalSessionNoticeText.textContent, "登入已過期");
  assert.equal(elements.portalSessionNoticeAction.textContent, "使用 Google 帳號登入");
  assert.equal(elements.portalSessionNoticeAction.href, "/auth/google/login");
});

test("a 401 on a first visit with no sign-in does not show 登入已過期", () => {
  const { context, elements } = loadNoticeFlow({ expiresAt: null });
  context.notePortalApiStatus(401);
  assert.equal(elements.portalSessionNotice.hidden, true);
  assert.equal(elements.portalSessionNoticeText.textContent, "");
});
