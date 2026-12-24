// Steps 4 and 5 of the class model settings wizard (#74, #79): who judges difficulty
// (the vcr-auto Selector shelf and the separate decision shelf) and the other-feature
// shelves (image, embeddings, speech, speech transcription).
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
  const brace = source.indexOf("{", at);
  let depth = 0;
  for (let i = brace; i < source.length; i += 1) {
    if (source[i] === "{") depth += 1;
    else if (source[i] === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(at, i + 1);
    }
  }
  throw new Error(`unclosed function ${name}`);
}

function extractConst(source, name) {
  const match = source.match(new RegExp(`const ${name} = [\\[{][\\s\\S]*?\\n {4}[\\]}];`));
  if (!match) throw new Error(`missing const ${name}`);
  return match[0];
}

const NAMES = [
  "escapeHtml",
  "modelShelf",
  "modelIdPrefix",
  "clearShelfFlags",
  "applyShelf",
  "defaultVcrouterModel",
  "toggleDraftSelector",
  "moveDraftSelectorEarlier",
  "selectorNote",
  "modelWizardSelectorView",
  "checkDraftShelfModel",
  "moveDraftShelfModelEarlier",
  "modelWizardExtrasView",
  "modelWizardExtraCatalog",
  "modelWizardExtraPickerView",
  "draftAutoSnapshot",
  "modelWizardSelectorHtml",
  "modelWizardExtrasHtml",
  "modelWizardExtraPickerListHtml",
];

const CONSTS = ["VCROUTER_STENCIL", "SESSION_CHAT_MODEL_SHELVES", "SELECTOR_NOTES", "MODEL_WIZARD_EXTRA_KINDS"];

function sandbox() {
  const code = [
    ...CONSTS.map((name) => extractConst(portalHtml, name)),
    ...NAMES.map((name) => extractNamedFunction(portalHtml, name)),
  ].join("\n");
  const box = {};
  vm.runInNewContext(`${code}\n${NAMES.map((n) => `this.${n} = ${n};`).join("\n")}`, box);
  return box;
}

const plain = (value) => JSON.parse(JSON.stringify(value));

const JEV = "openrouter@typesafe/jev-1.14";
const MSD = "openrouter@microsoft/microsoft-decision-1";
const LUNA = "openrouter@openai/gpt-6-luna-decisions";
const PPLX = "openrouter@~perplexity/pplx-decider-latest";
const DECISIONS = [
  { id: JEV, name: "TypeSafe Jev 1.14", provider: "openrouter" },
  { id: MSD, name: "Microsoft Decision 1", provider: "openrouter" },
  { id: LUNA, name: "GPT-6 Luna Decisions", provider: "openrouter" },
  { id: PPLX, name: "Perplexity Decider", provider: "openrouter" },
  { id: "acme@decider", name: "Acme Decider", provider: "acme" },
];

function selector(box, draft) {
  return plain(box.modelWizardSelectorView({ catalog: DECISIONS, draft }));
}

test("step 4 lists only OpenRouter decision models, checked selectors first in shelf order", () => {
  const box = sandbox();
  const state = selector(box, { models: [], selectorShelf: [LUNA, JEV] });
  assert.deepEqual(
    state.selector.map((row) => [row.id, row.checked, row.badge, row.canMoveEarlier]),
    [
      [LUNA, true, "優先", false],
      [JEV, true, "備用 1", true],
      [MSD, false, "", false],
      [PPLX, false, "", false],
    ],
  );
});

test("checking a selector adds it last as the next 備用; 往前 swaps it with the one before", () => {
  const box = sandbox();
  const draft = { models: [], selectorShelf: [] };
  box.toggleDraftSelector(draft, JEV, true);
  box.toggleDraftSelector(draft, MSD, true);
  box.toggleDraftSelector(draft, LUNA, true);
  assert.deepEqual(plain(draft.selectorShelf), [JEV, MSD, LUNA]);
  box.moveDraftSelectorEarlier(draft, LUNA);
  assert.deepEqual(plain(draft.selectorShelf), [JEV, LUNA, MSD]);
  box.moveDraftSelectorEarlier(draft, LUNA);
  box.moveDraftSelectorEarlier(draft, LUNA);
  assert.deepEqual(plain(draft.selectorShelf), [LUNA, JEV, MSD]);
  assert.deepEqual(
    selector(box, draft).selector.slice(0, 3).map((row) => [row.id, row.badge]),
    [[LUNA, "優先"], [JEV, "備用 1"], [MSD, "備用 2"]],
  );
  box.toggleDraftSelector(draft, LUNA, false);
  assert.deepEqual(plain(draft.selectorShelf), [JEV, MSD]);
});

