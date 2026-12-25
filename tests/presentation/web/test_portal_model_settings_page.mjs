import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const web = "../../../src/presentation/fastapi/web/";
const window = {};
const context = vm.createContext({ window, URLSearchParams });
const FILES = ["catalog.js", "tiers.js", "draft.js", "settings_file.js", "view.js", "tiers_view.js", "page.js"];
for (const file of FILES) {
  vm.runInContext(readFileSync(new URL(`${web}model_settings/${file}`, import.meta.url), "utf8"), context);
}
const { draft: rules, page } = window.VansModelSettings;
const portalHtml = readFileSync(new URL(`${web}portal.html`, import.meta.url), "utf8");
const plain = (value) => JSON.parse(JSON.stringify(value));

const STORED = {
  id: 34,
  name: "第一堂",
  classroom_model_choice: null,
  session_chat_language_models: [{
    models: [{ id: "openai@tts", name: "TTS", speechShelf: true }, { id: "openai@b", name: "B" }, { id: "openai@a", name: "A" }],
  }],
};
const DEFAULTS = [{ id: "light", name: "輕量", description: "簡單" }, { id: "hard", name: "困難", description: "難" }];
const SESSION_URL = "/teacher/classes/12/sessions/34";

// A server with one Class Session. `onPatch` can refuse or wait.
function fakeServer({ onPatch } = {}) {
  const calls = [];
  let session = plain(STORED);
  async function request(url, options = {}) {
    calls.push({ url, method: options.method ?? "GET", body: options.body && JSON.parse(options.body) });
    if (url === "/teacher/upstream-model-catalog/full") return { models: [], provider_features: {}, unread_providers: [] };
    if (url === "/auth/me") return { id: 1 };
    if (url === "/teacher/auto-tier-defaults") return { items: plain(DEFAULTS) };
    assert.equal(url, SESSION_URL);
    if (options.method === "PATCH") {
      if (onPatch) await onPatch();
      session = { ...session, ...JSON.parse(options.body) };
    }
    return plain(session);
  }
  return { calls, request, patches: () => calls.filter((call) => call.method === "PATCH") };
}

async function openEditor(server) {
  const editor = page.createEditor(page.classSessionSource({ request: server.request, classId: 12, sessionId: 34 }));
  await editor.open();
  return editor;
}

test("the URL parameter names the Class Session", () => {
  assert.deepEqual(plain(page.targetFromUrl("?model_settings=12/34")), { classId: 12, sessionId: 34 });
  for (const search of ["", "?model_settings=", "?model_settings=12", "?model_settings=a/b", "?model_settings=1/2/3", "?other=12/34"]) {
    assert.equal(page.targetFromUrl(search), null);
  }
});

test("open an old class and save it at once: each feature has the same models and order", async () => {
  const server = fakeServer();
  const editor = await openEditor(server);
  assert.equal(editor.isDirty(), false);
  assert.equal(await editor.save(), true);
  const [{ body }] = server.patches();
  assert.deepEqual(body.session_chat_language_models[0].shelves, { textShelf: ["openai@b", "openai@a"], speechShelf: ["openai@tts"] });
  assert.equal("classroom_model_choice" in body, false);
  assert.equal(editor.isDirty(), false);
});

test("a save sends the draft and then has no change left", async () => {
  const server = fakeServer();
  const editor = await openEditor(server);
  editor.change((draft) => rules.setMode(rules.moveModel(draft, "textShelf", 0, 1), "automatic"));
  assert.equal(editor.isDirty(), true);
  await editor.save();
  const [{ body }] = server.patches();
  assert.deepEqual(body.session_chat_language_models[0].shelves.textShelf, ["openai@a", "openai@b"]);
  assert.equal(body.classroom_model_choice, "automatic");
  assert.equal(editor.isDirty(), false);
  assert.equal(editor.state.draft.mode, "automatic");
});

test("a refused save gives the reason and keeps the changes", async () => {
  const server = fakeServer({ onPatch: () => { throw new Error("每個對話模型都要有難度"); } });
  const editor = await openEditor(server);
  editor.change((draft) => rules.removeModel(draft, "textShelf", "openai@b"));
  assert.equal(await editor.save(), false);
  assert.deepEqual(plain(editor.state.refusal), { kind: "refused", text: "每個對話模型都要有難度" });
  assert.equal(editor.isDirty(), true);
  assert.deepEqual(plain(rules.modelIds(editor.state.draft, "textShelf")), ["openai@a"]);
  assert.equal(editor.state.saving, false);
});

test("with no connection, the reason is in plain Chinese", async () => {
  const server = fakeServer({ onPatch: () => { throw new TypeError("Failed to fetch"); } });
  const editor = await openEditor(server);
  await editor.save();
  assert.equal(editor.state.refusal.text, "連不到伺服器，請再試一次。");
});

test("a change during a save stays, and is not saved yet", async () => {
  let finish;
  const waiting = new Promise((resolve) => { finish = resolve; });
  const server = fakeServer({ onPatch: () => waiting });
  const editor = await openEditor(server);
  editor.change((draft) => rules.setMode(draft, "picked"));
  const saving = editor.save();
  assert.equal(await editor.save(), false, "one save at a time");
  editor.change((draft) => rules.moveModel(draft, "textShelf", 0, 1));
  finish();
  assert.equal(await saving, true);
  assert.equal(server.patches().length, 1);
  assert.equal(editor.isDirty(), true);
  assert.deepEqual(plain(rules.modelIds(editor.state.draft, "textShelf")), ["openai@a", "openai@b"]);
});

test("a page that cannot be read says why", async () => {
  const editor = page.createEditor(page.classSessionSource({
    request: async () => { throw new Error("找不到課堂"); }, classId: 1, sessionId: 2,
  }));
  await editor.open();
  assert.equal(editor.state.draft, null);
  assert.equal(editor.state.openError, "找不到課堂");
  assert.equal(editor.isDirty(), false);
});

test("a catalog that cannot be read can be read again", async () => {
  const server = fakeServer();
  let broken = true;
  const editor = page.createEditor(page.classSessionSource({
    classId: 12,
    sessionId: 34,
    request: (url, options) => {
      if (broken && url.includes("catalog")) throw new Error("壞了");
      return server.request(url, options);
    },
  }));
  await editor.open();
  await editor.readCatalog();
  assert.equal(editor.state.catalogError, "壞了");
  broken = false;
  await editor.readCatalog();
  assert.equal(editor.state.catalogError, "");
  assert.deepEqual(plain(editor.state.catalog.models), []);
});

test("only a good value of a model setting goes in the draft", () => {
  const field = (name, value) => plain({ value: page.fieldValue({ field: name, value, checked: value }) ?? null }).value;
  assert.equal(field("name", "  我的模型 "), "我的模型");
  assert.equal(field("name", "  "), null);
  assert.equal(field("maxInputTokens", "2048"), 2048);
  for (const bad of ["", "0", "-1", "1.5", "abc"]) assert.equal(field("maxOutputTokens", bad), null);
  assert.equal(field("thinking", false), false);
});

test("the Portal loads the page files, in the order that they need", () => {
  const at = FILES.map((name) => portalHtml.indexOf(`<script src="/portal/static/model_settings/${name}"></script>`));
  assert.ok(at[0] > 0);
  assert.deepEqual(at, [...at].sort((a, b) => a - b));
  assert.match(portalHtml, /href="\/portal\/static\/model_settings\/page\.css"/);
});
