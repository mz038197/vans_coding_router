// The 排序 select above the Class Session cards, and the saved view (VC-274, spec VC-270).
// The view is one JSON object in localStorage under vcr.courseCards.view, shared by every Class.
// VC-275 adds the 狀態 filter to the same object.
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
  const brace = source.indexOf("{", source.indexOf(")", at));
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

// A name in CAPS is a top-level const (a shared table), else a function.
function extractNamed(source, name) {
  if (!/^[A-Z][A-Z0-9_]*$/.test(name)) return extractNamedFunction(source, name);
  const at = source.indexOf(`const ${name} =`);
  if (at < 0) throw new Error(`missing const ${name}`);
  let depth = 0;
  for (let i = at; i < source.length; i += 1) {
    const ch = source[i];
    if ("([{".includes(ch)) depth += 1;
    else if (")]}".includes(ch)) depth -= 1;
    else if (ch === ";" && depth === 0) return source.slice(at, i + 1);
  }
  throw new Error(`unclosed const ${name}`);
}

const VIEW_FUNCTIONS = ["COURSE_CARD_STATUSES", "COURSE_CARD_FILTERS", "COURSE_CARD_SORTS", "COURSE_CARD_VIEW_STORAGE_KEY", "courseCardViewStore", "normalizeCourseCardView", "readCourseCardView", "writeCourseCardView"];
const SORT_FUNCTIONS = ["classInProgressAt", "sessionInProgressAt", "sessionStatusAt", "COURSE_CARD_STATUSES", "courseCardStartAt", "sortCourseCardSessions"];

function load(names, context = {}) {
  vm.createContext(context);
  vm.runInContext([...new Set(names)].map((name) => extractNamed(portalHtml, name)).join("\n"), context);
  return context;
}

function memoryStorage(initial = {}) {
  const items = { ...initial };
  return {
    items,
    getItem: (key) => (key in items ? items[key] : null),
    setItem: (key, value) => {
      items[key] = String(value);
    },
  };
}

const KEY = "vcr.courseCards.view";

// ---------- Saved view: read and write ----------

test("nothing saved: the sort is by status", () => {
  const { readCourseCardView } = load(VIEW_FUNCTIONS);
  assert.equal(readCourseCardView(memoryStorage()).sort, "status");
});

test("each sort choice is saved under one key for every Class and reads back", () => {
  const { readCourseCardView, writeCourseCardView } = load(VIEW_FUNCTIONS);
  for (const sort of ["status", "newest", "oldest"]) {
    const storage = memoryStorage();
    writeCourseCardView(storage, { sort });
    assert.deepEqual(Object.keys(storage.items), [KEY]);
    assert.equal(JSON.parse(storage.items[KEY]).sort, sort);
    assert.equal(readCourseCardView(storage).sort, sort);
  }
});

test("the saved view is a JSON object, so the status filter (VC-275) can join it", () => {
  const { writeCourseCardView } = load(VIEW_FUNCTIONS);
  const storage = memoryStorage();
  writeCourseCardView(storage, { sort: "oldest" });
  const saved = JSON.parse(storage.items[KEY]);
  assert.equal(typeof saved, "object");
  assert.ok(!Array.isArray(saved));
});

test("an unknown sort value reads as the sort by status", () => {
  const { readCourseCardView } = load(VIEW_FUNCTIONS);
  for (const sort of ["nonsense", "", 3, null]) {
    assert.equal(readCourseCardView(memoryStorage({ [KEY]: JSON.stringify({ sort }) })).sort, "status", String(sort));
  }
});

test("broken JSON, or JSON that is not an object, reads as the default", () => {
  const { readCourseCardView } = load(VIEW_FUNCTIONS);
  for (const raw of ["{not json", "null", "[\"newest\"]", "\"newest\"", "42"]) {
    assert.equal(readCourseCardView(memoryStorage({ [KEY]: raw })).sort, "status", raw);
  }
});

test("localStorage that throws, or no localStorage, reads as the default", () => {
  const { readCourseCardView } = load(VIEW_FUNCTIONS);
  const throwing = {
    getItem: () => {
      throw new Error("SecurityError");
    },
  };
  assert.equal(readCourseCardView(throwing).sort, "status");
  // No storage given and no localStorage global in this context.
  assert.equal(readCourseCardView().sort, "status");
});