test("each selector row carries a short note; an unmeasured model says so", () => {
  const box = sandbox();
  const notes = Object.fromEntries(selector(box, { models: [] }).selector.map((row) => [row.id, row.note]));
  // docs/research/tier-descriptions-bench.md, final (v2) run.
  assert.match(notes[JEV], /0\.45 秒/);
  assert.match(notes[JEV], /63 題/);
  assert.doesNotMatch(notes[JEV], /成本最低/);
  assert.match(notes[MSD], /成本最低/);
  assert.match(notes[MSD], /62 題/);
  assert.match(notes[LUNA], /64 題全部分對/);
  assert.doesNotMatch(notes[LUNA], /準確率最高/);
  assert.equal(notes[PPLX], "未經過難度實測");
  // The numbers belong to the measured version only.
  assert.equal(box.selectorNote("openrouter@typesafe/jev-1.13"), "未經過難度實測");
});

function panel(n) {
  return portalHtml.split(`data-wizard-panel="${n}"`)[1].split(`data-wizard-panel="${n + 1}"`)[0];
}

test("step 4 is titled 自動選模 and states the 1.5 秒 limit for the whole judging walk", () => {
  const four = panel(4);
  assert.match(four, /自動選模：誰來判斷難度/);
  assert.match(four, /1\.5 秒/);
  assert.doesNotMatch(four, /大約 0\.5 秒/);
  assert.match(four, /id="modelWizardSelector"/);
});

test("the decision shelf sits in step 5, beside the other features, not in step 4", () => {
  assert.doesNotMatch(panel(4), /modelWizardDecisionShelf/);
  assert.match(panel(5), /id="modelWizardDecisionShelf"/);
});

test("step 5 loads the decisions list for the decision shelf; step 4 loads it for the selector", async () => {
  for (const step of [4, 5]) {
    const fetched = [];
    const box = {
      sessionChatModelsContext: { classId: 1 },
      modelWizardDecisionCatalog: null,
      modelWizardExtraCatalogs: null,
      fetchModelWizardCatalog: async (shelf) => { fetched.push(shelf); return { models: [{ id: `${shelf}-m` }], failed: false }; },
      setModelWizardCatalogMsg: () => {},
    };
    const code = [extractConst(portalHtml, "MODEL_WIZARD_EXTRA_KINDS"), `async ${extractNamedFunction(portalHtml, "loadModelWizardStepCatalog")}`];
    vm.runInNewContext(`${code.join("\n")}\nthis.load = loadModelWizardStepCatalog;`, box);
    await box.load(step);
    assert.ok(fetched.includes("decisions"), `step ${step} fetched ${fetched}`);
    assert.ok(!fetched.includes("live"), "no provider splits out a Live list");
    assert.ok(!fetched.includes("realtime"), "no provider splits out a Realtime list");
    assert.ok(!fetched.includes("realtime_translation"), "no provider splits out a Realtime Translation list");
    assert.deepEqual(plain(box.modelWizardDecisionCatalog), [{ id: "decisions-m" }]);
  }
});

test("a stored selector the decisions list no longer shows stays listed and removable", () => {
  const box = sandbox();
  const gone = "openrouter@typesafe/jev-1.13";
  const state = selector(box, { models: [], selectorShelf: [gone, JEV] });
  assert.deepEqual(
    state.selector.slice(0, 2).map((row) => [row.id, row.checked, row.badge, row.listed]),
    [[gone, true, "優先", false], [JEV, true, "備用 1", true]],
  );
});

