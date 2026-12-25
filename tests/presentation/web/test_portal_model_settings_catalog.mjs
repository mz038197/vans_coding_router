import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const web = "../../../src/presentation/fastapi/web/model_settings/";
const window = {};
const context = vm.createContext({ window });
for (const file of ["catalog.js", "tiers.js", "draft.js", "view.js", "tiers_view.js"]) {
  vm.runInContext(readFileSync(new URL(web + file, import.meta.url), "utf8"), context);
}
const { draft: rules, view } = window.VansModelSettings;
const plain = (value) => JSON.parse(JSON.stringify(value));
const textOf = (html) => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();

const item = (id, features, types = [], name = id.split("@")[1]) => ({ id, provider: id.split("@")[0], name, features, types });
const CATALOG = {
  models: [
    item("openrouter@qwen/coder", ["textShelf"], ["thinking", "tools"], "Qwen Coder"),
    item("openrouter@google/gemini", ["textShelf"], ["vision", "thinking", "tools"], "Gemini"),
    item("anthropic@claude", ["textShelf"], ["vision", "thinking"], "Claude"),
    item("openai@gpt-5", ["textShelf"], [], "GPT-5"),
    item("openai@tts", ["speechShelf"], ["speed"], "TTS"),
    item("openai@tts-2", ["speechShelf"], [], "TTS 2"),
    item("openai@moderation", []),
    item("openai@mystery", null),
    item("ollama_cloud@secret:cloud", null),
  ],
  provider_features: {
    openrouter: ["textShelf", "imageShelf", "speechShelf"],
    openai: ["textShelf", "speechShelf", "liveShelf"],
    anthropic: ["textShelf"],
    ollama_cloud: ["textShelf", "decisionShelf"],
  },
  unread_providers: [],
};

