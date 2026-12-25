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

const textOf = (html) => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
const model = (id, name) => ({ id, name, thinking: true, maxInputTokens: 1000, maxOutputTokens: 200 });

const LABELS = {
  textShelf: "文字對話",
  imageShelf: "生圖",
  embeddingsShelf: "嵌入",
  speechShelf: "文字轉語音",
  speechTranscriptionShelf: "語音轉文字",
  realtimeTranscriptionShelf: "即時字幕",
  realtimeShelf: "語音對話",
  liveShelf: "即時對話 Live",
  decisionShelf: "決策",
  realtimeTranslationShelf: "即時口譯",
};

function draftWith(shelves, mode = null, extra = {}) {
  const ids = [...new Set(Object.values(shelves).flat())];
  return rules.fromDocument([{ shelves, models: ids.map((id) => model(id, `名稱 ${id}`)), ...extra }], mode);
}

const page = (draft, shelf, ui = {}) => view.featureHtml({ draft, shelf, catalog: null, problems: [], openModel: null, ...ui });

test("the left side has the ten features, each with its number of models or 關", () => {
  const html = view.navHtml({ draft: draftWith({ textShelf: ["openai@a", "openai@b"], liveShelf: ["openai@c"] }), shelf: "liveShelf", problems: [] });
  const items = [...html.matchAll(/<button[^>]*data-shelf="(\w+)"[^>]*>(.*?)<\/button>/gs)];
  assert.deepEqual(items.map((item) => item[1]), Object.keys(LABELS));
  assert.deepEqual(
    items.map((item) => textOf(item[2])),
    Object.values(LABELS).map((label) => `${label} ${label === "文字對話" ? 2 : label === "即時對話 Live" ? 1 : "關"}`),
  );
  assert.match(html, /data-shelf="liveShelf"[^>]*aria-current="page"/);
  assert.equal(html.match(/aria-current/g).length, 1);
});

test("each feature has its own explanation, and says when sound or pictures go to OpenAI", () => {
  const draft = draftWith({});
  const texts = Object.keys(LABELS).map((shelf) => textOf(page(draft, shelf)));
  assert.equal(new Set(texts).size, 10);
  const sends = Object.keys(LABELS).filter((shelf, i) => texts[i].includes("會送到 OpenAI"));
  assert.deepEqual(sends, ["realtimeTranscriptionShelf", "realtimeShelf", "liveShelf", "realtimeTranslationShelf"]);
  assert.match(texts[Object.keys(LABELS).indexOf("liveShelf")], /聲音和影像會送到 OpenAI/);
  // OpenRouter has models for this feature too.
  assert.match(texts[Object.keys(LABELS).indexOf("speechTranscriptionShelf")], /聲音會送到模型的廠商，例如 OpenAI。/);
});

test("the open list to add has its own place for what a screen reader says", () => {
  const drawer = view.frameHtml({ title: "", place: "" }).match(/<dialog[^>]*data-dialog="picker"[^>]*>(.*?)<\/dialog>/s)[1];
  // A new drawing of the list must not replace that place.
  assert.match(drawer, /<div data-slot="picker"><\/div>\s*<p class="ms-hidden" role="status" data-slot="announce-picker"><\/p>/);
});

test("a feature with no model says that it is off", () => {
  assert.match(textOf(page(draftWith({}), "imageShelf")), /生圖現在是關的/);
});

