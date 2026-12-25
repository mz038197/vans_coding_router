// Unsaved edits of the model settings page at a sign-out and at the end of the sign-in (ADR 0122).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const web = "../../../src/presentation/fastapi/web/";
const read = (path) => readFileSync(new URL(web + path, import.meta.url), "utf8").replaceAll("\r\n", "\n");
const portalHtml = read("portal.html");
const DOCUMENT = [{ shelves: { textShelf: ["openai@a", "openai@b"] }, models: [{ id: "openai@a", name: "A" }, { id: "openai@b", name: "B" }] }];
const settle = () => new Promise((resolve) => { setTimeout(resolve, 20); });

function functionOf(name) {
  const found = portalHtml.match(new RegExp(`    (?:async )?function ${name}\\([\\s\\S]*?\\n    }\\n`));
  assert.ok(found, `missing function ${name}`);
  return found[0];
}

function fakeElement() {
  return {
    dataset: {}, textContent: "", innerHTML: "", open: false, isConnected: true,
    classList: { toggle() {}, remove() {}, add() {} },
    showModal() { this.open = true; },
    close() { this.open = false; },
    focus() {},
    querySelector: () => null,
  };
}

// The Portal functions and the page, with only the elements that they use.
// `server(url, method)` gives { status, body }.
async function openPage(server, { template = false } = {}) {
  const seen = { left: 0, replaced: [], reloads: 0, calls: [] };
  const probe = { stored: "vcr_sk_probe", input: { value: "vcr_sk_probe" } };
  const elements = new Map();
  const handlers = {};
  const host = {
    ...fakeElement(),
    contains: () => false,
    addEventListener: (type, handler) => { (handlers[type] ??= []).push(handler); },
    querySelectorAll: () => [],
    querySelector(selector) {
      if (!/^\[data-(slot|dialog)="/.test(selector)) return null;
      if (!elements.has(selector)) elements.set(selector, fakeElement());
      return elements.get(selector);
    },
  };
  const window = { addEventListener: (type, handler) => { (handlers[type] ??= []).push(handler); } };
  const box = vm.createContext({
    window, host, URLSearchParams, AbortController, setTimeout, clearInterval() {}, CSS: { escape: (text) => text },
    document: { addEventListener() {}, getElementById: (id) => (id === "probeApiKey" ? probe.input : null), activeElement: null },
    sessionStorage: { setItem() {}, removeItem: (key) => { if (key === "probe") probe.stored = null; } },
    location: { replace: (url) => seen.replaced.push(url), reload: () => { seen.reloads += 1; } },
    avatarMenu: { clear() {} }, stopUpstreamPoolsPoll() {}, stopCourseCardTimer() {}, currentTeacherTabId: () => "classTab",
    PORTAL_TAB_KEY: "", PROBE_API_KEY_STORAGE_KEY: "probe", lastTeacherKey: "vcr_sk_probe",
    fetch: async (url, { method = "GET" } = {}) => {
      seen.calls.push(`${method} ${url}`);
      const { status = 200, body = {} } = server(url, method) ?? {};
      return { ok: status < 300, status, statusText: "", text: async () => JSON.stringify(body) };
    },
    onLeave: () => { seen.left += 1; },
  });
  for (const file of ["catalog.js", "tiers.js", "draft.js", "settings_file.js", "view.js", "tiers_view.js", "page.js"]) {
    vm.runInContext(read(`model_settings/${file}`), box);
  }
  vm.runInContext(`let portalSignedIn = true, portalLeaving = false, portalSessionCheckTimer = null;
    ${["api", "notePortalApiStatus", "forgetProbeApiKey", "leaveForSignIn", "logout"].map(functionOf).join("\n")}
    const modelSettingsPage = window.VansModelSettings.page.mount({
      host, source: ${template
        ? "window.VansModelSettings.page.templateSource({ request: api })"
        : "window.VansModelSettings.page.classSessionSource({ request: api, classId: 1, sessionId: 2 })"},
      onLeave, downloadFile() {}, skipsWarning: () => portalLeaving,
    });
    this.api = api; this.logout = logout;`, box);
  await settle();
  const message = host.querySelector('[data-dialog="message"]');
  return {
    seen,
    probeKeys: () => [probe.stored, probe.input.value, box.lastTeacherKey].filter(Boolean),
    api: box.api,
    logout: box.logout,
    click: (act, data = {}) => handlers.click.forEach((run) => run({ target: { closest: () => ({ dataset: { act, ...data } }) } })),
    message: () => (message.open ? message.innerHTML.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ") : ""),
    // Esc closes a dialog with no click.
    escape: () => { message.close(); handlers.close.forEach((run) => run({ target: message })); },
    status: () => host.querySelector('[data-slot="status"]').textContent,
    warnsBeforeUnload() {
      let warned = false;
      handlers.beforeunload.forEach((run) => run({ preventDefault: () => { warned = true; } }));
      return warned;
    },
  };
}

function classServer() {
  const state = { signedIn: true, userId: 7, saved: [] };
  const server = (url, method) => {
    if (url === "/auth/logout") return state.logoutAnswer ?? { body: { success: true } };
    if (!state.signedIn) return { status: 401, body: { detail: "尚未登入" } };
    if (url === "/auth/me") return { body: { id: state.userId } };
    if (url === "/teacher/upstream-model-catalog/full") return { body: { models: [], provider_features: {}, unread_providers: [] } };
    if (url === "/teacher/auto-tier-defaults") return { body: { items: [] } };
    if (method === "PATCH" || method === "PUT") state.saved.push(url);
    if (url === "/teacher/router-model-template") return { body: DOCUMENT };
    return { body: { session_chat_language_models: DOCUMENT, classroom_model_choice: "picked" } };
  };
  return { state, server };
}
const LOGOUT = "POST /auth/logout";
const edit = (page) => page.click("remove", { id: "openai@a" });

/* ---------- The sign-out ---------- */

test("a sign-out with no unsaved edits asks nothing", async () => {
  const page = await openPage(classServer().server);
  await page.logout();
  assert.equal(page.message(), "");
  assert.ok(page.seen.calls.includes(LOGOUT));
  assert.equal(page.seen.reloads, 1);
});

test("a sign-out with unsaved edits first asks the question of 取消", async () => {
  const page = await openPage(classServer().server);
  edit(page);
  page.click("cancel");
  const question = page.message();
  assert.match(question, /要放棄修改嗎/);
  page.click("close-dialog");
  page.logout();
  await settle();
  assert.equal(page.message(), question);
  assert.ok(!page.seen.calls.includes(LOGOUT));
  page.click("discard");
  await settle();
  assert.ok(page.seen.calls.includes(LOGOUT));
  assert.equal(page.seen.reloads, 1);
  assert.equal(page.warnsBeforeUnload(), false, "the browser does not ask a second time");
});

for (const [name, close] of [["繼續編輯", (page) => { page.click("close-dialog"); }], ["Esc", (page) => page.escape()]]) {
  test(`${name} keeps the teacher signed in, and 取消 still works after it`, async () => {
    const page = await openPage(classServer().server);
    edit(page);
    page.logout();
    await settle();
    close(page);
    await settle();
    assert.ok(!page.seen.calls.includes(LOGOUT));
    assert.equal(page.status(), "尚未儲存");
    page.click("cancel");
    page.click("discard");
    await settle();
    assert.equal(page.seen.left, 1);
    assert.ok(!page.seen.calls.includes(LOGOUT));
  });
}

test("a sign-out that fails keeps the edits and the warning of the browser", async () => {
  const { state, server } = classServer();
  state.logoutAnswer = { status: 500, body: { detail: "壞了" } };
  const page = await openPage(server);
  edit(page);
  const out = assert.rejects(page.logout(), /壞了/);
  await settle();
  page.click("discard");
  await out;
  assert.equal(page.seen.reloads, 0);
  assert.equal(page.status(), "尚未儲存");
  assert.equal(page.message(), "");
  assert.equal(page.warnsBeforeUnload(), true);
});

/* ---------- The end of the sign-in ---------- */

test("儲存 after the end of the sign-in keeps the edits, and works after a new sign-in", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  state.signedIn = false;
  page.click("save");
  await settle();
  assert.deepEqual(page.seen.replaced, []);
  assert.match(page.message(), /登入已經過期.*修改還在.*另一個分頁.*重新登入.*「儲存」/);
  assert.equal(page.status(), "尚未儲存");
  page.click("close-dialog");
  state.signedIn = true;
  page.click("save");
  await settle();
  assert.equal(state.saved.length, 1);
  assert.equal(page.status(), "已儲存");
});

test("a different call that finds the end of the sign-in says it one time, and keeps the edits", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  state.signedIn = false;
  await assert.rejects(page.api("/auth/me"), /尚未登入/);
  assert.match(page.message(), /登入已經過期/);
  page.click("close-dialog");
  await assert.rejects(page.api("/auth/me"));
  assert.equal(page.message(), "");
  assert.deepEqual(page.seen.replaced, []);
});

test("the end of the sign-in does not take away a question that is open", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  page.click("cancel");
  state.signedIn = false;
  await assert.rejects(page.api("/auth/me"));
  assert.match(page.message(), /要放棄修改嗎/);
});

