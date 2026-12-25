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
const { draft: rules, settingsFile, view, page } = window.VansModelSettings;
const plain = (value) => JSON.parse(JSON.stringify(value));

const TIERS = [{ id: "t1", name: "簡單", description: "小問題" }, { id: "t2", name: "困難", description: "大問題" }];
const DOCUMENT = [{
  autoTiers: TIERS,
  selectorShelf: ["openrouter@judge"],
  shelves: { textShelf: ["openai@b", "openai@a"], imageShelf: ["openai@a", "openai@b"] },
  models: [{ id: "openai@a", name: "A", autoTier: "t1" }, { id: "openai@b", name: "B", autoTier: "t2" }],
}];
const UPLOAD_URL = "/teacher/session-chat-language-models/upload";
const fileWith = (text) => ({ text: async () => text });

// `onUpload` gets the body of the upload and gives the document of the server.
async function openEditor({ choice = "automatic", onUpload }) {
  const calls = [];
  const source = page.classSessionSource({
    classId: 12,
    sessionId: 34,
    async request(url, options = {}) {
      calls.push({ url, method: options.method ?? "GET", body: options.body && JSON.parse(options.body) });
      if (url === UPLOAD_URL) return onUpload(calls.at(-1).body);
      if (url === "/teacher/router-model-template") return [{ models: [{ id: "openai@a", name: "A" }, { id: "openai@p", name: "P", imageShelf: true }] }];
      return { session_chat_language_models: plain(DOCUMENT), classroom_model_choice: choice };
    },
  });
  const editor = page.createEditor(source);
  await editor.open();
  return { editor, source, uploads: () => calls.filter((call) => call.url === UPLOAD_URL), calls };
}

test("更多 has upload, the two downloads and the Model IDs", () => {
  const html = view.frameHtml({ title: "課堂模型設定", place: "" });
  const items = [...html.split("data-menu")[1].matchAll(/data-act="([\w-]+)">([^<]+)</g)].slice(0, 4).map((m) => [m[1], m[2]]);
  assert.deepEqual(items, [["upload", "上傳清單…"], ["download-template", "下載範本"], ["download-current", "下載目前清單"], ["ids", "顯示模型 ID"]]);
  assert.match(html, /<input type="file"[^>]*accept="\.json,application\/json"/);
});

test("each row has its Model ID for 顯示模型 ID", () => {
  const html = view.featureHtml({ draft: rules.fromDocument(DOCUMENT, "automatic"), shelf: "textShelf", catalog: null, problems: [], openModel: null });
  assert.deepEqual([...html.matchAll(/<code class="ms-id">([^<]+)</g)].map((m) => m[1]), ["openai@b", "openai@a"]);
});

test("下載目前清單 has the draft with its changes, and each feature apart", async () => {
  const { editor, source } = await openEditor({});
  editor.change((draft) => rules.moveModel(draft, "imageShelf", 0, 1));
  const [provider] = JSON.parse(settingsFile.textOf(editor.state.draft));
  assert.deepEqual(provider.shelves, { textShelf: ["openai@b", "openai@a"], imageShelf: ["openai@b", "openai@a"] });
  assert.deepEqual(provider.autoTiers, TIERS);
  assert.deepEqual(provider.selectorShelf, ["openrouter@judge"]);
  assert.deepEqual(provider.models.map((model) => model.autoTier), ["t2", "t1"]);
  assert.equal(source.fileName, "session-chat-language-models-34.json");
});

test("下載範本 has shelves too, also for a template with old flags", async () => {
  const { source } = await openEditor({});
  const [provider] = JSON.parse(settingsFile.textOf(await source.readTemplate()));
  assert.deepEqual(provider.shelves, { textShelf: ["openai@a"], imageShelf: ["openai@p"] });
});

test("an upload sends the draft, the file and the choice, and saves nothing", async () => {
  const answer = [{ shelves: { textShelf: ["openai@new"] }, models: [{ id: "openai@new", name: "New" }] }];
  const { editor, source, uploads, calls } = await openEditor({ choice: "picked", onUpload: () => answer });
  await settingsFile.load(editor, source, fileWith('[{"models":[]}]'));
  const [{ method, body }] = uploads();
  assert.equal(method, "POST");
  assert.deepEqual(body.uploaded, [{ models: [] }]);
  assert.deepEqual(body.current[0].shelves, DOCUMENT[0].shelves);
  assert.equal(body.classroom_model_choice, "picked");
  assert.deepEqual(plain(rules.modelIds(editor.state.draft, "textShelf")), ["openai@new"]);
  assert.equal(editor.state.draft.mode, "picked");
  assert.equal(editor.isDirty(), true);
  assert.equal(calls.some((call) => call.method === "PATCH"), false);
});

test("a file with the same settings changes nothing", async () => {
  const { editor, source } = await openEditor({ onUpload: ({ uploaded }) => uploaded });
  await settingsFile.load(editor, source, fileWith(settingsFile.textOf(editor.state.draft)));
  assert.equal(editor.isDirty(), false);
});

test("a file that is refused, not JSON or not readable keeps the draft and gives the reason", async () => {
  const { editor, source, uploads } = await openEditor({ onUpload: () => { throw new Error("難度名稱「同名」重複"); } });
  const before = editor.state.draft;
  await assert.rejects(settingsFile.load(editor, source, fileWith("[]")), { message: "難度名稱「同名」重複" });
  await assert.rejects(settingsFile.load(editor, source, fileWith("{")), { message: "這個檔案不是 JSON 檔" });
  await assert.rejects(settingsFile.load(editor, source, { text: async () => { throw new Error("NotReadable"); } }), { message: "讀不到這個檔案" });
  assert.equal(uploads().length, 1);
  assert.equal(editor.state.draft, before);
  const html = view.dialogHtml({ kind: "file-refused", text: "<b>難度</b>" });
  assert.match(html, /沒有載入檔案.*沒有改變/s);
  assert.doesNotMatch(html, /<b>|沒有儲存/);
});

test("a change of the teacher during the upload is not lost", async () => {
  let change = (editor) => editor.change((draft) => rules.moveModel(draft, "imageShelf", 0, 1));
  const opened = await openEditor({
    onUpload({ current }) {
      change?.(opened.editor);
      change = null;
      return current;
    },
  });
  await settingsFile.load(opened.editor, opened.source, fileWith("[]"));
  assert.equal(opened.uploads().length, 2);
  assert.deepEqual(plain(rules.modelIds(opened.editor.state.draft, "imageShelf")), ["openai@b", "openai@a"]);
});