test("the chosen models show in order, with buttons that a keyboard can use", () => {
  const html = page(draftWith({ imageShelf: ["openrouter@a", "openrouter@b", "openrouter@c"] }), "imageShelf");
  assert.deepEqual([...html.matchAll(/data-model="([^"]+)"/g)].map((m) => m[1]), ["openrouter@a", "openrouter@b", "openrouter@c"]);
  const buttons = [...html.matchAll(/<button[^>]*aria-label="([^"]+)"[^>]*>/g)].map((m) => [m[1], / disabled/.test(m[0])]);
  assert.deepEqual(buttons.slice(0, 3), [
    ["名稱 openrouter@a 往上", true],
    ["名稱 openrouter@a 往下", false],
    ["移除 名稱 openrouter@a", false],
  ]);
  assert.deepEqual(buttons.at(-2), ["名稱 openrouter@c 往下", true]);
  assert.match(html, /draggable="true"/);
});

test("a removed model can come back, on the page of its feature", () => {
  const draft = rules.removeModel(draftWith({ imageShelf: ["openrouter@a"] }), "imageShelf", "openrouter@a");
  assert.match(textOf(page(draft, "imageShelf")), /已移除 名稱 openrouter@a 復原/);
  assert.doesNotMatch(page(draft, "speechShelf"), /復原/);
});

test("only 文字對話 has the name, the token limits and 思考", () => {
  const draft = draftWith({ textShelf: ["openai@a"], imageShelf: ["openai@a"] });
  const closed = page(draft, "textShelf");
  assert.match(closed, /aria-expanded="false"[^>]*aria-label="名稱 openai@a 的細部設定"/);
  assert.doesNotMatch(closed, /data-field/);
  const open = page(draft, "textShelf", { openModel: "openai@a" });
  const fields = [...open.matchAll(/data-field="(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(fields, ["name", "maxInputTokens", "maxOutputTokens", "thinking"]);
  assert.match(open, /value="1000"/);
  assert.match(open, /data-field="thinking"[^>]* checked/);
  assert.doesNotMatch(page(draft, "imageShelf", { openModel: "openai@a" }), /data-field|細部設定/);
});

const say = (shelf, count, mode, extra) =>
  view.explanation(draftWith({ [shelf]: ["openai@a", "openai@b"].slice(0, count) }, mode, extra), shelf);

test("自動選: vcr-auto goes from top to bottom, and the page says when it takes the next one", () => {
  for (const shelf of ["textShelf", "imageShelf", "decisionShelf"]) {
    assert.match(say(shelf, 2, "automatic"), /由上往下用。額度用完、太忙，或沒有可用的金鑰時，才換下一個/);
    assert.match(say(shelf, 2, "automatic"), /下架的模型不會自動跳過/);
  }
  for (const shelf of ["speechShelf", "speechTranscriptionShelf"]) {
    assert.match(say(shelf, 2, "automatic"), /模型做不到學生的要求時，才換下一個/);
  }
});

test("自動選: with sound that OpenAI gets directly, a used-up quota ends the call", () => {
  for (const shelf of ["realtimeTranscriptionShelf", "realtimeShelf", "realtimeTranslationShelf"]) {
    assert.match(say(shelf, 2, "automatic"), /太忙，或沒有可用的金鑰時，才換下一個。連上 OpenAI 才發現額度用完時，會直接結束/);
  }
});

test("自動選: 嵌入 and Live use only the first model", () => {
  assert.match(say("embeddingsShelf", 2, "automatic"), /只用第一個模型，不會換下一個/);
  assert.match(say("liveShelf", 2, "automatic"), /用第一個模型。額度用完時，也不會換下一個/);
});

test("自動選 with one model does not speak about a next one", () => {
  assert.equal(say("imageShelf", 1, "automatic"), "vcr-auto 會用這個模型。");
});

test("自動選 by difficulty names the model that judges", () => {
  const document = [{
    autoTiers: [{ id: "l", name: "輕量", description: "x" }, { id: "h", name: "困難", description: "y" }],
    selectorShelf: ["openrouter@typesafe/judge"],
    shelves: { textShelf: ["openai@a", "openai@b"] },
    models: [{ ...model("openai@a", "A"), autoTier: "l" }, { ...model("openai@b", "B"), autoTier: "h" }],
  }];
  const draft = rules.fromDocument(document, "automatic");
  const catalog = { models: [{ id: "openrouter@typesafe/judge", name: "Judge 1" }] };
  assert.match(view.explanation(draft, "textShelf", catalog), /^Judge 1 先看題目多難，再用那個難度的模型。/);
  assert.match(view.explanation(draft, "textShelf", null), /^openrouter@typesafe\/judge 先看/);
});

test("學生自己選 and no choice have their own sentence", () => {
  assert.equal(say("imageShelf", 2, "picked"), "學生會看到這 2 個模型，順序和這裡一樣。");
  assert.match(say("imageShelf", 2, null), /^學生可以指定這裡的模型，也可以用 vcr-auto。vcr-auto 由上往下用。/);
  assert.equal(view.explanation(draftWith({}), "imageShelf"), "");
});

test("the shared choice: an orange frame and a reminder while the teacher did not choose", () => {
  const unset = view.choiceHtml(draftWith({}));
  assert.match(unset, /class="[^"]*is-unset/);
  assert.match(textOf(unset), /還沒選/);
  assert.match(textOf(unset), /不選也可以儲存/);
  assert.doesNotMatch(unset, / checked/);
  const picked = view.choiceHtml(draftWith({}, "picked"));
  assert.doesNotMatch(picked, /is-unset/);
  assert.match(picked, /value="picked"[^>]* checked/);
  assert.match(textOf(picked), /自動選.*學生自己選/);
});

const CATALOG = {
  models: [
    { id: "openai@t", provider: "openai", name: "GPT Transcribe", features: ["speechTranscriptionShelf", "realtimeTranscriptionShelf"] },
    { id: "openai@chat", provider: "openai", name: "Chat", features: ["textShelf"] },
  ],
  provider_features: { openai: ["speechTranscriptionShelf"], openrouter: ["speechTranscriptionShelf"], ollama_cloud: ["textShelf"] },
  unread_providers: [],
};
const picker = (over = {}) => view.pickerHtml({
  draft: draftWith({ realtimeTranscriptionShelf: ["openai@t"] }), shelf: "speechTranscriptionShelf", catalog: CATALOG, catalogError: "", ...over,
});

test("the list to add has only the models of the feature, and says where each one is used", () => {
  const html = picker();
  assert.deepEqual([...html.matchAll(/data-act="add"[^>]*data-id="([^"]+)"/g)].map((m) => m[1]), ["openai@t"]);
  assert.match(textOf(html), /GPT Transcribe.*已經用在即時字幕/);
});

test("the list to add says when it is empty, cannot be read, or misses a provider", () => {
  assert.match(textOf(picker({ shelf: "imageShelf" })), /目前沒有可以加入的模型/);
  assert.match(textOf(picker({ catalog: null })), /讀取模型清單/);
  const failed = picker({ catalog: null, catalogError: "伺服器錯誤" });
  assert.match(textOf(failed), /伺服器錯誤/);
  assert.match(failed, /data-act="reload-catalog"/);
  const missing = picker({ catalog: { ...CATALOG, unread_providers: ["openrouter", "ollama_cloud"] } });
  assert.match(textOf(missing), /現在讀不到 OpenRouter 的模型清單/);
  assert.doesNotMatch(textOf(missing), /Ollama/);
});

test("names and ids from a document cannot add HTML", () => {
  const draft = rules.fromDocument([{ models: [model('openai@"><img src=x>', '<script>"\'')] }], "automatic");
  for (const html of [page(draft, "textShelf", { openModel: 'openai@"><img src=x>' }), view.dialogHtml({ kind: "refused", text: "<b>x</b>" })]) {
    assert.doesNotMatch(html, /<img|<script|<b>/);
  }
});
