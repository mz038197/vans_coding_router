// The model settings page for the Router Model Template (VC-583, ADR 0122).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const web = "../../../src/presentation/fastapi/web/";
const read = (path) => readFileSync(new URL(web + path, import.meta.url), "utf8").replaceAll("\r\n", "\n");
const window = {};
const context = vm.createContext({ window, URLSearchParams });
for (const file of ["catalog.js", "tiers.js", "draft.js", "settings_file.js", "view.js", "tiers_view.js", "page.js"]) {
  vm.runInContext(read(`model_settings/${file}`), context);
}
const { draft: rules, page, view, tiersView } = window.VansModelSettings;
const portalHtml = read("portal.html");
const plain = (value) => JSON.parse(JSON.stringify(value));
const textOf = (html) => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();

const TEMPLATE_URL = "/teacher/router-model-template";
const DEFAULTS = [{ id: "light", name: "輕量", description: "簡單" }, { id: "hard", name: "困難", description: "難" }];
// An old template: a flag on the model says its feature.
const FLAGS = {
  imageShelf: "openai@image",
  embeddingsShelf: "openai@embed",
  speechShelf: "openai@tts",
  speechTranscriptionShelf: "openai@stt",
  realtimeTranscriptionShelf: "openai@captions",
  realtimeShelf: "openai@voice",
  liveShelf: "openai@live",
  decisionShelf: "openrouter@judge",
  realtimeTranslationShelf: "openai@translate",
};
const OLD_TEMPLATE = [{
  models: [
    { id: "openai@b", name: "B" },
    ...Object.entries(FLAGS).flatMap(([flag, id]) => [{ id: `${id}-2`, name: "2", [flag]: true }, { id: `${id}-1`, name: "1", [flag]: true }]),
    { id: "openai@a", name: "A" },
  ],
}];

function fakeServer() {
  const calls = [];
  let template = plain(OLD_TEMPLATE);
  async function request(url, options = {}) {
    const body = options.body && JSON.parse(options.body);
    calls.push({ url, method: options.method ?? "GET", body });
    if (url === "/teacher/auto-tier-defaults") return { items: plain(DEFAULTS) };
    if (url === "/teacher/upstream-model-catalog/full") return { models: [], provider_features: {}, unread_providers: [] };
    if (url === "/teacher/session-chat-language-models/upload") return body.uploaded;
    assert.equal(url, TEMPLATE_URL);
    if (options.method === "PUT") template = body.router_model_template;
    return plain(template);
  }
  return { calls, request };
}

async function openEditor(server = fakeServer()) {
  const source = page.templateSource({ request: server.request });
  const editor = page.createEditor(source);
  await editor.open();
  return { editor, source, server };
}

test("the URL parameter names the template and the place that opened it", () => {
  assert.deepEqual(plain(page.targetFromUrl("?model_settings=template/course")), { template: true, tab: "classTab" });
  assert.deepEqual(plain(page.targetFromUrl("?model_settings=template/key")), { template: true, tab: "keyTab" });
  assert.deepEqual(plain(page.targetFromUrl("?model_settings=template")), { template: true, tab: "classTab" });
  for (const search of ["?model_settings=template/", "?model_settings=template/other", "?model_settings=templates"]) {
    assert.equal(page.targetFromUrl(search), null);
  }
});

test("open an old template and save it at once: each feature has the same models and order", async () => {
  const { editor, server } = await openEditor();
  assert.equal(editor.isDirty(), false);
  assert.equal(await editor.save(), true);
  const [{ url, body }] = server.calls.filter((call) => call.method === "PUT");
  assert.equal(url, TEMPLATE_URL);
  assert.deepEqual(Object.keys(body), ["router_model_template"]);
  assert.deepEqual(body.router_model_template[0].shelves, {
    textShelf: ["openai@b", "openai@a"],
    ...Object.fromEntries(Object.entries(FLAGS).map(([flag, id]) => [flag, [`${id}-2`, `${id}-1`]])),
  });
  assert.equal(editor.isDirty(), false);
});

test("the template is always 自動選, also after a save and an upload", async () => {
  const { editor, source } = await openEditor();
  assert.equal(editor.state.draft.mode, "automatic");
  await editor.save();
  assert.equal(editor.state.draft.mode, "automatic");
  const file = { text: async () => JSON.stringify([{ shelves: { textShelf: ["openai@new"] }, models: [{ id: "openai@new", name: "N" }] }]) };
  await window.VansModelSettings.settingsFile.load(editor, source, file);
  assert.deepEqual(plain(rules.modelIds(editor.state.draft, "textShelf")), ["openai@new"]);
  assert.equal(editor.state.draft.mode, "automatic");
  assert.equal(editor.isDirty(), true);
});

test("an upload tells the server that the choice is 自動選", async () => {
  const { editor, source, server } = await openEditor();
  await source.upload(editor.state.draft, []);
  assert.equal(server.calls.at(-1).body.classroom_model_choice, "automatic");
});

test("the choice cannot change, and the page says why", async () => {
  const { editor } = await openEditor();
  const html = view.choiceHtml(editor.state.draft, true);
  assert.doesNotMatch(html, /<input|<button/);
  assert.match(textOf(html), /範本固定.*自動選/);
  assert.match(textOf(html), /個人 API Key 呼叫 vcr-auto/);
  assert.match(textOf(html), /可以在那堂課改成「學生自己選」/);
});

