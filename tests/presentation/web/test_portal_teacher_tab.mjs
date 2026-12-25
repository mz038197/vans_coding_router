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
  const brace = source.indexOf("{", source.indexOf(")", at));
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

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    contains: (name) => set.has(name),
    add: (name) => {
      set.add(name);
    },
    remove: (name) => {
      set.delete(name);
    },
    toggle(name, force) {
      if (force === true) {
        set.add(name);
        return true;
      }
      if (force === false) {
        set.delete(name);
        return false;
      }
      if (set.has(name)) {
        set.delete(name);
        return false;
      }
      set.add(name);
      return true;
    },
  };
}

function loadTeacherTabFns() {
  const names = [
    "filterCourses",
    "escapeHtml",
    "currentTeacherTabId",
    "placeClassroomInviteCard",
    "syncClassroomInviteCard",
    "showTab",
    "setTeacherMenuOpen",
    "syncCourseSelect",
    "portalStanding",
    "refresh",
    "reloadSessionViews",
    "restoreTabAfterSignIn",
  ];
  const code = [
    "const TEACHER_TAB_IDS = ['inviteTab', 'keyTab', 'classTab', 'monitorTab', 'probeTab', 'adminTab'];",
    "const PORTAL_TAB_KEY = 'vcr_portal_tab';",
    ...names.map((name) => extractNamedFunction(portalHtml, name)),
  ].join("\n");
  return { code, names };
}

