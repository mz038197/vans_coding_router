import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const web = "../../../src/presentation/fastapi/web/model_settings/";
const window = {};
const context = vm.createContext({ window, URLSearchParams });
for (const file of ["catalog.js", "tiers.js", "draft.js", "settings_file.js", "view.js", "tiers_view.js", "page.js"]) {
  vm.runInContext(readFileSync(new URL(web + file, import.meta.url), "utf8"), context);
}
const { draft: rules, tiers, view, tiersView, page, settingsFile } = window.VansModelSettings;
const plain = (value) => JSON.parse(JSON.stringify(value));
const textOf = (html) => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();

/* ---------- The page and the server ---------- */

// tests/presentation/fastapi/test_auto_tier_page_and_server_agree.py gives the same table to the server.
const TABLE = JSON.parse(readFileSync(new URL("model_settings_tier_cases.json", import.meta.url), "utf8"));
const CATALOG = {
  models: [
    ...TABLE.catalog,
    ...["a", "b", "new"].map((id) => ({ id: `openai@${id}`, name: id, features: ["textShelf"] })),
    { id: "openai@i", name: "i", features: ["imageShelf"] },
  ],
  provider_features: { openrouter: ["textShelf", "decisionShelf"], ollama_cloud: ["textShelf", "decisionShelf"], openai: ["textShelf", "imageShelf"] },
  unread_providers: [],
};

for (const { name, choice, document, stored, server, page: expected } of TABLE.cases) {
  test(`the page stops a save only when the server refuses it: ${name}`, () => {
    const draft = rules.fromDocument(document, choice);
    const found = plain(rules.problems(draft, CATALOG, rules.fromDocument(stored ?? null, choice))).filter((problem) => problem.blocks);
    assert.deepEqual(found.map((problem) => problem.text), expected);
    assert.equal(found.length > 0, server !== null);
  });
}

/* ---------- The draft ---------- */

const JEV = "openrouter@typesafe/jev-1.14";
const CLEF = "ollama_cloud@clef:27b-cloud";
const OLD_JUDGE = "openrouter@typesafe/old-judge";
const DEFAULTS = [
  { id: "light", name: "輕量", description: "預設一" },
  { id: "standard", name: "一般", description: "預設二" },
  { id: "hard", name: "困難", description: "預設三" },
];
const TWO = [{ id: "light", name: "輕量", description: "簡單" }, { id: "hard", name: "困難", description: "難" }];
const DOCUMENT = [{
  autoTiers: TWO,
  selectorShelf: [JEV],
  shelves: { textShelf: ["openai@a", "openai@b"], imageShelf: ["openai@i"] },
  models: [{ id: "openai@a", name: "A", autoTier: "light" }, { id: "openai@b", name: "B", autoTier: "hard" }, { id: "openai@i", name: "I" }],
}];
const open = (fields = {}, mode = "automatic") => rules.fromDocument([{ ...plain(DOCUMENT)[0], ...fields }], mode);
const names = (draft) => plain(tiers.tiersOf(draft)).map((tier) => tier.name);
const problems = (draft, { catalog = CATALOG, base = open() } = {}) => plain(rules.problems(draft, catalog, base));
const saved = (draft) => plain(rules.toDocument(draft))[0];

test("a change to 學生自己選 and back keeps all the settings", () => {
  const draft = open();
  const back = rules.setMode(rules.setMode(draft, "picked"), "automatic");
  assert.equal(rules.isChanged(back, draft), false);
  const picked = saved(rules.setMode(draft, "picked"));
  assert.deepEqual(picked.autoTiers, TWO);
  assert.deepEqual(picked.selectorShelf, [JEV]);
  assert.equal(picked.models[0].autoTier, "light");
});

test("add, rename, move and delete a difficulty", () => {
  let draft = tiers.addTier(open());
  assert.deepEqual(names(draft), ["輕量", "困難", "新難度"]);
  const id = tiers.tiersOf(draft)[2].id;
  draft = tiers.updateTier(draft, id, { name: "很難", description: "x" });
  draft = tiers.moveTier(draft, id, -1);
  assert.deepEqual(names(draft), ["輕量", "很難", "困難"]);
  assert.deepEqual(names(tiers.moveTier(draft, "light", -1)), ["輕量", "很難", "困難"]);
  assert.deepEqual(names(tiers.removeTier(draft, id)), ["輕量", "困難"]);
  assert.deepEqual(names(open()), ["輕量", "困難"], "the old draft does not change");
});