test("with no unsaved edits, the Portal leaves for the Sign-in Page", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  state.signedIn = false;
  page.click("save");
  await settle();
  assert.deepEqual(page.seen.replaced, ["/signin?expired=1"]);
});

test("the message after 儲存 is the one message of this end of the sign-in", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  state.signedIn = false;
  page.click("save");
  await settle();
  page.click("close-dialog");
  await assert.rejects(page.api("/auth/me"));
  assert.equal(page.message(), "");
  page.click("save");
  await settle();
  assert.match(page.message(), /登入已經過期/, "儲存 always gives the reason");
});

test("a second end of the sign-in has its own message, also with no save between them", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  for (let end = 1; end <= 2; end += 1) {
    state.signedIn = false;
    await assert.rejects(page.api("/auth/me"));
    assert.match(page.message(), /登入已經過期/, `end ${end}`);
    page.click("close-dialog");
    state.signedIn = true;
    await page.api("/teacher/classes");
  }
  assert.equal(page.status(), "尚未儲存");
});

test("after the question about unsaved edits closes, the next call says that the sign-in ended", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  page.click("cancel");
  state.signedIn = false;
  await assert.rejects(page.api("/auth/me"));
  page.click("close-dialog");
  await assert.rejects(page.api("/auth/me"));
  assert.match(page.message(), /登入已經過期/);
});