function draftWith(shelves, mode = null) {
  const ids = [...new Set(Object.values(shelves).flat())];
  return rules.fromDocument([{ shelves, models: ids.map((id) => ({ id, name: `名稱 ${id}` })) }], mode);
}
const contextWith = (over) => {
  const { draft = draftWith({}), catalog = CATALOG } = over;
  return { shelf: "textShelf", catalogError: "", openModel: null, problems: rules.problems(draft, catalog), ...over, draft, catalog };
};
const picker = (over = {}) => view.pickerHtml(contextWith(over));
const page = (over = {}) => view.featureHtml(contextWith(over));
const listed = (html) => [...html.matchAll(/data-act="add"[^>]*data-id="([^"]+)"/g)].map((m) => m[1]);
const chips = (html) => [...html.matchAll(/<button[^>]*aria-pressed="(\w+)"[^>]*>([^<]*)</g)].map((m) => m[2]);
const filters = (over) => ({ query: "", provider: "", types: [], ...over });
// The text of the marks of one chosen model.
const marksOf = (html, id) => {
  const row = html.split("<li ").find((part) => part.includes(`data-model="${id}"`));
  return [...row.matchAll(/class="ms-mark[^"]*">([^<]*)</g)].map((m) => m[1]);
};
const dots = (draft, catalog = CATALOG) => [...view.navHtml(contextWith({ draft, catalog })).matchAll(/data-shelf="(\w+)"[^>]*>(.*?)<\/button>/gs)]
  .filter((m) => m[2].includes("ms-dot")).map((m) => m[1]);

test("each feature filters by its own types", () => {
  const all = ["vision", "thinking", "tools", "image_edit", "speed", "instructions", "prompt"];
  const shelves = ["textShelf", "imageShelf", "embeddingsShelf", "speechShelf", "speechTranscriptionShelf", "realtimeTranscriptionShelf", "realtimeShelf", "liveShelf", "decisionShelf", "realtimeTranslationShelf"];
  const catalog = { models: ["a", "b", "c"].map((id) => item(`openai@${id}`, shelves, all)), provider_features: { openai: shelves }, unread_providers: [] };
  const found = Object.fromEntries(shelves.map((shelf) => [shelf, chips(picker({ catalog, shelf }))]).filter(([, names]) => names.length));
  assert.deepEqual(found, {
    textShelf: ["看圖片", "思考", "工具"],
    imageShelf: ["可以改圖"],
    speechShelf: ["可以調速度", "可以指定語氣"],
    speechTranscriptionShelf: ["可以給提示詞"],
  });
});

test("a type that no model of the list has is not there, but one that is on stays", () => {
  const draft = draftWith({ textShelf: ["openrouter@google/gemini", "anthropic@claude"] });
  assert.deepEqual(chips(picker({ draft })).slice(0, 2), ["思考", "工具"]);
  assert.ok(chips(picker({ draft, filters: filters({ types: ["vision"] }) })).includes("看圖片"));
});

test("types, provider and search work together", () => {
  assert.deepEqual(listed(picker({ filters: filters({ types: ["vision"] }) })), ["openrouter@google/gemini", "anthropic@claude"]);
  assert.deepEqual(listed(picker({ filters: filters({ types: ["vision", "tools"] }) })), ["openrouter@google/gemini"]);
  assert.deepEqual(listed(picker({ filters: filters({ provider: "openrouter" }) })), ["openrouter@qwen/coder", "openrouter@google/gemini"]);
  assert.deepEqual(listed(picker({ filters: filters({ provider: "openrouter", types: ["vision"] }) })), ["openrouter@google/gemini"]);
  assert.deepEqual(listed(picker({ filters: filters({ query: "  CODER openrouter " }) })), ["openrouter@qwen/coder"]);
  const none = picker({ filters: filters({ query: "zzz" }) });
  assert.match(textOf(none), /沒有符合的模型/);
  assert.match(none, /type="search"[^>]*value="zzz"/);
});

test("the filters show which one is on, and the search text cannot add HTML", () => {
  const html = picker({ filters: filters({ provider: "anthropic", types: ["thinking"], query: '"><img>' }) });
  const on = [...html.matchAll(/aria-pressed="true"[^>]*>([^<]*)</g)].map((m) => m[1]);
  assert.deepEqual(on, ["思考", "Anthropic"]);
  assert.doesNotMatch(html, /<img/);
});

test("a model in the list shows the types of this feature, and none when its provider gives none", () => {
  const row = (id) => textOf(picker().split("<li ").find((part) => part.includes(`data-id="${id}"`)));
  assert.match(row("anthropic@claude"), /Anthropic · 看圖片、思考/);
  assert.match(`${row("openai@gpt-5")}`, /OpenAI openai@gpt-5 加入/);
});

test("with fewer than three models to choose there is no search and no filter", () => {
  const classified = CATALOG.models.filter((model) => model.features);
  assert.doesNotMatch(picker({ shelf: "speechShelf", catalog: { ...CATALOG, models: classified } }), /type="search"|aria-pressed/);
  const catalog = { ...CATALOG, models: [...classified, item("openrouter@voice", ["speechShelf"])] };
  const html = picker({ shelf: "speechShelf", catalog });
  assert.match(html, /type="search"/);
  assert.deepEqual(chips(html), ["可以調速度", "OpenAI", "OpenRouter"]);
  // The controls do not go away while the teacher adds models.
  assert.match(picker({ shelf: "speechShelf", catalog, draft: draftWith({ speechShelf: ["openai@tts"] }) }), /type="search"/);
});

test("還沒分類的新模型 is closed at the end, for the features that the provider can have", () => {
  const closed = picker();
  assert.match(textOf(closed), /還沒分類的新模型（2）$/);
  assert.match(closed, /data-act="toggle-unclassified"[^>]*aria-expanded="false"/);
  assert.ok(!listed(closed).includes("openai@mystery"));
  const open = picker({ showsUnclassified: true });
  assert.deepEqual(listed(open).slice(-2), ["openai@mystery", "ollama_cloud@secret:cloud"]);
  assert.match(textOf(open), /不一定能用在文字對話/);
  assert.deepEqual(listed(picker({ shelf: "liveShelf", showsUnclassified: true })), ["openai@mystery"]);
  assert.doesNotMatch(picker({ shelf: "imageShelf" }), /還沒分類/);
  // A known kind that no feature uses is in no list.
  assert.ok(!listed(open).includes("openai@moderation"));
});

test("the search and the filters also work on the models that are not classified", () => {
  const found = (over) => listed(picker({ showsUnclassified: true, filters: filters(over) }));
  assert.deepEqual(found({ query: "myst" }), ["openai@mystery"]);
  assert.deepEqual(found({ provider: "ollama_cloud" }), ["ollama_cloud@secret:cloud"]);
  assert.deepEqual(found({ types: ["tools"] }), ["openrouter@qwen/coder", "openrouter@google/gemini"]);
});

test("the models that are not classified count for the search, and a match opens their group", () => {
  const catalog = { ...CATALOG, models: Array.from({ length: 40 }, (_, i) => item(`openai@new-${i}`, null)) };
  const html = picker({ shelf: "liveShelf", catalog });
  assert.match(html, /type="search"/);
  assert.deepEqual(listed(html), []);
  const over = { shelf: "liveShelf", catalog, filters: filters({ query: "new-39" }) };
  assert.deepEqual(listed(picker(over)), ["openai@new-39"]);
  assert.match(picker(over), /data-act="toggle-unclassified"[^>]*aria-expanded="true"/);
  // The teacher can still close the group.
  assert.deepEqual(listed(picker({ ...over, showsUnclassified: false })), []);
  assert.deepEqual(listed(picker({ ...over, filters: filters({ query: "  " }) })), []);
});

test("a chosen model that is not classified has a mark and no dot", () => {
  const draft = rules.addModel(draftWith({}), "liveShelf", CATALOG.models.find((model) => model.id === "openai@mystery"));
  assert.deepEqual(marksOf(page({ draft, shelf: "liveShelf" }), "openai@mystery"), ["還沒分類"]);
  assert.deepEqual(plain(rules.problems(draft, CATALOG)), []);
  assert.deepEqual(dots(draft), []);
});

test("a model that is gone or cannot do the feature has a mark and a dot, and the save is possible", () => {
  const draft = draftWith({ textShelf: ["openai@gpt-5", "openai@old"], speechShelf: ["openai@gpt-5"], decisionShelf: ["openai@moderation"], imageShelf: ["openai@mystery"] });
  assert.deepEqual(marksOf(page({ draft }), "openai@gpt-5"), []);
  assert.deepEqual(marksOf(page({ draft }), "openai@old"), ["廠商清單已經沒有"]);
  assert.deepEqual(marksOf(page({ draft, shelf: "speechShelf" }), "openai@gpt-5"), ["不能做文字轉語音"]);
  assert.deepEqual(marksOf(page({ draft, shelf: "decisionShelf" }), "openai@moderation"), ["不能做決策"]);
  // OpenAI cannot have 生圖 at all, so a model that is not classified cannot do it.
  assert.deepEqual(marksOf(page({ draft, shelf: "imageShelf" }), "openai@mystery"), ["不能做生圖"]);
  assert.deepEqual(dots(draft), ["textShelf", "imageShelf", "speechShelf", "decisionShelf"]);
  const problems = plain(rules.problems(draft, CATALOG));
  assert.deepEqual(problems.find((problem) => problem.shelf === "textShelf"), {
    shelf: "textShelf", tab: "models", text: "名稱 openai@old：廠商清單已經沒有", blocks: false, model: "openai@old",
  });
  assert.ok(problems.every((problem) => problem.blocks === false));
  // The models stay in the document that the save sends.
  assert.deepEqual(plain(rules.toDocument(draft))[0].shelves.textShelf, ["openai@gpt-5", "openai@old"]);
});

test("a screen reader also hears the dot", () => {
  const html = view.navHtml(contextWith({ draft: draftWith({ textShelf: ["openai@old"] }) }));
  assert.match(textOf(html), /^文字對話 有問題 1 /);
});

test("the dot comes from the list of problems, whatever the problem is", () => {
  const html = view.navHtml(contextWith({ problems: [{ shelf: "imageShelf", tab: "models", text: "x", blocks: true }] }));
  assert.equal(html.match(/ms-dot/g).length, 1);
  assert.match(html, /data-shelf="imageShelf"[^>]*>(?:(?!<\/button>).)*ms-dot/s);
});

test("a provider that the router cannot read: its name shows, and its models have no mark", () => {
  const draft = draftWith({ textShelf: ["openai@old", "openai@tts", "openai@mystery", "anthropic@old"] });
  const catalog = { ...CATALOG, unread_providers: ["openai"] };
  const html = page({ draft, catalog });
  for (const id of ["openai@old", "openai@tts", "openai@mystery"]) assert.deepEqual(marksOf(html, id), []);
  assert.deepEqual(marksOf(html, "anthropic@old"), ["廠商清單已經沒有"]);
  assert.match(textOf(html), /現在讀不到 OpenAI 的模型清單/);
  assert.equal(rules.problems(draft, catalog).length, 1);
  assert.doesNotMatch(textOf(page({ draft: draftWith({ textShelf: ["anthropic@claude"] }), catalog })), /讀不到/);
});

test("no mark without a list: the catalog is not here yet, or the router does not use the provider", () => {
  const draft = draftWith({ textShelf: ["openai@old", "other@x"] });
  assert.deepEqual(marksOf(page({ draft, catalog: null }), "openai@old"), []);
  assert.deepEqual(dots(draft, null), []);
  assert.deepEqual(marksOf(page({ draft }), "other@x"), []);
});