function makeSandbox({ activeTab = "keyTab", selectedCourseId = "7", savedTab = null } = {}) {
  const tabIds = ["inviteTab", "keyTab", "classTab", "monitorTab", "probeTab", "adminTab"];
  const byId = {};
  const pageMain = {
    insertBefore(node) {
      node.parentNode = this;
      return node;
    },
  };
  for (const id of tabIds) {
    byId[id] = {
      classList: makeClassList(id === activeTab ? [] : ["hidden"]),
      appendChild(node) {
        node.parentNode = this;
        return node;
      },
    };
  }
  const navButtons = tabIds.map((id) => ({
    dataset: { tab: id },
    classList: makeClassList(id === activeTab ? ["tab-active"] : []),
  }));
  byId.student = { classList: makeClassList(["hidden"]), parentNode: byId.inviteTab };
  byId.teacher = { classList: makeClassList(["hidden"]), parentNode: pageMain };
  byId.adminBtn = { classList: makeClassList(["hidden"]) };
  byId.appShell = { classList: makeClassList([]) };
  byId.teacherMenuButton = {
    setAttribute() {},
    querySelector() {
      return { className: "" };
    },
  };
  byId.teacherMenu = { inert: false };
  byId["sessions-panel"] = { classList: makeClassList([]) };
  byId.courseSelect = { value: selectedCourseId, innerHTML: "" };
  byId.courseStatusFilter = { value: "active" };
  byId.courseSearch = { value: "" };
  byId.courseDetail = { innerHTML: "" };

  const store = new Map(savedTab === null ? [] : [["vcr_portal_tab", savedTab]]);
  const sandbox = {
    sessionStorage: {
      store,
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    selectedCourseId,
    currentUserId: null,
    currentRoles: ["student"],
    teacherClasses: [],
    document: {
      getElementById(id) {
        return byId[id] ?? null;
      },
      querySelector(selector) {
        if (String(selector).includes("tab-active")) {
          return navButtons.find((btn) => btn.classList.contains("tab-active")) ?? null;
        }
        return null;
      },
      querySelectorAll(selector) {
        if (String(selector).includes("sidebar-nav-btn")) return navButtons;
        return [];
      },
    },
    async api(path) {
      if (path === "/auth/me") {
        return {
          id: 1,
          roles: ["teacher"],
          standing: { teacher: true, admin: false },
          keys: [],
          classes: [{ id: 7, name: "Python 入門", status: "active", member_count: 2 }],
        };
      }
      return {};
    },
    showAppShell() {},
    updatePortalSessionNotice() {},
    loadMyLogs() {},
    loadMySittings() {},
    window: {
      matchMedia() {
        return { matches: false };
      },
    },
    avatarMenu: { show() {} },
    renderActiveKeysSection() {},
    renderTeacherKeyMeta() {},
    renderCourseDetailPanel() {},
    syncMonitorCourseSelect() {},
    ensureLogResourceTypes() {},
    syncProbeApiKey() {},
    startUpstreamPoolsPoll() {},
    stopUpstreamPoolsPoll() {},
    enhancePortalWithWebMcp() {},
    async loadClassSessions() {},
    async loadAdminClassSessions() {},
  };

  const { code } = loadTeacherTabFns();
  vm.runInNewContext(code, sandbox);
  return { sandbox, byId, navButtons };
}

function activeTab(navButtons) {
  const active = navButtons.find((btn) => btn.classList.contains("tab-active"));
  return active?.dataset.tab ?? null;
}

test("opening the teacher rail with no selected tab lands on 課堂邀請碼", () => {
  const { sandbox } = makeSandbox({ activeTab: "none" });
  assert.equal(sandbox.currentTeacherTabId(), "inviteTab");
});

test("teacher refresh keeps the invite card on 課堂邀請碼 only", async () => {
  const { sandbox, byId, navButtons } = makeSandbox({ activeTab: "inviteTab" });
  await sandbox.refresh();
  assert.equal(activeTab(navButtons), "inviteTab");
  assert.equal(byId.student.parentNode, byId.inviteTab);
  assert.equal(byId.student.classList.contains("hidden"), false);
  assert.equal(byId.inviteTab.classList.contains("hidden"), false);
  sandbox.showTab("keyTab");
  assert.equal(byId.inviteTab.classList.contains("hidden"), true);
  assert.equal(byId.keyTab.classList.contains("hidden"), false);
  assert.equal(byId.student.parentNode, byId.inviteTab);
});

test("a student without the teacher rail still gets the centered invite card", async () => {
  const { sandbox, byId } = makeSandbox({ activeTab: "inviteTab" });
  sandbox.api = async (path) => {
    if (path === "/auth/me") {
      return { id: 2, roles: ["student"], standing: { teacher: false, admin: false }, keys: [], classes: [] };
    }
    return {};
  };
  await sandbox.refresh();
  assert.equal(byId.teacher.classList.contains("hidden"), true);
  assert.equal(byId.student.classList.contains("hidden"), false);
  assert.equal(byId.student.parentNode, byId.teacher.parentNode);
  assert.notEqual(byId.student.parentNode, byId.inviteTab);
});

test("teacher refresh keeps 個人 API Key when it is current", async () => {
  const { sandbox, byId, navButtons } = makeSandbox({ activeTab: "keyTab" });
  await sandbox.refresh();
  assert.equal(activeTab(navButtons), "keyTab");
  assert.equal(byId.keyTab.classList.contains("hidden"), false);
  assert.equal(byId.classTab.classList.contains("hidden"), true);
});

test("session-settings reload keeps 我的課程 when it is current", async () => {
  const { sandbox, byId, navButtons } = makeSandbox({ activeTab: "classTab" });
  await sandbox.reloadSessionViews(7);
  assert.equal(activeTab(navButtons), "classTab");
  assert.equal(byId.classTab.classList.contains("hidden"), false);
  assert.equal(byId.keyTab.classList.contains("hidden"), true);
  assert.equal(sandbox.selectedCourseId, "7");
  assert.equal(byId.courseSelect.value, "7");
});

// ---- After the sign-in again, the Portal opens the saved tab (VC-268) ----

const STUDENT_ME = { id: 2, roles: ["student"], standing: { teacher: false, admin: false }, keys: [], classes: [] };
const TEACHER_ME = { id: 1, roles: ["teacher"], standing: { teacher: true, admin: false }, keys: [], classes: [] };
const ADMIN_ME = { id: 3, roles: ["admin"], standing: { teacher: false, admin: true }, keys: [], classes: [] };

// A page that opens fresh after the Sign-in Page: the HTML default tab is 課堂邀請碼.
function signedInAgain(me, savedTab) {
  const page = makeSandbox({ activeTab: "inviteTab", savedTab });
  page.sandbox.api = async (path) => (path === "/auth/me" ? me : {});
  return page;
}

test("a teacher returns to 我的課程, 課堂監看 and 模型測試", async () => {
  for (const tab of ["classTab", "monitorTab", "probeTab"]) {
    const { sandbox, byId, navButtons } = signedInAgain(TEACHER_ME, tab);
    await sandbox.refresh();
    assert.equal(activeTab(navButtons), tab);
    assert.equal(byId[tab].classList.contains("hidden"), false);
    assert.equal(byId.inviteTab.classList.contains("hidden"), true);
  }
});

test("an admin returns to 管理", async () => {
  const { sandbox, byId, navButtons } = signedInAgain(ADMIN_ME, "adminTab");
  await sandbox.refresh();
  assert.equal(activeTab(navButtons), "adminTab");
  assert.equal(byId.adminTab.classList.contains("hidden"), false);
});

test("a teacher who is not an admin gets the default tab for adminTab", async () => {
  const { sandbox, byId, navButtons } = signedInAgain(TEACHER_ME, "adminTab");
  await sandbox.refresh();
  assert.equal(activeTab(navButtons), "inviteTab");
  assert.equal(byId.adminTab.classList.contains("hidden"), true);
});

test("a student gets the default page for adminTab, a teacher tab, or an unknown id", async () => {
  for (const saved of ["adminTab", "classTab", "monitorTab", "teacher", "javascript:alert(1)"]) {
    const { sandbox, byId, navButtons } = signedInAgain(STUDENT_ME, saved);
    await sandbox.refresh();
    assert.equal(byId.teacher.classList.contains("hidden"), true);
    assert.equal(activeTab(navButtons), "inviteTab");
    for (const tab of ["keyTab", "classTab", "monitorTab", "probeTab", "adminTab"]) {
      assert.equal(byId[tab].classList.contains("hidden"), true);
    }
    assert.equal(sandbox.sessionStorage.getItem("vcr_portal_tab"), null);
  }
});

test("a teacher gets the default tab for an unknown id", async () => {
  for (const saved of ["", "student", "deviceSessions", "constructor"]) {
    const { sandbox, navButtons } = signedInAgain(TEACHER_ME, saved);
    await sandbox.refresh();
    assert.equal(activeTab(navButtons), "inviteTab");
  }
});

test("the saved tab is read one time: the next page load opens the default tab", async () => {
  const first = signedInAgain(TEACHER_ME, "monitorTab");
  await first.sandbox.refresh();
  assert.equal(activeTab(first.navButtons), "monitorTab");
  assert.equal(first.sandbox.sessionStorage.getItem("vcr_portal_tab"), null);
  // Reload the page: the same browser tab keeps the same sessionStorage.
  const again = signedInAgain(TEACHER_ME, null);
  again.sandbox.sessionStorage = first.sandbox.sessionStorage;
  await again.sandbox.refresh();
  assert.equal(activeTab(again.navButtons), "inviteTab");
});

test("a later refresh in the same page keeps the current tab", async () => {
  const { sandbox, navButtons } = signedInAgain(TEACHER_ME, "probeTab");
  await sandbox.refresh();
  sandbox.showTab("keyTab");
  await sandbox.refresh();
  assert.equal(activeTab(navButtons), "keyTab");
});

test("prompt logging toggle does not start personal API Key", () => {
  const source = extractNamedFunction(portalHtml, "toggleSessionPromptLogging");
  assert.doesNotMatch(source, /showTab\s*\(/);
  assert.doesNotMatch(source, /\brefresh\s*\(/);
  assert.doesNotMatch(source, /\breloadSessionViews\s*\(/);
});

test("the sitting's capability chips name Live, Realtime, Realtime Translation and the two speech shelves", () => {
  const cell = extractNamedFunction(portalHtml, "sessionCapabilitiesCell");
  assert.match(cell, /chip\('即時對話（Live）', liveOn/);
  assert.match(cell, /sessionHasShelf\(session, 'liveShelf'\)/);
  assert.match(cell, /chip\('語音對話（Realtime）', realtimeOn/);
  assert.match(cell, /sessionHasShelf\(session, 'realtimeShelf'\)/);
  assert.match(cell, /chip\('文字轉語音（TTS）', ttsOn/);
  assert.match(cell, /chip\('語音轉文字（STT）', speechOn/);
  assert.match(cell, /chip\('即時字幕', captionsOn/);
  assert.match(cell, /sessionHasShelf\(session, 'realtimeTranscriptionShelf'\)/);
  assert.match(cell, /chip\('即時口譯', translationOn/);
  assert.match(cell, /sessionHasShelf\(session, 'realtimeTranslationShelf'\)/);
  assert.doesNotMatch(cell, /即時語音轉文字/);
});

const SHELVES = [
  "textShelf", "decisionShelf", "imageShelf", "embeddingsShelf", "speechShelf", "speechTranscriptionShelf",
  "liveShelf", "realtimeShelf", "realtimeTranscriptionShelf", "realtimeTranslationShelf",
];

// What a sitting's card shows for its document: the Model IDs of each shelf that has one.
function cardShelves(document) {
  const context = {};
  vm.createContext(context);
  const names = ["sessionModels", "sessionShelfModels", "sessionHasShelf"];
  vm.runInContext(names.map((name) => extractNamedFunction(portalHtml, name)).join("\n"), context);
  const session = { session_chat_language_models: document };
  const found = {};
  for (const shelf of SHELVES) {
    const ids = Array.from(context.sessionShelfModels(session, shelf), (model) => model.id);
    assert.equal(context.sessionHasShelf(session, shelf), ids.length > 0);
    if (ids.length) found[shelf] = ids;
  }
  return found;
}

test("the card of a sitting reads the shelf flags of an old document, in document order", () => {
  const flagged = SHELVES.slice(1).map((shelf) => ({ id: `openai@${shelf}`, [shelf]: true }));
  assert.deepEqual(cardShelves([{ models: [{ id: "a@one" }, ...flagged] }, null, { models: [{ id: "a@two", imageShelf: false }, null] }]), {
    textShelf: ["a@one", "a@two"],
    ...Object.fromEntries(SHELVES.slice(1).map((shelf) => [shelf, [`openai@${shelf}`]])),
  });
  assert.deepEqual(cardShelves(null), {});
});

test("the card of a sitting reads only `shelves` when the document has it", () => {
  const document = [{
    shelves: { textShelf: ["a@two", "a@one", "a@gone", "a@two"], imageShelf: ["a@one"], liveShelf: "x" },
    models: [{ id: "a@one", speechShelf: true }, { id: "a@two" }, { id: "a@three" }],
  }];
  assert.deepEqual(cardShelves(document), { textShelf: ["a@two", "a@one"], imageShelf: ["a@one"] });
  assert.deepEqual(cardShelves([{ shelves: {}, models: [{ id: "a@one" }] }]), {});
  assert.deepEqual(cardShelves([{ shelves: [], models: [{ id: "a@one" }] }]), { textShelf: ["a@one"] });
});

test("課堂設定 has a 網路搜尋與讀取 switch that patches web_search_enabled", () => {
  const cell = extractNamedFunction(portalHtml, "sessionCapabilitiesCell");
  assert.match(cell, /網路搜尋與讀取 \$\{searchOn/);
  assert.match(cell, /chip\('網路搜尋與讀取'/);
  assert.match(cell, /toggleSessionWebSearch\(/);
  const source = extractNamedFunction(portalHtml, "toggleSessionWebSearch");
  assert.match(source, /method:\s*'PATCH'/);
  assert.match(source, /web_search_enabled:\s*enabled/);
  assert.match(source, /'網路搜尋與讀取 開' : '網路搜尋與讀取 關'/);
  assert.doesNotMatch(source, /showTab\s*\(/);
  assert.doesNotMatch(source, /\brefresh\s*\(/);
  assert.doesNotMatch(source, /\breloadSessionViews\s*\(/);
  const state = extractNamedFunction(portalHtml, "sessionWebSearchEnabled");
  assert.match(state, /return value === true/);
});

test("我的課程 mutations do not hard-switch to personal API Key", () => {
  for (const name of ["createClass", "createSession", "endCourse", "disableClassMember"]) {
    const source = extractNamedFunction(portalHtml, name);
    assert.doesNotMatch(source, /showTab\s*\(\s*['"]keyTab['"]\s*\)/);
  }
});

test("failed class-settings saves do not switch tab", () => {
  for (const name of [
    "saveEditExpiresModal",
    "saveEditCatalogModal",
    "saveSessionChatLanguageModels",
    "beginEditSessionName",
    "beginEditSessionSeatLimit",
    "endSessionNow",
  ]) {
    const source = extractNamedFunction(portalHtml, name);
    assert.doesNotMatch(source, /showTab\s*\(/);
  }
});

// The functions that draw a log's model as a tag (VC-200).
const LOG_MODEL_TAG_FUNCTIONS = [
  "escapeHtml", "modelIdPrefix", "upstreamLogoHtml", "shortModelName", "logModelName", "logModelTagHtml", "renderLogModel",
];

test("Prompt Log model cell shows the model tag, and the tier name and confidence only when stored", () => {
  const code = LOG_MODEL_TAG_FUNCTIONS.map((name) => extractNamedFunction(portalHtml, name)).join("\n");
  const sandbox = {};
  vm.runInNewContext(`${code}\nthis.renderLogModel = renderLogModel;`, sandbox);
  const tiered = sandbox.renderLogModel({ model: "openrouter@vendor/strong", tier_name: "進階", tier_confidence: 0.92 });
  assert.match(tiered, /upstream-logo-openrouter[^]*>strong</);
  assert.match(tiered, /title="openrouter@vendor\/strong"/);
  assert.match(tiered, /進階 · 0\.92/);
  const untiered = sandbox.renderLogModel({ model: "openrouter@vendor/light", tier_name: null, tier_confidence: null });
  assert.doesNotMatch(untiered, /class="hint"/);
  assert.equal(sandbox.renderLogModel({ model: "x", tier_name: "<b>", tier_confidence: 1 }).includes("<b>"), false);
  assert.match(extractNamedFunction(portalHtml, "renderPromptLogTable"), /renderLogModel\(item, names\)/);
});

function modelEditorSandbox(extra = {}) {
  const stencil = portalHtml.match(/const VCROUTER_STENCIL = \{[\s\S]*?\n {4}\};/)[0];
  const code = [
    stencil,
    ...["modelsFromDocument", "draftFromDocument", "documentFromDraft", "stencilDraftModel",
      "uploadedSessionChatModelsDraft"].map((name) => extractNamedFunction(portalHtml, name)),
  ].join("\n");
  const sandbox = { ...extra };
  vm.runInNewContext(
    `${code}\nthis.draftFromDocument = draftFromDocument;\nthis.documentFromDraft = documentFromDraft;\n` +
      "this.uploadedSessionChatModelsDraft = uploadedSessionChatModelsDraft;",
    sandbox,
  );
  return sandbox;
}

const TIERED_DOCUMENT = [{
  name: "VCRouter",
  vendor: "customendpoint",
  autoTiers: [{ id: "t-light", name: "輕量", description: "小問題" }, { id: "t-hard", name: "困難", description: "大問題" }],
  selectorShelf: ["openrouter@typesafe/jev-1.14"],
  models: [{ id: "ollama_cloud@light:cloud", name: "light", autoTier: "t-light" }],
}];

test("下載目前清單 carries the draft's tiers, selector shelf, and model tiers", () => {
  const sandbox = modelEditorSandbox();
  const out = JSON.parse(JSON.stringify(sandbox.documentFromDraft(sandbox.draftFromDocument(TIERED_DOCUMENT))));
  assert.deepEqual(out[0].autoTiers, TIERED_DOCUMENT[0].autoTiers);
  assert.deepEqual(out[0].selectorShelf, TIERED_DOCUMENT[0].selectorShelf);
  assert.equal(out[0].models[0].autoTier, "t-light");
  assert.match(extractNamedFunction(portalHtml, "downloadCurrentSessionChatModels"), /documentFromDraft\(sessionChatModelsDraft\)/);
});

test("upload asks the Portal to merge the file into the open draft", async () => {
  const calls = [];
  const sandbox = modelEditorSandbox({
    api: async (path, options) => {
      calls.push({ path, options });
      return TIERED_DOCUMENT;
    },
  });
  const draft = sandbox.draftFromDocument([]);
  const next = await sandbox.uploadedSessionChatModelsDraft(JSON.stringify(TIERED_DOCUMENT), draft);
  assert.equal(calls[0].path, "/teacher/session-chat-language-models/upload");
  assert.equal(calls[0].options.method, "POST");
  const body = JSON.parse(calls[0].options.body);
  assert.deepEqual(body.uploaded, TIERED_DOCUMENT);
  assert.equal(body.current[0].models.length, 0);
  assert.deepEqual(JSON.parse(JSON.stringify(next.autoTiers)), TIERED_DOCUMENT[0].autoTiers);
  assert.equal(next.models[0].autoTier, "t-light");

  await assert.rejects(sandbox.uploadedSessionChatModelsDraft("{", draft), /JSON 無法解析/);
  assert.equal(calls.length, 1);
});

test("我的對話紀錄 table drops the student column and keeps the detail button", () => {
  const code = [
    ...LOG_MODEL_TAG_FUNCTIONS, "formatLogPreview", "formatTokenCount", "renderPromptLogTable",
  ].map((name) => extractNamedFunction(portalHtml, name)).join("\n");
  const sandbox = {
    formatLocalDateTime: (value) => value,
    renderLogEndpointTag: () => "",
    renderStatusTag: () => "",
  };
  vm.runInNewContext(`${code}\nthis.renderPromptLogTable = renderPromptLogTable;`, sandbox);
  const item = { id: 1, created_at: "2026-06-01T00:00:00+00:00", user_name: "Stu", model: "m", status: "ok", total_tokens: 12345, message_preview: "hi" };
  const personal = sandbox.renderPromptLogTable([item], true);
  const classList = sandbox.renderPromptLogTable([item], false);
  assert.doesNotMatch(personal, /學生|Stu/);
  assert.match(personal, /showPromptDetail\(1, true\)/);
  assert.match(personal, /<th>Token<\/th>/);
  assert.match(personal, /12k/);
  assert.doesNotMatch(classList, /Token/);
  assert.match(classList, /學生/);
  assert.match(classList, /showPromptDetail\(1\)/);
});