test("the decision shelf is checked on its own; one Model ID can sit on both shelves", () => {
  const box = sandbox();
  const draft = { models: [], removed: {}, selectorShelf: [JEV] };
  box.checkDraftShelfModel(draft, JEV, true, "TypeSafe Jev 1.14", "decisions");
  let state = selector(box, draft);
  assert.equal(state.selector.find((row) => row.id === JEV).checked, true);
  assert.deepEqual(state.decision.filter((row) => row.checked).map((row) => row.id), [JEV]);
  assert.equal(plain(draft.models).find((m) => m.id === JEV).decisionShelf, true);
  assert.equal(draft.models[0].name, "TypeSafe Jev 1.14");

  // Turning the selector off leaves the decision shelf alone, and the reverse.
  box.toggleDraftSelector(draft, JEV, false);
  state = selector(box, draft);
  assert.equal(state.selector.find((row) => row.id === JEV).checked, false);
  assert.equal(state.decision.find((row) => row.id === JEV).checked, true);
  box.toggleDraftSelector(draft, JEV, true);
  box.checkDraftShelfModel(draft, JEV, false, "", "decisions");
  state = selector(box, draft);
  assert.equal(state.selector.find((row) => row.id === JEV).checked, true);
  assert.equal(state.decision.find((row) => row.id === JEV).checked, false);
  assert.deepEqual(plain(draft.models), []);
  assert.deepEqual(plain(draft.selectorShelf), [JEV]);
});

const EXTRA_CATALOGS = {
  image: [
    { id: "openai@gpt-image-2", name: "GPT Image 2", provider: "openai" },
    { id: "openrouter@black-forest-labs/flux-3-pro", name: "FLUX 3 Pro", provider: "openrouter" },
    { id: "openrouter@google/imagen-5", name: "Imagen 5", provider: "openrouter" },
  ],
  embeddings: [{ id: "openai@text-embedding-4-small", name: "Text Embedding 4 Small", provider: "openai" }],
  speech: [{ id: "openai@gpt-6-tts", name: "GPT-6 TTS", provider: "openai" }],
  speech_transcription: [{ id: "openai@gpt-6-transcribe", name: "GPT-6 Transcribe", provider: "openai" }],
  all: [
    { id: "ollama_cloud@kokoro:cloud", name: "Kokoro", provider: "ollama_cloud" },
    { id: "ollama_cloud@minimax-m3:cloud", name: "MiniMax M3", provider: "ollama_cloud" },
  ],
};

test("step 5 shows one card per kind with its models, or 未開啟 when it has none", () => {
  const box = sandbox();
  const draft = {
    models: [
      { id: "openrouter@google/imagen-5", name: "Imagen 5 顯示名", imageShelf: true },
      { id: "ollama_cloud@kokoro:cloud", name: "Kokoro", speechShelf: true },
      { id: "ollama_cloud@minimax-m3:cloud", name: "MiniMax M3" },
    ],
  };
  const cards = plain(box.modelWizardExtrasView(draft));
  assert.deepEqual(cards.map((card) => [card.shelf, card.label]), [
    ["image", "生圖"], ["embeddings", "嵌入"], ["speech", "文字轉語音（TTS）"], ["speech_transcription", "語音轉文字（STT）"],
    ["realtime_transcription", "即時字幕"], ["realtime_translation", "即時口譯"], ["live", "即時對話（Live）"], ["realtime", "語音對話（Realtime）"],
  ]);
  assert.deepEqual(cards.map((card) => card.models.map((m) => [m.id, m.name, m.provider])), [
    [["openrouter@google/imagen-5", "Imagen 5 顯示名", "openrouter"]],
    [],
    [["ollama_cloud@kokoro:cloud", "Kokoro", "ollama_cloud"]],
    [],
    [],
    [],
    [],
    [],
  ]);
  assert.deepEqual(cards.map((card) => card.status), ["已開啟 1 個", "未開啟", "已開啟 1 個", "未開啟", "未開啟", "未開啟", "未開啟", "未開啟"]);
});