test("a write that localStorage refuses does not throw", () => {
  const { writeCourseCardView } = load(VIEW_FUNCTIONS);
  const refusing = {
    getItem: () => null,
    setItem: () => {
      throw new Error("QuotaExceededError");
    },
  };
  assert.doesNotThrow(() => writeCourseCardView(refusing, { sort: "newest" }));
  assert.equal(writeCourseCardView(refusing, { sort: "newest" }).sort, "newest");
  assert.doesNotThrow(() => writeCourseCardView(undefined, { sort: "newest" }));
});

test("a write keeps the other saved choices and drops an unknown sort", () => {
  const { readCourseCardView, writeCourseCardView } = load(VIEW_FUNCTIONS);
  const storage = memoryStorage();
  writeCourseCardView(storage, { sort: "oldest" });
  writeCourseCardView(storage, {});
  assert.equal(readCourseCardView(storage).sort, "oldest");
  writeCourseCardView(storage, { sort: "nonsense" });
  assert.equal(readCourseCardView(storage).sort, "status");
});

// ---------- The 排序 select ----------

test("the 排序 select has the three choices, marks the saved one, and has its own row style", () => {
  const { courseCardViewHtml } = load(["escapeHtml", ...VIEW_FUNCTIONS, "courseCardViewHtml"]);
  const html = courseCardViewHtml(5, { sort: "newest" });
  // .course-toolbar sticks to the top. This row then covers the Class menu.
  assert.match(html, /class="course-card-view"/);
  assert.match(html, /<select[^>]*aria-label="排序"/);
  assert.match(html, /<select id="courseCardSort"[^>]*onchange="onCourseCardViewChange\(5, \{ sort: this\.value \}\)"/);
  const sortSelect = html.slice(html.indexOf('aria-label="排序"'), html.indexOf("</select>"));
  const options = [...sortSelect.matchAll(/<option value="([^"]+)"( selected)?>([^<]+)<\/option>/g)].map((m) => [m[1], Boolean(m[2]), m[3]]);
  assert.deepEqual(options, [
    ["status", false, "依狀態"],
    ["newest", true, "開始時間：新到舊"],
    ["oldest", false, "開始時間：舊到新"],
  ]);
});

// ---------- Wiring: the card list uses the saved sort ----------

const NOW = Date.parse("2026-12-15T10:00:00Z");
const ACTIVE = { status: "active", ends_at: null };
const ENDED = { status: "ended", ends_at: null };

function sitting(id, name, start, hours = 2) {
  return {
    id,
    name,
    session_at: start,
    expires_at: new Date(Date.parse(start) + hours * 3600 * 1000).toISOString(),
    created_at: "2026-09-01T00:00:00Z",
  };
}

// Server order (newest start first). 第0堂 is in progress, 第8堂 has not started.
const SERVER_ORDER = [
  sitting(109, "第8堂", "2026-12-16T09:00:00Z"),
  sitting(108, "第7堂", "2026-12-09T09:00:00Z"),
  sitting(110, "第0堂", "2026-11-14T09:00:00Z", 24 * 60),
  sitting(105, "第4堂", "2026-11-11T09:00:00Z"),
];

function frozenDate(now) {
  const RealDate = Date;
  return class FrozenDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) super(now);
      else super(...args);
    }
    static now() {
      return now;
    }
  };
}

function loadRender({ storage = memoryStorage(), course = ACTIVE } = {}) {
  const panel = { innerHTML: "" };
  const activity = [];
  const context = {
    Date: frozenDate(NOW),
    window: {},
    localStorage: storage,
    teacherClasses: [{ id: 5, ...course }],
    courseCardSessions: {},
    courseCardServerSessions: {},
    courseCardOpen: {},
    courseUsageCache: {},
    document: { getElementById: (id) => (id === "sessions-panel" ? panel : null) },
    readSavedCourseCards: () => [],
    writeSavedCourseCards: () => {},
    applyCourseUsage: () => {},
    ensureCourseCardTimer: () => {},
    courseCardDefaultOpenIds: () => [],
    courseCardHtml: (classId, session) => `[${session.name}]`,
    loadCourseActivity: async (classId) => {
      activity.push(classId);
    },
  };
  load([...SORT_FUNCTIONS, "COURSE_CARD_FILTERS", "filterCourseCardSessions", "countCourseCardStatuses", ...VIEW_FUNCTIONS, "renderCourseCards", "onCourseCardViewChange"], context);
  return { context, panel, storage, activity };
}