test("a difficulty with a model cannot go away, and a new one keeps its models after a new name", () => {
  const draft = open();
  assert.deepEqual(names(tiers.removeTier(draft, "light")), ["輕量", "困難"]);
  const renamed = tiers.updateTier(draft, "light", { name: "入門" });
  assert.deepEqual(plain(tiers.modelsOfTier(renamed, "light")), ["openai@a"]);
  const free = rules.removeModel(draft, "textShelf", "openai@a");
  assert.deepEqual(names(tiers.removeTier(free, "light")), ["困難"]);
});

test("no more than six difficulties, each with its own id and name", () => {
  let draft = open();
  for (let i = 0; i < 8; i += 1) draft = tiers.addTier(draft);
  assert.equal(names(draft).length, 6);
  assert.equal(new Set(names(draft)).size, 6);
  assert.equal(new Set(tiers.tiersOf(draft).map((tier) => tier.id)).size, 6);
});

test("a new difficulty does not take the models of a deleted one", () => {
  let draft = tiers.addTier(open());
  const { id } = tiers.tiersOf(draft)[2];
  draft = rules.removeModel(tiers.setModelTier(draft, "openai@b", id), "textShelf", "openai@b");
  draft = rules.undoRemove(tiers.addTier(tiers.removeTier(draft, id)), "textShelf");
  assert.deepEqual(problems(draft).filter((problem) => problem.blocks).map((problem) => problem.text), [
    "B 的難度已經不存在，要重新選", "「新難度」還沒有說明",
  ]);
});

test("the usual description comes from the same id, or from the same place", () => {
  assert.equal(tiers.defaultDescription(open(), "hard", DEFAULTS), "預設三");
  const draft = tiers.addTier(tiers.updateTier(open(), "hard", {}));
  assert.equal(tiers.defaultDescription(draft, tiers.tiersOf(draft)[2].id, DEFAULTS), "預設三");
  assert.equal(tiers.defaultDescription(open(), "hard", []), "");
});

test("the usual difficulties start only under 自動選, and only when there never was one", () => {
  const start = (value, mode) => names(tiers.withDefaultTiers(open({ autoTiers: value }, mode), DEFAULTS));
  assert.deepEqual(start(undefined, "automatic"), ["輕量", "一般", "困難"]);
  assert.deepEqual(start([], "automatic"), []);
  assert.deepEqual(start(TWO, "automatic"), ["輕量", "困難"]);
  assert.deepEqual(start(undefined, "picked"), []);
  assert.deepEqual(start(undefined, null), []);
});

test("a model gets a difficulty, and can have none again", () => {
  const draft = tiers.setModelTier(open(), "openai@a", "hard");
  assert.equal(saved(draft).models[0].autoTier, "hard");
  assert.equal("autoTier" in saved(tiers.setModelTier(draft, "openai@a", "")).models[0], false);
});

test("誰來判斷 lists the decision models of OpenRouter and Ollama Cloud, and can change the order", () => {
  assert.deepEqual(plain(tiers.judgesToAdd(CATALOG, open(), open())), [CLEF]);
  let draft = tiers.addJudge(open(), CLEF);
  assert.deepEqual(plain(tiers.judgesToAdd(CATALOG, draft, open())), []);
  draft = tiers.moveJudge(draft, 1, 0);
  assert.deepEqual(saved(draft).selectorShelf, [CLEF, JEV]);
  assert.deepEqual(saved(tiers.removeJudge(draft, CLEF)).selectorShelf, [JEV]);
});

test("a stored judge that is not in the catalog stays, and can come back after a removal", () => {
  const base = open({ selectorShelf: [OLD_JUDGE] });
  assert.deepEqual(problems(base, { base }), [{
    shelf: "textShelf", tab: "judge", text: `${OLD_JUDGE}：廠商清單已經沒有`, model: OLD_JUDGE, blocks: false,
  }]);
  assert.ok(tiers.judgesToAdd(CATALOG, tiers.removeJudge(base, OLD_JUDGE), base).includes(OLD_JUDGE));
  assert.deepEqual(problems(base, { base, catalog: { ...CATALOG, unread_providers: ["openrouter"] } }), []);
});