test("removing an extra-feature model takes it off only that shelf", () => {
  const box = sandbox();
  const draft = {
    models: [
      { id: "openai@gpt-image-2", name: "GPT Image 2", imageShelf: true },
      { id: "ollama_cloud@minimax-m3:cloud", name: "MiniMax M3" },
    ],
    removed: {},
  };
  box.checkDraftShelfModel(draft, "openai@gpt-image-2", false, "", "image");
  box.checkDraftShelfModel(draft, "ollama_cloud@minimax-m3:cloud", false, "", "speech");
  assert.deepEqual(plain(draft.models).map((m) => m.id), ["ollama_cloud@minimax-m3:cloud"]);
  assert.deepEqual(plain(box.modelWizardExtrasView(draft))[0].models, []);
  // Adding it back restores what it had.
  box.checkDraftShelfModel(draft, "openai@gpt-image-2", true, "GPT Image 2", "image");
  assert.equal(plain(draft.models).find((m) => m.id === "openai@gpt-image-2").imageShelf, true);
});

function picker(box, ui, draft = { models: [] }) {
  return plain(box.modelWizardExtraPickerView({ catalogs: EXTRA_CATALOGS, draft, ...ui }));
}

test("the add list switches kinds, and each kind lists its own catalog", () => {
  const box = sandbox();
  const image = picker(box, { shelf: "image" });
  assert.equal(image.title, "加入生圖模型");
  assert.deepEqual(image.kinds.map((k) => [k.shelf, k.label, k.active]), [
    ["image", "生圖", true], ["embeddings", "嵌入", false], ["speech", "文字轉語音（TTS）", false], ["speech_transcription", "語音轉文字（STT）", false],
    ["realtime_transcription", "即時字幕", false], ["realtime_translation", "即時口譯", false], ["live", "即時對話（Live）", false], ["realtime", "語音對話（Realtime）", false],
  ]);
  assert.deepEqual(image.rows.map((r) => r.id), EXTRA_CATALOGS.image.map((m) => m.id));
  const embeddings = picker(box, { shelf: "embeddings" });
  assert.deepEqual(embeddings.rows.map((r) => r.id), ["openai@text-embedding-4-small"]);
});

test("speech and speech transcription also list the All Models providers' whole lists", () => {
  const box = sandbox();
  assert.deepEqual(picker(box, { shelf: "speech" }).rows.map((r) => r.id), [
    "openai@gpt-6-tts", "ollama_cloud@kokoro:cloud", "ollama_cloud@minimax-m3:cloud",
  ]);
  assert.deepEqual(picker(box, { shelf: "speech_transcription" }).rows.map((r) => r.id), [
    "openai@gpt-6-transcribe", "ollama_cloud@kokoro:cloud", "ollama_cloud@minimax-m3:cloud",
  ]);
  assert.equal(picker(box, { shelf: "image" }).rows.some((r) => r.provider === "ollama_cloud"), false);
});

test("the add list filters by vendor with counts and searches name or vendor", () => {
  const box = sandbox();
  const all = picker(box, { shelf: "image" });
  assert.deepEqual(all.vendors.map((v) => [v.provider, v.label, v.count, v.active]), [
    ["", "全部廠商", 3, true], ["openai", "openai", 1, false], ["openrouter", "openrouter", 2, false],
  ]);
  const openrouter = picker(box, { shelf: "image", vendor: "openrouter" });
  assert.deepEqual(openrouter.rows.map((r) => r.id), [
    "openrouter@black-forest-labs/flux-3-pro", "openrouter@google/imagen-5",
  ]);
  assert.equal(openrouter.vendors.find((v) => v.provider === "openrouter").active, true);
  assert.deepEqual(picker(box, { shelf: "image", query: " IMAGEN " }).rows.map((r) => r.id), ["openrouter@google/imagen-5"]);
  assert.deepEqual(picker(box, { shelf: "image", query: "openai" }).rows.map((r) => r.id), ["openai@gpt-image-2"]);
  const none = picker(box, { shelf: "image", vendor: "openai", query: "flux" });
  assert.deepEqual(none.rows, []);
  assert.equal(none.empty, "找不到符合的模型");
  // A vendor the new kind does not have falls back to 全部廠商.
  assert.equal(picker(box, { shelf: "embeddings", vendor: "openrouter" }).rows.length, 1);
});

