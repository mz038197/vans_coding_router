import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const source = readFileSync(
  new URL("../../../src/presentation/fastapi/web/model_settings/draft.js", import.meta.url),
  "utf8",
);

function load() {
  const window = {};
  vm.runInNewContext(source, { window });
  return window.VansModelSettings.draft;
}

const rules = load();
// Plain copy, so deepEqual does not compare objects across vm realms.
const plain = (value) => JSON.parse(JSON.stringify(value));
const shelvesOf = (draft) => plain(rules.toDocument(draft)[0].shelves);
const model = (id, fields = {}) => ({ id, name: id, ...fields });

const OLD_DOCUMENT = [{
  name: "VCRouter",
  vendor: "customendpoint",
  models: [
    model("openai@tts", { speechShelf: true }),
    model("ollama_cloud@a", { autoTier: "light" }),
    model("openai@live", { liveShelf: true }),
    model("openrouter@b", { autoTier: "hard" }),
    model("openai@tts-2", { speechShelf: true }),
  ],
}];

const NEW_DOCUMENT = [{
  name: "VCRouter",
  shelves: {
    textShelf: ["openrouter@b", "ollama_cloud@a"],
    speechTranscriptionShelf: ["openai@t"],
    realtimeTranscriptionShelf: ["openai@live-t", "openai@t"],
  },
  models: [model("openrouter@b"), model("ollama_cloud@a"), model("openai@t"), model("openai@live-t")],
}];

test("an old document: the flags and the document order decide each feature", () => {
  assert.deepEqual(shelvesOf(rules.fromDocument(OLD_DOCUMENT, null)), {
    textShelf: ["ollama_cloud@a", "openrouter@b"],
    speechShelf: ["openai@tts", "openai@tts-2"],
    liveShelf: ["openai@live"],
  });
});

test("each old flag gives its own feature", () => {
  const flags = [
    "decisionShelf", "imageShelf", "embeddingsShelf", "speechShelf", "speechTranscriptionShelf",
    "liveShelf", "realtimeShelf", "realtimeTranscriptionShelf", "realtimeTranslationShelf",
  ];
  const document = [{ models: flags.map((flag) => model(`openai@${flag}`, { [flag]: true })) }];
  assert.deepEqual(
    shelvesOf(rules.fromDocument(document, null)),
    Object.fromEntries(flags.map((flag) => [flag, [`openai@${flag}`]])),
  );
});

test("a document with shelves: only shelves decides, also for a model on two features", () => {
  const document = plain(NEW_DOCUMENT);
  document[0].models[0].speechShelf = true;
  assert.deepEqual(shelvesOf(rules.fromDocument(document, "picked")), NEW_DOCUMENT[0].shelves);
});

test("an id in shelves with no model entry goes away, and a repeated id stays one time", () => {
  const document = plain(NEW_DOCUMENT);
  document[0].shelves.textShelf = ["openai@gone", "openrouter@b", "openrouter@b", 7];
  const draft = rules.fromDocument(document, null);
  assert.deepEqual(shelvesOf(draft).textShelf, ["openrouter@b"]);
  assert.equal(rules.isChanged(draft, draft), false);
});

test("a damaged document opens as far as it can be read", () => {
  for (const document of [null, undefined, "x", [], [null], [{ models: "x" }], [{ models: [null, {}, { id: 3 }] }]]) {
    assert.deepEqual(shelvesOf(rules.fromDocument(document, null)), {});
  }
});

test("the draft keeps every field that the page does not show", () => {
  const document = plain(OLD_DOCUMENT);
  Object.assign(document[0], {
    autoTiers: [{ id: "light", name: "輕量", description: "簡單" }, { id: "hard", name: "困難", description: "難" }],
    selectorShelf: ["openrouter@judge"],
    futureField: { a: 1 },
  });
  Object.assign(document[0].models[1], { vision: false, somethingNew: [1, 2] });
  const [provider] = plain(rules.toDocument(rules.fromDocument(document, "automatic")));
  assert.deepEqual(provider.autoTiers, document[0].autoTiers);
  assert.deepEqual(provider.selectorShelf, ["openrouter@judge"]);
  assert.deepEqual(provider.futureField, { a: 1 });
  assert.equal(provider.vendor, "customendpoint");
  assert.deepEqual(
    provider.models.find((entry) => entry.id === "ollama_cloud@a"),
    { id: "ollama_cloud@a", name: "ollama_cloud@a", autoTier: "light", vision: false, somethingNew: [1, 2] },
  );
});