test("難度 and 誰來判斷 show, with the usual difficulties", async () => {
  const { editor } = await openEditor();
  const ctx = { draft: editor.state.draft, shelf: "textShelf", tab: "models", catalog: null, problems: editor.problems(), isTemplate: true };
  assert.match(textOf(tiersView.tabsHtml(ctx)), /模型.*難度.*誰來判斷/);
  assert.deepEqual(plain(editor.state.draft.provider.autoTiers), DEFAULTS);
});

test("the top says what the template is for; the page of a class does not", () => {
  const shown = view.frameHtml({ title: "模型範本", place: "", isTemplate: true });
  assert.match(shown, /role="note"/);
  assert.match(textOf(shown), /新課堂建立時會複製這份設定/);
  assert.match(textOf(shown), /個人 API Key 也用這份設定/);
  assert.match(textOf(shown), /不會影響已經建立的課堂/);
  assert.doesNotMatch(view.frameHtml({ title: "課堂模型設定", place: "" }), /role="note"/);
});

test("no text on the page calls the template a class", async () => {
  const { editor, source } = await openEditor();
  const ctx = { draft: editor.state.draft, tab: "models", catalog: null, problems: [], isTemplate: true };
  const empty = { ...ctx, draft: rules.fromDocument([], "automatic") };
  for (const { shelf } of view.FEATURES) {
    assert.match(textOf(view.featureHtml({ ...ctx, shelf })), /範本用的/);
    assert.doesNotMatch(view.featureHtml({ ...ctx, shelf }), /這堂課/);
    assert.match(textOf(view.featureHtml({ ...empty, shelf })), /加入一個模型，新課堂和你的個人 API Key 就能用/);
  }
  assert.equal(source.title, "模型範本");
  assert.match(view.openingHtml(source, ""), /正在打開模型範本/);
  assert.match(view.openingHtml(source, "壞了"), /打不開模型範本：壞了.*>返回</s);
});

test("the page of the template has its own frame", () => {
  const css = read("model_settings/page.css");
  assert.match(css, /\.model-settings\.is-template\s*\{[^}]*border:[^}]*var\(--brand-yellow\)/);
  assert.match(css, /\.is-template \.ms-top\s*\{[^}]*var\(--brand-yellow\)/);
});

// The functions of the Portal, with only the elements that they use.
function portal(search) {
  const shown = [];
  const mounted = [];
  const focused = [];
  const classes = new Set(["has-model-settings"]);
  const host = { hidden: true };
  const elements = {
    modelSettingsPage: host,
    teacher: { classList: { contains: () => false } },
    courseSelect: { options: [{ value: "12" }], value: "", focus: () => focused.push("courseSelect") },
  };
  const box = vm.createContext({
    window: { VansModelSettings: { page: { ...page, mount: (options) => mounted.push(options) } } },
    location: { search, pathname: "/portal" },
    history: { replaceState: (_state, _title, url) => { box.location.search = url.split("?")[1] ?? ""; } },
    document: {
      getElementById: (id) => elements[id],
      querySelector: (selector) => ({ focus: () => focused.push(selector) }),
      body: { classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name) } },
    },
    api: async () => plain(OLD_TEMPLATE),
    showTab: (id) => shown.push(id),
    downloadTextFile() {},
    portalLeaving: false,
  });
  const functions = ["openModelSettingsFromUrl", "modelSettingsPlace", "leaveModelSettings"].map((name) => {
    const found = portalHtml.match(new RegExp(`    function ${name}\\([\\s\\S]*?\\n    }\\n`));
    assert.ok(found, `missing function ${name}`);
    return found[0];
  });
  vm.runInContext(`let routerModelTemplate = ['old']; ${functions.join("\n")}
    this.open = openModelSettingsFromUrl; this.cached = () => routerModelTemplate;`, box);
  return { box, host, shown, mounted, focused, classes };
}

for (const [place, tab] of [["key", "keyTab"], ["course", "classTab"]]) {
  test(`the template opened from ${tab} goes back there`, async () => {
    const { box, host, shown, mounted, focused, classes } = portal(`?model_settings=template/${place}`);
    box.open();
    assert.equal(host.hidden, false);
    const [{ source, onLeave }] = mounted;
    assert.equal(source.isTemplate, true);
    onLeave();
    assert.deepEqual(shown, [tab]);
    assert.deepEqual(focused, [`#${tab} .open-model-template`]);
    assert.equal(host.hidden, true);
    assert.equal(box.location.search, "");
    assert.equal(classes.size, 0);
    // The usage list reads the model names again, because the template can be new.
    assert.equal(box.cached(), null);
    assert.match(portalHtml.split(`<div id="${tab}"`)[1].split(/<div id="\w+Tab"/)[0], /class="[^"]*open-model-template/);
  });
}

test("the page of a class still goes back to its course", () => {
  const { box, shown, mounted, focused } = portal("?model_settings=12/34");
  box.open();
  assert.ok(!mounted[0].source.isTemplate);
  mounted[0].onLeave();
  assert.deepEqual(shown, ["classTab"]);
  assert.deepEqual(focused, ["courseSelect"]);
});