for (const template of [false, true]) {
  test(`儲存 with another account stores nothing and keeps the edits (${template ? "template" : "class"})`, async () => {
    const { state, server } = classServer();
    const page = await openPage(server, { template });
    edit(page);
    state.signedIn = false;
    page.click("save");
    await settle();
    page.click("close-dialog");
    Object.assign(state, { signedIn: true, userId: 8 });
    page.click("save");
    await settle();
    assert.deepEqual(state.saved, []);
    assert.match(page.message(), /另一個帳號.*修改還在.*原本的帳號.*「儲存」/);
    assert.equal(page.status(), "尚未儲存");
    page.click("close-dialog");
    state.userId = 7;
    page.click("save");
    await settle();
    assert.equal(state.saved.length, 1);
    assert.equal(page.status(), "已儲存");
  });
}

for (const [name, find] of [
  ["儲存", async (page) => { page.click("save"); await settle(); }],
  ["a background call", (page) => assert.rejects(page.api("/auth/me"))],
]) {
  test(`the API Key of the Probe tab goes away when ${name} finds the end and the page stays`, async () => {
    const { state, server } = classServer();
    const page = await openPage(server);
    edit(page);
    assert.equal(page.probeKeys().length, 3);
    state.signedIn = false;
    await find(page);
    assert.deepEqual(page.seen.replaced, []);
    assert.deepEqual(page.probeKeys(), []);
  });
}

for (const [name, answer, reason] of [
  ["the end of the sign-in", (state) => { state.signedIn = false; }, /登入已經過期/],
  ["another account", (state) => { state.userId = 8; }, /另一個帳號/],
]) {
  test(`a save that fails for ${name} does not take away the question, and says the reason after it`, async () => {
    const { state, server } = classServer();
    const page = await openPage(server);
    edit(page);
    answer(state);
    page.click("save");
    page.click("cancel");
    await settle();
    assert.match(page.message(), /要放棄修改嗎/);
    page.escape();
    await settle();
    assert.match(page.message(), reason);
    page.escape();
    assert.equal(page.message(), "", "one time");
    assert.equal(page.status(), "尚未儲存");
  });
}

test("a save that fails says nothing more when the teacher gives up the edits", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  state.signedIn = false;
  page.click("save");
  page.click("cancel");
  await settle();
  page.click("discard");
  await settle();
  page.escape();
  assert.equal(page.seen.left, 1);
  assert.equal(page.message(), "");
});

test("a message that waits behind the question goes away when the teacher signs in again", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  page.click("cancel");
  state.signedIn = false;
  await assert.rejects(page.api("/auth/me"));
  state.signedIn = true;
  await page.api("/auth/me");
  page.escape();
  assert.equal(page.message(), "");
  state.signedIn = false;
  await assert.rejects(page.api("/auth/me"));
  assert.match(page.message(), /登入已經過期/, "the next end has its own message");
});

test("the page asks the server again before it says that the sign-in ended", async () => {
  const { state, server } = classServer();
  const page = await openPage(server);
  edit(page);
  page.click("cancel");
  state.signedIn = false;
  await assert.rejects(page.api("/auth/me"));
  // The teacher signs in in another tab, and no call of this page ran since then.
  state.signedIn = true;
  page.escape();
  await settle();
  assert.equal(page.message(), "");
});

test("the end of the sign-in does not take the place of the reason of a refused save", async () => {
  const { state, server } = classServer();
  const page = await openPage((url, method) => (method === "PATCH" ? { status: 400, body: { detail: "不能這樣存" } } : server(url, method)));
  edit(page);
  page.click("save");
  page.click("cancel");
  await settle();
  state.signedIn = false;
  await assert.rejects(page.api("/auth/me"));
  page.escape();
  assert.match(page.message(), /不能這樣存/);
  page.escape();
  await settle();
  assert.match(page.message(), /登入已經過期/);
});

test("a new sign-in does not take away the reason of a refused save that waits behind the question", async () => {
  const { server } = classServer();
  const page = await openPage((url, method) => (method === "PATCH" ? { status: 400, body: { detail: "不能這樣存" } } : server(url, method)));
  edit(page);
  page.click("save");
  page.click("cancel");
  await settle();
  await page.api("/auth/me");
  page.escape();
  assert.match(page.message(), /不能這樣存/);
});