test("the models have the order of the text shelf first, and no old flag", () => {
  const [provider] = plain(rules.toDocument(rules.fromDocument(OLD_DOCUMENT, null)));
  assert.deepEqual(
    provider.models.map((entry) => entry.id),
    ["ollama_cloud@a", "openrouter@b", "openai@tts", "openai@tts-2", "openai@live"],
  );
  assert.equal(provider.models.some((entry) => "speechShelf" in entry || "liveShelf" in entry), false);
});

test("add puts a model last on one feature, and it stays on its other features", () => {
  const before = rules.fromDocument(NEW_DOCUMENT, null);
  const after = rules.addModel(before, "textShelf", { id: "openai@t", name: "Other name" });
  assert.deepEqual(shelvesOf(after).textShelf, ["openrouter@b", "ollama_cloud@a", "openai@t"]);
  assert.deepEqual(shelvesOf(after).speechTranscriptionShelf, ["openai@t"]);
  assert.equal(rules.modelOf(after, "openai@t").name, "openai@t");
  assert.deepEqual(plain(rules.featuresOf(after, "openai@t")), ["textShelf", "speechTranscriptionShelf", "realtimeTranscriptionShelf"]);
  assert.deepEqual(shelvesOf(before), NEW_DOCUMENT[0].shelves, "the old draft does not change");
  assert.deepEqual(shelvesOf(rules.addModel(after, "textShelf", { id: "openai@t" })), shelvesOf(after));
});

test("a new model gets the name of the catalog and the usual limits", () => {
  const draft = rules.addModel(rules.fromDocument(null, null), "textShelf", { id: "openai@gpt-5", name: "GPT-5" });
  const [provider] = plain(rules.toDocument(draft));
  assert.equal(provider.name, "VCRouter");
  assert.equal(provider.models[0].name, "GPT-5");
  assert.equal(provider.models[0].maxInputTokens, 262144);
  assert.equal(provider.models[0].maxOutputTokens, 65536);
  assert.equal(provider.models[0].thinking, true);
});

test("remove takes a model off one feature only", () => {
  const draft = rules.removeModel(rules.fromDocument(NEW_DOCUMENT, null), "speechTranscriptionShelf", "openai@t");
  assert.equal(shelvesOf(draft).speechTranscriptionShelf, undefined);
  assert.deepEqual(shelvesOf(draft).realtimeTranscriptionShelf, ["openai@live-t", "openai@t"]);
});

test("a model on no feature is not in the document", () => {
  const draft = rules.removeModel(rules.fromDocument(NEW_DOCUMENT, null), "textShelf", "openrouter@b");
  assert.equal(plain(rules.toDocument(draft))[0].models.some((entry) => entry.id === "openrouter@b"), false);
});

test("undo puts the last removed model of that feature back at its place, and keeps later edits", () => {
  let draft = rules.fromDocument(NEW_DOCUMENT, null);
  draft = rules.updateModel(draft, "openrouter@b", { name: "我的模型" });
  draft = rules.removeModel(draft, "textShelf", "openrouter@b");
  draft = rules.removeModel(draft, "realtimeTranscriptionShelf", "openai@t");
  draft = rules.addModel(draft, "textShelf", { id: "openai@new", name: "New" });
  assert.equal(rules.lastRemoved(draft, "textShelf"), "openrouter@b");
  assert.equal(rules.lastRemoved(draft, "imageShelf"), null);
  draft = rules.undoRemove(draft, "textShelf");
  assert.deepEqual(shelvesOf(draft).textShelf, ["openrouter@b", "ollama_cloud@a", "openai@new"]);
  assert.equal(rules.modelOf(draft, "openrouter@b").name, "我的模型");
  assert.equal(rules.lastRemoved(draft, "textShelf"), null);
  assert.equal(rules.lastRemoved(draft, "realtimeTranscriptionShelf"), "openai@t");
});

test("undo works for several removals, the last one first", () => {
  const before = rules.fromDocument(NEW_DOCUMENT, null);
  let draft = rules.removeModel(before, "textShelf", "openrouter@b");
  draft = rules.removeModel(draft, "textShelf", "ollama_cloud@a");
  draft = rules.undoRemove(rules.undoRemove(draft, "textShelf"), "textShelf");
  assert.deepEqual(shelvesOf(draft), shelvesOf(before));
  assert.equal(rules.isChanged(draft, before), false);
});