test("the reminders do not stop the save", () => {
  const draft = open({ selectorShelf: [], autoTiers: TWO });
  const one = tiers.setModelTier(draft, "openai@b", "light");
  assert.deepEqual(problems(one).map(({ tab, blocks }) => [tab, blocks]), [["models", false], ["judge", false]]);
  assert.deepEqual(problems(rules.setMode(one, "picked")), []);
  assert.deepEqual(problems(rules.setMode(one, null)), []);
  assert.deepEqual(problems(open()), []);
  assert.deepEqual(problems(rules.fromDocument(null, "automatic")), []);
});

/* ---------- The HTML ---------- */

const contextOf = (draft, over = {}) => ({
  draft, shelf: "textShelf", tab: "models", catalog: CATALOG, catalogError: "", problems: rules.problems(draft, CATALOG, open()),
  openModel: null, tierDefaults: DEFAULTS, base: open(), ...over,
});
const feature = (draft, over) => view.featureHtml(contextOf(draft, over));
const tabs = (html) => [...html.matchAll(/data-act="tab" data-tab="(\w+)"[^>]*>(.*?)<\/button>/gs)].map((m) => [m[1], m[2].includes("ms-dot")]);

test("only 自動選 shows the tabs and the difficulty of each model", () => {
  const html = feature(open());
  assert.deepEqual(tabs(html), [["models", false], ["tiers", false], ["judge", false]]);
  assert.deepEqual([...html.matchAll(/data-tier-of="([^"]+)"/g)].map((m) => m[1]), ["openai@a", "openai@b"]);
  assert.match(html, /<option value="light" selected>輕量/);
  for (const mode of ["picked", null]) {
    for (const tab of ["models", "tiers", "judge"]) {
      const other = feature(open({}, mode), { tab });
      assert.deepEqual(tabs(other), []);
      assert.doesNotMatch(other, /data-tier/);
      assert.match(other, /這堂課用的/);
    }
  }
  assert.deepEqual(tabs(feature(open(), { shelf: "imageShelf", tab: "tiers" })), []);
});

test("without 自動選, data that stops the save can still be repaired", () => {
  const broken = open({ autoTiers: "x" }, "picked");
  assert.deepEqual(tabs(feature(broken)), [["models", false], ["tiers", true]]);
  assert.match(feature(broken, { tab: "tiers" }), /data-act="default-tiers"/);
  assert.match(feature(open({ selectorShelf: "x" }, null), { tab: "judge" }), /data-act="reset-judges"/);
  const draft = tiers.setModelTier(open({}, "picked"), "openai@a", 5);
  assert.match(feature(draft), /data-tier-of="openai@a"[^>]*><option value="" selected disabled>難度不存在/);
  assert.doesNotMatch(feature(draft), /data-tier-of="openai@b"/);
});

test("without 自動選, a new model that cannot judge shows 誰來判斷, and the teacher can remove it", () => {
  for (const mode of ["picked", null]) {
    const base = open({}, mode);
    const draft = open({ selectorShelf: [JEV, "openai@a"] }, mode);
    const over = { base, problems: rules.problems(draft, CATALOG, base) };
    assert.deepEqual(tabs(feature(draft, over)), [["models", false], ["judge", true]]);
    assert.match(feature(draft, { ...over, tab: "judge" }), /data-act="remove" data-id="openai@a"/);
    assert.deepEqual(problems(tiers.removeJudge(draft, "openai@a"), { base }), []);
  }
});

test("the tab 難度: fields, limits, models and buttons", () => {
  const html = feature(tiers.addTier(open()), { tab: "tiers" });
  assert.equal(html.match(/maxlength="20"/g).length, 3);
  assert.equal(html.match(/maxlength="300"/g).length, 3);
  const items = html.split('<li class="ms-tier">').slice(1);
  assert.match(textOf(items[0]), /模型：A/);
  assert.match(items[0], /data-act="remove-tier"[^>]* disabled[^>]*title="還有模型，不能刪除"/);
  assert.doesNotMatch(items[2].match(/<button[^>]*data-act="remove-tier"[^>]*>/)[0], / disabled/);
  assert.match(textOf(items[2]), /「新難度」還沒有說明/);
  assert.match(items[2], /data-act="fill-tier"/);
  assert.deepEqual(tabs(html), [["models", false], ["tiers", true], ["judge", false]]);
  const full = feature([1, 2, 3, 4].reduce(tiers.addTier, open()), { tab: "tiers" });
  assert.match(full, /data-act="add-tier"[^>]* disabled/);
  assert.match(feature(open({ autoTiers: [] }), { tab: "tiers" }), /用預設的難度/);
  assert.match(textOf(html), /修改說明可能影響自動選的結果/);
});

test("the tab 誰來判斷: the time limit, the order and the models to add", () => {
  const html = feature(tiers.addJudge(open(), OLD_JUDGE), { tab: "judge" });
  assert.match(textOf(html), /整個判斷最多等 1.5 秒，等不到就照清單順序用模型/);
  assert.deepEqual([...html.matchAll(/data-model="([^"]+)" data-index="(\d)"/g)].map((m) => [m[1], m[2]]), [[JEV, "0"], [OLD_JUDGE, "1"]]);
  assert.match(textOf(html), /不能判斷難度/);
  assert.deepEqual([...html.matchAll(/data-act="add-judge" data-id="([^"]+)"/g)].map((m) => m[1]), [CLEF]);
  assert.match(textOf(feature(open(), { tab: "judge", catalog: null })), /正在讀取模型清單/);
});

test("誰來判斷 says what the test of a judge showed", () => {
  assert.match(textOf(feature(open(), { tab: "judge" })), /64 題對 63 題/);
});

test("the left side has a dot for a problem of 文字對話", () => {
  const dots = (draft) => (view.navHtml(contextOf(draft)).match(/ms-dot/g) ?? []).length;
  assert.equal(dots(open()), 0);
  assert.equal(dots(tiers.setModelTier(open(), "openai@a", "")), 1);
});

test("the list of reasons has a button for each one, and says which ones stop the save", () => {
  const html = view.dialogHtml({ kind: "blocked", problems: [{ text: "<b>一</b>", blocks: true }, { text: "二", blocks: false }] });
  assert.match(textOf(html), /還不能儲存.*要先處理.*二 提醒/);
  assert.deepEqual([...html.matchAll(/data-act="open-problem" data-index="(\d)"/g)].map((m) => m[1]), ["0", "1"]);
  assert.doesNotMatch(html, /<b>/);
});

test("each reason names an element that is on its page", () => {
  let draft = tiers.addJudge(tiers.updateTier(open(), "hard", { name: "輕量", description: "" }), OLD_JUDGE);
  draft = rules.addModel(draft, "textShelf", { id: "openai@new", name: "New" });
  const found = rules.problems(draft, CATALOG, open());
  const places = found.map((problem) => {
    const html = feature(draft, { shelf: problem.shelf, tab: problem.tab });
    return tiersView.keysOfProblem(problem).find((key) => html.includes(`data-key="${key}"`));
  });
  assert.deepEqual(plain(places).slice(0, 4), ["tier:openai@new", "tier-name:hard", "tier-description:hard", `remove:${OLD_JUDGE}`]);
  assert.equal(plain(tiersView.keysOfProblem({ shelf: "imageShelf", tab: "models" })).at(-1), "feature:imageShelf");
});

test("names and ids of the difficulties cannot add HTML", () => {
  const bad = '"><img src=x>';
  const draft = open({ autoTiers: [{ id: bad, name: bad, description: `</textarea>${bad}` }, TWO[1]], selectorShelf: [`openai@${bad}`] });
  for (const tab of ["models", "tiers", "judge"]) assert.doesNotMatch(feature(draft, { tab }), /<img/);
});

/* ---------- The editor ---------- */

function editorWith({ document, mode, defaults = async () => DEFAULTS }) {
  const read = () => ({ title: "", place: "", draft: rules.fromDocument(document, mode) });
  return page.createEditor({ open: async () => read(), save: async (draft) => ({ draft }), readCatalog: async () => CATALOG, readTierDefaults: defaults });
}

test("a class under 自動選 with no difficulties opens with the usual ones, and has no change yet", async () => {
  const editor = editorWith({ document: [{ models: [{ id: "openai@a" }] }], mode: "automatic" });
  await editor.open();
  assert.deepEqual(names(editor.state.draft), ["輕量", "一般", "困難"]);
  assert.equal(editor.isDirty(), false);
});

test("an empty list of difficulties gets the usual ones at the start, and not after the last deletion", async () => {
  const empty = [{ autoTiers: [], models: [{ id: "openai@a" }] }];
  const usual = ["輕量", "一般", "困難"];
  const editor = editorWith({ document: empty, mode: "automatic" });
  await editor.open();
  assert.deepEqual(names(editor.state.draft), usual);
  assert.equal(editor.isDirty(), false);
  for (const id of ["light", "standard", "hard"]) editor.change((draft) => tiers.removeTier(draft, id));
  assert.deepEqual(names(editor.state.draft), []);
  editor.change((draft) => rules.setMode(rules.setMode(draft, "picked"), "automatic"));
  assert.deepEqual(names(editor.state.draft), []);
  await settingsFile.load(editor, { upload: async () => rules.fromDocument(empty, "automatic") }, { text: async () => "[]" });
  assert.deepEqual(names(editor.state.draft), usual);

  const picked = editorWith({ document: empty, mode: "picked" });
  await picked.open();
  assert.deepEqual(names(picked.state.draft), []);
  assert.equal(picked.isDirty(), false);
  picked.change((draft) => rules.setMode(draft, "automatic"));
  assert.deepEqual(names(picked.state.draft), usual);
});

test("a class gets the usual difficulties when the teacher picks 自動選", async () => {
  const editor = editorWith({ document: [{ models: [{ id: "openai@a" }] }], mode: null });
  await editor.open();
  assert.equal("autoTiers" in saved(editor.state.draft), false);
  editor.change((draft) => rules.setMode(draft, "automatic"));
  assert.deepEqual(names(editor.state.draft), ["輕量", "一般", "困難"]);
  assert.equal(editor.problems().some((problem) => problem.blocks), false);
});

test("the page opens without the usual difficulties too", async () => {
  const editor = editorWith({ document: DOCUMENT, mode: "automatic", defaults: async () => { throw new Error("x"); } });
  await editor.open();
  assert.deepEqual(names(editor.state.draft), ["輕量", "困難"]);
});

test("after an upload, the tabs and the problems are those of the file", async () => {
  const uploaded = [{
    autoTiers: [{ id: "x", name: "檔案的難度", description: "" }, TWO[1]],
    selectorShelf: [CLEF, "openai@a"],
    shelves: { textShelf: ["openai@a", "openai@new"] },
    models: [{ id: "openai@a", name: "A", autoTier: "x" }, { id: "openai@new", name: "New" }],
  }];
  const answers = {
    "/teacher/classes/1/sessions/2": { session_chat_language_models: DOCUMENT, classroom_model_choice: "automatic" },
    "/teacher/session-chat-language-models/upload": uploaded,
    "/teacher/upstream-model-catalog/full": CATALOG,
    "/auth/me": { id: 1 },
    "/teacher/auto-tier-defaults": { items: DEFAULTS },
  };
  const source = page.classSessionSource({ request: async (url) => plain(answers[url]), classId: 1, sessionId: 2 });
  const editor = page.createEditor(source);
  await editor.open();
  await editor.readCatalog();
  assert.deepEqual(plain(editor.problems()), []);

  await settingsFile.load(editor, source, { text: async () => JSON.stringify(uploaded) });

  const { draft, base } = editor.state;
  assert.deepEqual(plain(editor.problems()).filter((problem) => problem.blocks).map((problem) => problem.text), [
    "New 還沒選難度", "「檔案的難度」還沒有說明", "a 不能判斷難度，要移除",
  ]);
  const shown = (tab) => feature(draft, { tab, base, problems: editor.problems() });
  assert.deepEqual(tabs(shown("models")), [["models", true], ["tiers", true], ["judge", true]]);
  assert.match(shown("tiers"), /value="檔案的難度"/);
  assert.deepEqual([...shown("judge").matchAll(/data-model="([^"]+)"/g)].map((m) => m[1]), [CLEF, "openai@a"]);
});