test("adding from the list puts the model on that kind's card; a model on another shelf is not offered twice", () => {
  const box = sandbox();
  const draft = { models: [{ id: "ollama_cloud@minimax-m3:cloud", name: "MiniMax M3" }], removed: {} };
  box.checkDraftShelfModel(draft, "openrouter@google/imagen-5", true, "Imagen 5", "image");
  box.checkDraftShelfModel(draft, "ollama_cloud@kokoro:cloud", true, "Kokoro", "speech");
  const cards = plain(box.modelWizardExtrasView(draft));
  assert.deepEqual(cards[0].models.map((m) => m.id), ["openrouter@google/imagen-5"]);
  assert.deepEqual(cards[2].models.map((m) => m.id), ["ollama_cloud@kokoro:cloud"]);
  const image = picker(box, { shelf: "image" }, draft);
  assert.equal(image.rows.find((r) => r.id === "openrouter@google/imagen-5").checked, true);
  assert.equal(image.rows.find((r) => r.id === "openai@gpt-image-2").checked, false);
  const transcription = picker(box, { shelf: "speech_transcription" }, draft);
  const kokoro = transcription.rows.find((r) => r.id === "ollama_cloud@kokoro:cloud");
  assert.deepEqual([kokoro.checked, kokoro.takenBy], [false, "文字轉語音（TTS）"]);
  const minimax = transcription.rows.find((r) => r.id === "ollama_cloud@minimax-m3:cloud");
  assert.deepEqual([minimax.checked, minimax.takenBy], [false, "文字"]);
});

test("Live takes its models from the All Models providers and says what video means", () => {
  const box = sandbox();
  const live = "openai@gpt-live-1.2";
  const catalogs = { ...EXTRA_CATALOGS, all: [{ id: live, name: "GPT-Live 1.2", provider: "openai" }] };
  const draft = { models: [], removed: {} };
  assert.deepEqual(picker(box, { shelf: "live", catalogs }, draft).rows.map((r) => r.id), [live]);

  box.checkDraftShelfModel(draft, live, true, "GPT-Live 1.2", "speech");
  box.checkDraftShelfModel(draft, live, true, "GPT-Live 1.2", "live");
  assert.equal(draft.models.length, 1);
  assert.equal(draft.models[0].liveShelf, true);
  assert.equal(draft.models[0].speechShelf, undefined);

  const card = plain(box.modelWizardExtrasView(draft)).find((item) => item.shelf === "live");
  assert.deepEqual(card.models.map((m) => m.id), [live]);
  assert.equal(card.hint, "語音和視訊即時對話。學生也能開視訊，聲音和影像會送到 OpenAI。");
  box.applyShelf(draft.models[0], "text");
  assert.equal(draft.models[0].liveShelf, undefined);
});

const REALTIME = "openai@gpt-realtime-2.1";
const REALTIME_MINI = "openai@gpt-realtime-2.1-mini";

test("語音對話（Realtime） takes its models from the All Models providers, without Anthropic", () => {
  const box = sandbox();
  const catalogs = {
    ...EXTRA_CATALOGS,
    all: [
      { id: REALTIME, name: "GPT Realtime 2.1", provider: "openai" },
      { id: "anthropic@claude-opus-5-5", name: "Claude Opus 5.5", provider: "anthropic" },
    ],
  };
  const draft = { models: [], removed: {} };
  assert.deepEqual(picker(box, { shelf: "realtime", catalogs }, draft).rows.map((r) => r.id), [REALTIME]);

  box.checkDraftShelfModel(draft, REALTIME, true, "GPT Realtime 2.1", "live");
  box.checkDraftShelfModel(draft, REALTIME, true, "GPT Realtime 2.1", "realtime");
  assert.equal(draft.models.length, 1);
  assert.equal(draft.models[0].realtimeShelf, true);
  assert.equal(draft.models[0].liveShelf, undefined);
  const live = picker(box, { shelf: "live", catalogs }, draft).rows[0];
  assert.deepEqual([live.checked, live.takenBy], [false, "語音對話（Realtime）"]);

  box.checkDraftShelfModel(draft, REALTIME, false, "", "realtime");
  assert.deepEqual(plain(draft.models), []);
});