test("a removed model that the teacher adds again has nothing to undo", () => {
  let draft = rules.removeModel(rules.fromDocument(NEW_DOCUMENT, null), "textShelf", "openrouter@b");
  draft = rules.addModel(draft, "textShelf", { id: "openrouter@b", name: "B" });
  assert.equal(rules.lastRemoved(draft, "textShelf"), null);
  assert.deepEqual(shelvesOf(draft).textShelf, ["ollama_cloud@a", "openrouter@b"]);
});

test("move changes the order of one feature only", () => {
  const draft = rules.moveModel(rules.fromDocument(NEW_DOCUMENT, null), "realtimeTranscriptionShelf", 1, 0);
  assert.deepEqual(shelvesOf(draft).realtimeTranscriptionShelf, ["openai@t", "openai@live-t"]);
  assert.deepEqual(shelvesOf(draft).textShelf, NEW_DOCUMENT[0].shelves.textShelf);
  assert.deepEqual(shelvesOf(rules.moveModel(draft, "textShelf", 0, 2)), shelvesOf(draft), "a place outside the list");
  assert.deepEqual(shelvesOf(rules.moveModel(draft, "textShelf", -1, 0)), shelvesOf(draft));
});

test("the draft knows if it changed", () => {
  const base = rules.fromDocument(NEW_DOCUMENT, null);
  const moved = rules.moveModel(base, "textShelf", 0, 1);
  assert.equal(rules.isChanged(moved, base), true);
  assert.equal(rules.isChanged(rules.moveModel(moved, "textShelf", 0, 1), base), false);
  assert.equal(rules.isChanged(rules.setMode(base, "picked"), base), true);
  assert.equal(rules.isChanged(rules.updateModel(base, "openrouter@b", { maxInputTokens: 5 }), base), true);
});

test("the save has the document with shelves, and the choice only when there is one", () => {
  const draft = rules.fromDocument(OLD_DOCUMENT, null);
  const body = plain(rules.saveBody(draft));
  assert.deepEqual(Object.keys(body), ["session_chat_language_models"]);
  assert.deepEqual(body.session_chat_language_models[0].shelves.textShelf, ["ollama_cloud@a", "openrouter@b"]);
  assert.equal(rules.saveBody(rules.setMode(draft, "automatic")).classroom_model_choice, "automatic");
});

test("the list to add has only the models that can do the feature and are not chosen", () => {
  const catalog = {
    models: [
      { id: "openai@t", name: "T", features: ["speechTranscriptionShelf", "realtimeTranscriptionShelf"] },
      { id: "openai@t2", name: "T2", features: ["speechTranscriptionShelf"] },
      { id: "openai@chat", name: "Chat", features: ["textShelf"] },
      { id: "openai@moderation", name: "Moderation", features: [] },
      { id: "openai@new", name: "New", features: null },
    ],
  };
  const draft = rules.fromDocument(NEW_DOCUMENT, null);
  assert.deepEqual(rules.modelsToAdd(catalog, draft, "speechTranscriptionShelf").map((item) => item.id).join(), "openai@t2");
  assert.equal(rules.modelsToAdd(catalog, draft, "imageShelf").length, 0);
});

const SELECTION_DOCUMENT = [{
  ...OLD_DOCUMENT[0],
  autoTiers: [{ id: "light", name: "輕量", description: "簡單" }, { id: "hard", name: "困難", description: "難" }],
  selectorShelf: ["openrouter@judge"],
}];

test("selection by difficulty runs only when the router runs it", () => {
  const runs = (document, mode) => rules.selectionRuns(rules.fromDocument(document, mode));
  assert.equal(runs(SELECTION_DOCUMENT, "automatic"), true);
  assert.equal(runs(SELECTION_DOCUMENT, "picked"), false);
  assert.equal(runs(SELECTION_DOCUMENT, null), false);
  assert.equal(runs(OLD_DOCUMENT, "automatic"), false);
  const edit = (change) => {
    const document = plain(SELECTION_DOCUMENT);
    change(document[0]);
    return runs(document, "automatic");
  };
  assert.equal(edit((provider) => { provider.selectorShelf = []; }), false);
  assert.equal(edit((provider) => { provider.autoTiers[0].description = " "; }), false);
  assert.equal(edit((provider) => { provider.models[1].autoTier = "hard"; }), false);
});