test("a saved 新到舊 sorts the cards by start time only, newest first", () => {
  const { context, panel } = loadRender({ storage: memoryStorage({ [KEY]: JSON.stringify({ sort: "newest" }) }) });
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第8堂][第7堂][第0堂][第4堂]");
});

test("a saved 舊到新 sorts the cards by start time only, oldest first", () => {
  const { context, panel } = loadRender({ storage: memoryStorage({ [KEY]: JSON.stringify({ sort: "oldest" }) }) });
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第4堂][第0堂][第7堂][第8堂]");
});

test("a broken saved view sorts the cards by status", () => {
  const { context, panel } = loadRender({ storage: memoryStorage({ [KEY]: "{broken" }) });
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第0堂][第8堂][第7堂][第4堂]");
});

test("a change of the 排序 select saves the choice and redraws the cards in the new order", () => {
  const { context, panel, storage, activity } = loadRender();
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第0堂][第8堂][第7堂][第4堂]");
  context.onCourseCardViewChange(5, { sort: "oldest" });
  assert.equal(JSON.parse(storage.items[KEY]).sort, "oldest");
  assert.equal(panel.innerHTML, "[第4堂][第0堂][第7堂][第8堂]");
  assert.deepEqual(activity, [5], "the redrawn open cards load their logs again");
  context.onCourseCardViewChange(5, { sort: "status" });
  assert.equal(panel.innerHTML, "[第0堂][第8堂][第7堂][第4堂]");
});

test("the saved choice applies to another Class too", () => {
  const storage = memoryStorage({ [KEY]: JSON.stringify({ sort: "oldest" }) });
  const { context, panel } = loadRender({ storage });
  context.teacherClasses.push({ id: 6, ...ACTIVE });
  context.renderCourseCards(6, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第4堂][第0堂][第7堂][第8堂]");
});

// ---------- The select shows for an ended Class ----------

function loadDetailPanel(course) {
  const detail = { innerHTML: "" };
  const context = {
    localStorage: memoryStorage({ [KEY]: JSON.stringify({ sort: "oldest" }) }),
    getSelectedCourse: () => course,
    document: { getElementById: (id) => (id === "courseDetail" ? detail : id === "courseAction" ? {} : null) },
    renderStatusTag: () => "",
    endCourseButtonHtml: () => "",
    reopenCourseButtonHtml: () => "",
    defaultDatetimeLocalValue: () => "2026-12-15T18:00",
    defaultSessionEndValue: () => "2026-12-15T20:00",
    loadClassSessions: async () => {},
    showSessionError: () => {},
  };
  load(["escapeHtml", ...VIEW_FUNCTIONS, "courseCardViewHtml", "renderCourseDetailPanel"], context);
  context.renderCourseDetailPanel();
  return detail.innerHTML;
}

test("the 排序 select sits below the 新增課堂 form and above the cards", () => {
  const html = loadDetailPanel({ id: 5, name: "Demo", member_count: 0, ...ACTIVE });
  const form = html.indexOf("新增課堂</button>");
  const select = html.indexOf('aria-label="排序"');
  const cards = html.indexOf('id="sessions-panel"');
  assert.ok(form >= 0 && form < select && select < cards, html);
  assert.match(html, /<option value="oldest" selected>/);
});

test("the 排序 select still shows once the Class has ended (no 新增課堂 form)", () => {
  const html = loadDetailPanel({ id: 5, name: "Demo", member_count: 0, ...ENDED });
  assert.ok(!html.includes("新增課堂</button>"));
  assert.ok(html.indexOf('aria-label="排序"') >= 0 && html.indexOf('aria-label="排序"') < html.indexOf('id="sessions-panel"'));
});