function realtimeDraft() {
  return {
    models: [
      { id: REALTIME, name: "Realtime", realtimeShelf: true },
      { id: "ollama_cloud@minimax-m3:cloud", name: "MiniMax M3" },
      { id: REALTIME_MINI, name: "Mini", realtimeShelf: true },
    ],
    removed: {},
  };
}

test("往前 puts a realtime model before the one ahead of it and moves no other shelf", () => {
  const box = sandbox();
  const draft = realtimeDraft();
  box.moveDraftShelfModelEarlier(draft, REALTIME_MINI);
  assert.deepEqual(plain(draft.models).map((m) => m.id), [REALTIME_MINI, "ollama_cloud@minimax-m3:cloud", REALTIME]);
  const card = plain(box.modelWizardExtrasView(draft)).find((item) => item.shelf === "realtime");
  assert.deepEqual(card.models.map((m) => m.id), [REALTIME_MINI, REALTIME]);
  box.moveDraftShelfModelEarlier(draft, REALTIME_MINI);
  assert.deepEqual(plain(draft.models).map((m) => m.id), [REALTIME_MINI, "ollama_cloud@minimax-m3:cloud", REALTIME]);
});

test("the realtime card offers 往前 on every model but the first; the other cards do not", () => {
  const box = sandbox();
  const draft = realtimeDraft();
  draft.models.push(
    { id: "openai@tts-a", name: "A", speechShelf: true },
    { id: "openai@tts-b", name: "B", speechShelf: true },
  );
  const html = box.modelWizardExtrasHtml(box.modelWizardExtrasView(draft));
  assert.deepEqual([...html.matchAll(/data-extra-earlier="([^"]*)"/g)].map((m) => m[1]), [REALTIME_MINI]);
  assert.match(html, /aria-label="把 Mini 往前"/);
});

test("reordering the realtime shelf counts as an unsaved change", () => {
  const box = sandbox();
  const draft = realtimeDraft();
  const before = box.draftAutoSnapshot(draft);
  box.moveDraftShelfModelEarlier(draft, REALTIME_MINI);
  assert.notEqual(box.draftAutoSnapshot(draft), before);
});

test("reordering the selector shelf counts as an unsaved change", () => {
  const box = sandbox();
  const before = box.draftAutoSnapshot({ models: [], selectorShelf: [JEV, LUNA] });
  const after = box.draftAutoSnapshot({ models: [], selectorShelf: [LUNA, JEV] });
  assert.notEqual(after, before);
});

test("step 4 HTML: 往前 only on backups; step 5 HTML: 未開啟 and a remove button per model", () => {
  const box = sandbox();
  const html = box.modelWizardSelectorHtml(box.modelWizardSelectorView({ catalog: DECISIONS, draft: { models: [], selectorShelf: [JEV, MSD] } }));
  assert.equal((html.match(/data-selector-earlier=/g) || []).length, 1);
  assert.match(html, /data-selector-earlier="openrouter@microsoft\/microsoft-decision-1"/);
  assert.match(html, /優先/);
  const cards = box.modelWizardExtrasHtml(box.modelWizardExtrasView({ models: [{ id: "openai@gpt-image-2", name: "GPT Image 2", imageShelf: true }] }));
  assert.equal((cards.match(/>未開啟</g) || []).length, 7);
  assert.match(cards, /aria-label="移除 GPT Image 2"/);
  assert.match(cards, /＋ 加入語音轉文字（STT）模型/);
});

const CAPTIONS = "openai@gpt-live-transcribe";
const CAPTIONS_TWO = "openrouter@openai/whisper-2";

test("即時字幕 offers the speech-to-text list and the All Models providers, without Anthropic", () => {
  const box = sandbox();
  const catalogs = {
    ...EXTRA_CATALOGS,
    speech_transcription: [{ id: CAPTIONS_TWO, name: "Whisper 2", provider: "openrouter" }],
    all: [
      { id: CAPTIONS, name: "GPT Live Transcribe", provider: "openai" },
      { id: "anthropic@claude-opus-5-5", name: "Claude Opus 5.5", provider: "anthropic" },
    ],
  };
  const draft = { models: [], removed: {} };
  const list = picker(box, { shelf: "realtime_transcription", catalogs }, draft);
  assert.equal(list.title, "加入即時字幕模型");
  assert.deepEqual(list.rows.map((r) => r.id), [CAPTIONS_TWO, CAPTIONS]);

  box.checkDraftShelfModel(draft, CAPTIONS, true, "GPT Live Transcribe", "speech_transcription");
  box.checkDraftShelfModel(draft, CAPTIONS, true, "GPT Live Transcribe", "realtime_transcription");
  assert.equal(draft.models.length, 1);
  assert.equal(draft.models[0].realtimeTranscriptionShelf, true);
  assert.equal(draft.models[0].speechTranscriptionShelf, undefined);
  const recordings = picker(box, { shelf: "speech_transcription", catalogs }, draft).rows.find((r) => r.id === CAPTIONS);
  assert.deepEqual([recordings.checked, recordings.takenBy], [false, "即時字幕"]);

  const card = plain(box.modelWizardExtrasView(draft)).find((item) => item.shelf === "realtime_transcription");
  assert.deepEqual(card.models.map((m) => m.id), [CAPTIONS]);
  assert.equal(card.hint, "邊說邊出字。聲音會送到 OpenAI。");

  box.checkDraftShelfModel(draft, CAPTIONS, true, "GPT Live Transcribe", "speech_transcription");
  assert.equal(draft.models[0].realtimeTranscriptionShelf, undefined);
});

test("the 即時字幕 card offers 往前, and a new order is an unsaved change", () => {
  const box = sandbox();
  const draft = {
    models: [
      { id: CAPTIONS_TWO, name: "Whisper 2", realtimeTranscriptionShelf: true },
      { id: "openai@gpt-transcribe", name: "Recordings", speechTranscriptionShelf: true },
      { id: CAPTIONS, name: "Live", realtimeTranscriptionShelf: true },
    ],
    removed: {},
  };
  const html = box.modelWizardExtrasHtml(box.modelWizardExtrasView(draft));
  assert.deepEqual([...html.matchAll(/data-extra-earlier="([^"]*)"/g)].map((m) => m[1]), [CAPTIONS]);
  const before = box.draftAutoSnapshot(draft);
  box.moveDraftShelfModelEarlier(draft, CAPTIONS);
  assert.deepEqual(plain(draft.models).map((m) => m.id), [CAPTIONS, "openai@gpt-transcribe", CAPTIONS_TWO]);
  assert.notEqual(box.draftAutoSnapshot(draft), before);
});

test("即時字幕 marks a model that is not from OpenAI, in the add list and on the card", () => {
  const box = sandbox();
  const note = "目前還不能做即時字幕";
  const models = [
    { id: CAPTIONS_TWO, name: "Whisper 2", provider: "openrouter" },
    { id: CAPTIONS, name: "GPT Live Transcribe", provider: "openai" },
  ];
  // The HTML of each model, by Model ID.
  const marked = (html, start) => html.split(start).slice(1)
    .map((part) => [models.find((model) => part.includes(model.id)).id, part.includes(note)]);
  const pickerHtml = (shelf, draft) => box.modelWizardExtraPickerListHtml(
    picker(box, { shelf, catalogs: { ...EXTRA_CATALOGS, speech_transcription: models, all: [] } }, draft),
  );
  const expected = [[CAPTIONS_TWO, true], [CAPTIONS, false]];

  const draft = { models: [], removed: {} };
  assert.deepEqual(marked(pickerHtml("realtime_transcription", draft), 'class="wizard-text-item"'), expected);
  assert.ok(!pickerHtml("speech_transcription", draft).includes(note));

  for (const model of models) box.checkDraftShelfModel(draft, model.id, true, model.name, "realtime_transcription");
  const card = () => box.modelWizardExtrasHtml(box.modelWizardExtrasView(draft));
  assert.deepEqual(marked(card(), 'class="wizard-extra-chip"'), expected);

  for (const model of models) box.checkDraftShelfModel(draft, model.id, true, model.name, "speech_transcription");
  assert.ok(!card().includes(note));
});

const TRANSLATE = "openai@gpt-realtime-translate";
const TRANSLATE_TWO = "ollama_cloud@translator:cloud";
const TRANSLATE_CATALOGS = {
  ...EXTRA_CATALOGS,
  all: [
    { id: TRANSLATE_TWO, name: "Translator", provider: "ollama_cloud" },
    { id: TRANSLATE, name: "GPT Realtime Translate", provider: "openai" },
    { id: "anthropic@claude-opus-5-5", name: "Claude Opus 5.5", provider: "anthropic" },
  ],
};

test("即時口譯 takes its models from the All Models providers, and a model leaves its other shelf", () => {
  const box = sandbox();
  const draft = { models: [], removed: {} };
  const pick = (shelf) => picker(box, { shelf, catalogs: TRANSLATE_CATALOGS }, draft);
  assert.equal(pick("realtime_translation").title, "加入即時口譯模型");
  assert.deepEqual(pick("realtime_translation").rows.map((r) => r.id), [TRANSLATE_TWO, TRANSLATE]);

  box.checkDraftShelfModel(draft, TRANSLATE, true, "GPT Realtime Translate", "realtime");
  box.checkDraftShelfModel(draft, TRANSLATE, true, "GPT Realtime Translate", "realtime_translation");
  assert.equal(draft.models.length, 1);
  assert.equal(draft.models[0].realtimeTranslationShelf, true);
  assert.equal(draft.models[0].realtimeShelf, undefined);
  const conversation = pick("realtime").rows.find((r) => r.id === TRANSLATE);
  assert.deepEqual([conversation.checked, conversation.takenBy], [false, "即時口譯"]);

  const card = plain(box.modelWizardExtrasView(draft)).find((item) => item.shelf === "realtime_translation");
  assert.deepEqual(card.models.map((m) => m.id), [TRANSLATE]);
  assert.equal(card.hint, "說一種語言，馬上聽到另一種語言。聲音會送到 OpenAI。");

  box.checkDraftShelfModel(draft, TRANSLATE, true, "GPT Realtime Translate", "realtime");
  assert.equal(draft.models[0].realtimeTranslationShelf, undefined);
});

test("the 即時口譯 card offers 往前, and a new order is an unsaved change", () => {
  const box = sandbox();
  const draft = {
    models: [
      { id: TRANSLATE_TWO, name: "Translator", realtimeTranslationShelf: true },
      { id: REALTIME, name: "Realtime", realtimeShelf: true },
      { id: TRANSLATE, name: "Translate", realtimeTranslationShelf: true },
    ],
    removed: {},
  };
  const html = box.modelWizardExtrasHtml(box.modelWizardExtrasView(draft));
  assert.deepEqual([...html.matchAll(/data-extra-earlier="([^"]*)"/g)].map((m) => m[1]), [TRANSLATE]);
  const before = box.draftAutoSnapshot(draft);
  box.moveDraftShelfModelEarlier(draft, TRANSLATE);
  assert.deepEqual(plain(draft.models).map((m) => m.id), [TRANSLATE, REALTIME, TRANSLATE_TWO]);
  assert.notEqual(box.draftAutoSnapshot(draft), before);
});

test("即時口譯 marks a model that is not from OpenAI, and the teacher can still check it", () => {
  const box = sandbox();
  const note = "目前還不能做即時口譯";
  const draft = { models: [], removed: {} };
  const rows = picker(box, { shelf: "realtime_translation", catalogs: TRANSLATE_CATALOGS }, draft).rows;
  assert.deepEqual(rows.map((r) => [r.id, r.note]), [[TRANSLATE_TWO, note], [TRANSLATE, ""]]);

  box.checkDraftShelfModel(draft, TRANSLATE_TWO, true, "Translator", "realtime_translation");
  assert.equal(draft.models[0].realtimeTranslationShelf, true);
  assert.ok(box.modelWizardExtrasHtml(box.modelWizardExtrasView(draft)).includes(note));
});
