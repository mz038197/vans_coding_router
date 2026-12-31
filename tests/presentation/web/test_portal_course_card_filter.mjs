// The 狀態 filter above the Class Session cards, its counts, and the empty message
// (VC-275, spec VC-270). The filter is saved with the sort in one JSON object under
// vcr.courseCards.view, shared by every Class.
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

const STATUS_FUNCTIONS = ["classInProgressAt", "sessionInProgressAt", "sessionStatusAt"];
const SORT_FUNCTIONS = [...STATUS_FUNCTIONS, "COURSE_CARD_STATUSES", "courseCardStartAt", "sortCourseCardSessions"];
const FILTER_FUNCTIONS = [...STATUS_FUNCTIONS, "COURSE_CARD_STATUSES", "COURSE_CARD_FILTERS", "filterCourseCardSessions", "countCourseCardStatuses"];
const VIEW_FUNCTIONS = ["COURSE_CARD_STATUSES", "COURSE_CARD_FILTERS", "COURSE_CARD_SORTS", "COURSE_CARD_VIEW_STORAGE_KEY", "courseCardViewStore", "normalizeCourseCardView", "readCourseCardView", "writeCourseCardView"];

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
const NOW = Date.parse("2026-12-15T10:00:00Z");
const ACTIVE = { status: "active", ends_at: null };
const ENDED = { status: "ended", ends_at: null };
const PAST_END_DATE = { status: "active", ends_at: "2026-12-14T00:00:00Z" };

function sitting(id, name, start, hours = 2) {
  return {
    id,
    name,
    session_at: start,
    expires_at: new Date(Date.parse(start) + hours * 3600 * 1000).toISOString(),
    created_at: "2026-09-01T00:00:00Z",
  };
}

function names(sessions) {
  return Array.from(sessions, (session) => session.name);
}

// Server order (newest start first): 第8堂 未開始, 第7堂 已結束, 第0堂 進行中, 第4堂 已結束.
const SERVER_ORDER = [
  sitting(109, "第8堂", "2026-12-16T09:00:00Z"),
  sitting(108, "第7堂", "2026-12-09T09:00:00Z"),
  sitting(110, "第0堂", "2026-11-14T09:00:00Z", 24 * 60),
  sitting(105, "第4堂", "2026-11-11T09:00:00Z"),
];

// ---------- Filter and counts (pure) ----------

test("each status filter keeps only that status, and 全部 keeps all", () => {
  const { filterCourseCardSessions } = load(FILTER_FUNCTIONS);
  const run = (filter) => names(filterCourseCardSessions(SERVER_ORDER, { course: ACTIVE, now: NOW, filter }));
  assert.deepEqual(run("all"), ["第8堂", "第7堂", "第0堂", "第4堂"]);
  assert.deepEqual(run("in_progress"), ["第0堂"]);
  assert.deepEqual(run("upcoming"), ["第8堂"]);
  assert.deepEqual(run("ended"), ["第7堂", "第4堂"]);
});

test("the filter defaults to 全部, an unknown filter keeps all, and the input list is not changed", () => {
  const { filterCourseCardSessions } = load(FILTER_FUNCTIONS);
  const input = [...SERVER_ORDER];
  assert.equal(filterCourseCardSessions(input, { course: ACTIVE, now: NOW }).length, 4);
  assert.equal(filterCourseCardSessions(input, { course: ACTIVE, now: NOW, filter: "nonsense" }).length, 4);
  filterCourseCardSessions(input, { course: ACTIVE, now: NOW, filter: "ended" });
  assert.deepEqual(input, SERVER_ORDER);
  assert.deepEqual(Array.from(filterCourseCardSessions(null, { course: ACTIVE, now: NOW })), []);
});

test("the count of each status, and 全部 is the total", () => {
  const { countCourseCardStatuses } = load(FILTER_FUNCTIONS);
  assert.deepEqual(
    { ...countCourseCardStatuses(SERVER_ORDER, { course: ACTIVE, now: NOW }) },
    { all: 4, in_progress: 1, upcoming: 1, ended: 2 },
  );
  assert.deepEqual({ ...countCourseCardStatuses([], { course: ACTIVE, now: NOW }) }, { all: 0, in_progress: 0, upcoming: 0, ended: 0 });
});

test("once the Class has ended, or its end date has passed, every sitting counts and filters as 已結束", () => {
  const { filterCourseCardSessions, countCourseCardStatuses } = load(FILTER_FUNCTIONS);
  for (const course of [ENDED, PAST_END_DATE]) {
    assert.deepEqual({ ...countCourseCardStatuses(SERVER_ORDER, { course, now: NOW }) }, { all: 4, in_progress: 0, upcoming: 0, ended: 4 });
    assert.equal(filterCourseCardSessions(SERVER_ORDER, { course, now: NOW, filter: "in_progress" }).length, 0);
  }
});

test("the filter agrees with the status on each card's tag", () => {
  const { filterCourseCardSessions, sessionStatusAt } = load(FILTER_FUNCTIONS);
  for (const filter of ["in_progress", "upcoming", "ended"]) {
    for (const session of filterCourseCardSessions(SERVER_ORDER, { course: ACTIVE, now: NOW, filter })) {
      assert.equal(sessionStatusAt(session, ACTIVE, NOW), filter);
    }
  }
});

test("25 sittings: each filter on top of the sort by status keeps the right cards in the right order", () => {
  const { sortCourseCardSessions, filterCourseCardSessions, countCourseCardStatuses } = load([...SORT_FUNCTIONS, ...FILTER_FUNCTIONS]);
  const sessions = [];
  for (let week = -20; week <= 4; week += 1) {
    if (week === 0) continue;
    sessions.push(sitting(100 + week, `w${week}`, new Date(NOW + week * 7 * 86400 * 1000).toISOString()));
  }
  sessions.push(sitting(200, "live", new Date(NOW - 3600 * 1000).toISOString()));
  sessions.sort((a, b) => Date.parse(b.session_at) - Date.parse(a.session_at));
  assert.equal(sessions.length, 25);
  const view = (sort, filter) =>
    names(filterCourseCardSessions(sortCourseCardSessions(sessions, { course: ACTIVE, now: NOW, sort }), { course: ACTIVE, now: NOW, filter }));
  const ended = [];
  for (let week = -1; week >= -20; week -= 1) ended.push(`w${week}`);
  assert.deepEqual(view("status", "all"), ["live", "w1", "w2", "w3", "w4", ...ended]);
  assert.deepEqual(view("status", "in_progress"), ["live"]);
  assert.deepEqual(view("status", "upcoming"), ["w1", "w2", "w3", "w4"]);
  assert.deepEqual(view("status", "ended"), ended);
  assert.deepEqual(view("oldest", "ended"), [...ended].reverse());
  assert.deepEqual(view("newest", "upcoming"), ["w4", "w3", "w2", "w1"]);
  assert.deepEqual({ ...countCourseCardStatuses(sessions, { course: ACTIVE, now: NOW }) }, { all: 25, in_progress: 1, upcoming: 4, ended: 20 });
});

// ---------- Saved view ----------

test("nothing saved: the filter is 全部", () => {
  const { readCourseCardView } = load(VIEW_FUNCTIONS);
  assert.deepEqual({ ...readCourseCardView(memoryStorage()) }, { sort: "status", filter: "all" });
});

test("each filter is saved in the same object as the sort and reads back", () => {
  const { readCourseCardView, writeCourseCardView } = load(VIEW_FUNCTIONS);
  for (const filter of ["all", "in_progress", "upcoming", "ended"]) {
    const storage = memoryStorage();
    writeCourseCardView(storage, { sort: "oldest" });
    writeCourseCardView(storage, { filter });
    assert.deepEqual(Object.keys(storage.items), [KEY]);
    assert.deepEqual(JSON.parse(storage.items[KEY]), { sort: "oldest", filter });
    assert.deepEqual({ ...readCourseCardView(storage) }, { sort: "oldest", filter });
  }
});

test("a bad saved filter reads as 全部 and keeps the saved sort", () => {
  const { readCourseCardView } = load(VIEW_FUNCTIONS);
  for (const filter of ["nonsense", "", 3, null, ["ended"]]) {
    assert.deepEqual({ ...readCourseCardView(memoryStorage({ [KEY]: JSON.stringify({ sort: "newest", filter }) })) }, { sort: "newest", filter: "all" });
  }
  assert.equal(readCourseCardView(memoryStorage({ [KEY]: "{broken" })).filter, "all");
  assert.equal(readCourseCardView({ getItem: () => { throw new Error("SecurityError"); } }).filter, "all");
});

// ---------- The 狀態 select ----------

test("the 狀態 select has 全部 and the three statuses with their counts, and marks the saved one", () => {
  const { courseCardViewHtml } = load(["escapeHtml", ...VIEW_FUNCTIONS, "courseCardViewHtml"]);
  const html = courseCardViewHtml(5, { sort: "status", filter: "ended" }, { all: 4, in_progress: 1, upcoming: 1, ended: 2 });
  assert.match(html, /<select[^>]*aria-label="狀態"/);
  assert.match(html, /<select id="courseCardStatusFilter"[^>]*onchange="onCourseCardViewChange\(5, \{ filter: this\.value \}\)"/);
  assert.ok(html.indexOf('aria-label="排序"') < html.indexOf('aria-label="狀態"'), "狀態 is beside 排序, after it");
  const status = html.slice(html.indexOf('aria-label="狀態"'));
  const options = [...status.matchAll(/<option value="([^"]+)"( selected)?>([^<]+)<\/option>/g)].map((m) => [m[1], Boolean(m[2]), m[3]]);
  assert.deepEqual(options, [
    ["all", false, "全部 (4)"],
    ["in_progress", false, "進行中 (1)"],
    ["upcoming", false, "未開始 (1)"],
    ["ended", true, "已結束 (2)"],
  ]);
});

test("before the sittings load, the 狀態 options show no counts", () => {
  const { courseCardViewHtml } = load(["escapeHtml", ...VIEW_FUNCTIONS, "courseCardViewHtml"]);
  const html = courseCardViewHtml(5, { sort: "status", filter: "all" });
  assert.match(html, /<option value="all" selected>全部<\/option>/);
  assert.match(html, /<option value="in_progress">進行中<\/option>/);
});

// ---------- Wiring: the card list ----------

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

// realOpen: use the real courseCardDefaultOpenIds, with `saved` as the open ids in localStorage,
// and draw an open card as [name*].
function loadRender({ storage = memoryStorage(), course = ACTIVE, realOpen = false, saved = [] } = {}) {
  const panel = { innerHTML: "" };
  const viewBox = { innerHTML: "" };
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
    document: {
      getElementById: (id) => (id === "sessions-panel" ? panel : id === "courseCardView" ? viewBox : null),
    },
    readSavedCourseCards: () => saved,
    writeSavedCourseCards: () => {},
    applyCourseUsage: () => {},
    ensureCourseCardTimer: () => {},
    courseCardHtml: (classId, session, _course, open) => `[${session.name}${realOpen && open ? "*" : ""}]`,
    loadCourseActivity: async (classId) => {
      activity.push(classId);
    },
  };
  if (!realOpen) context.courseCardDefaultOpenIds = () => [];
  load(
    [
      "escapeHtml", ...SORT_FUNCTIONS, ...FILTER_FUNCTIONS, ...VIEW_FUNCTIONS, "courseCardViewHtml", "renderCourseCards", "onCourseCardViewChange",
      ...(realOpen ? ["courseCardDefaultOpenIds"] : []),
    ],
    context,
  );
  return { context, panel, viewBox, storage, activity };
}

test("a saved filter shows only the cards of that status, sorted, and only those cards are tracked", () => {
  const { context, panel } = loadRender({ storage: memoryStorage({ [KEY]: JSON.stringify({ sort: "status", filter: "ended" }) }) });
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第7堂][第4堂]");
  assert.deepEqual(names(context.courseCardSessions[5]), ["第7堂", "第4堂"]);
});

test("a full redraw writes the counts into the 狀態 select", () => {
  const { context, viewBox } = loadRender({ storage: memoryStorage({ [KEY]: JSON.stringify({ filter: "upcoming" }) }) });
  context.renderCourseCards(5, SERVER_ORDER);
  assert.match(viewBox.innerHTML, /<option value="all">全部 \(4\)<\/option>/);
  assert.match(viewBox.innerHTML, /<option value="upcoming" selected>未開始 \(1\)<\/option>/);
  assert.match(viewBox.innerHTML, /<option value="ended">已結束 \(2\)<\/option>/);
});

test("a filter with no cards shows 沒有符合的課堂", () => {
  const { context, panel } = loadRender({
    course: { status: "active", ends_at: null },
    storage: memoryStorage({ [KEY]: JSON.stringify({ filter: "in_progress" }) }),
  });
  context.renderCourseCards(5, [SERVER_ORDER[0], SERVER_ORDER[1]]);
  assert.match(panel.innerHTML, /沒有符合的課堂/);
  assert.ok(!panel.innerHTML.includes("尚無課堂"));
});

test("a Class with no sittings still shows 尚無課堂…, whatever the filter", () => {
  for (const filter of ["all", "ended"]) {
    const { context, panel } = loadRender({ storage: memoryStorage({ [KEY]: JSON.stringify({ filter }) }) });
    context.renderCourseCards(5, []);
    assert.match(panel.innerHTML, /尚無課堂/);
    assert.ok(!panel.innerHTML.includes("沒有符合的課堂"));
  }
});

test("a change of the 狀態 select saves the choice and redraws from every sitting of the Class", () => {
  const { context, panel, storage, activity } = loadRender();
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第0堂][第8堂][第7堂][第4堂]");
  context.onCourseCardViewChange(5, { filter: "ended" });
  assert.equal(JSON.parse(storage.items[KEY]).filter, "ended");
  assert.equal(panel.innerHTML, "[第7堂][第4堂]");
  context.onCourseCardViewChange(5, { filter: "upcoming" });
  assert.equal(panel.innerHTML, "[第8堂]");
  context.onCourseCardViewChange(5, { sort: "oldest" });
  assert.equal(panel.innerHTML, "[第8堂]", "a sort change keeps the filter");
  context.onCourseCardViewChange(5, { filter: "all" });
  assert.equal(panel.innerHTML, "[第4堂][第0堂][第7堂][第8堂]");
  assert.deepEqual(activity, [5, 5, 5, 5]);
});

test("the saved filter applies to another Class too", () => {
  const { context, panel } = loadRender({ storage: memoryStorage({ [KEY]: JSON.stringify({ filter: "ended" }) }) });
  context.teacherClasses.push({ id: 6, ...ACTIVE });
  context.renderCourseCards(6, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第7堂][第4堂]");
});

test("a new sitting that the filter hides: the filter goes back to 全部, is saved, and the new card shows", () => {
  const storage = memoryStorage({ [KEY]: JSON.stringify({ sort: "newest", filter: "ended" }) });
  const { context, panel, viewBox } = loadRender({ storage });
  const created = sitting(111, "第9堂", "2026-12-23T09:00:00Z");
  context.renderCourseCards(5, [created, ...SERVER_ORDER], { createdId: 111 });
  assert.deepEqual(JSON.parse(storage.items[KEY]), { sort: "newest", filter: "all" });
  assert.equal(panel.innerHTML, "[第9堂][第8堂][第7堂][第0堂][第4堂]");
  assert.match(viewBox.innerHTML, /<option value="all" selected>全部 \(5\)<\/option>/);
});

// ---------- Wiring: which cards open does not depend on the filter ----------

test("a live card that the saved filter hides at load is open when the teacher picks 全部", () => {
  const { context, panel } = loadRender({ realOpen: true, storage: memoryStorage({ [KEY]: JSON.stringify({ filter: "ended" }) }) });
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第7堂][第4堂]", "the ended cards are closed, like with 全部");
  context.onCourseCardViewChange(5, { filter: "all" });
  assert.equal(panel.innerHTML, "[第0堂*][第8堂][第7堂][第4堂]");
});

test("each saved filter gives the same open cards as 全部", () => {
  const openWith = (filter) => {
    const { context } = loadRender({ realOpen: true, storage: memoryStorage({ [KEY]: JSON.stringify({ filter }) }) });
    context.renderCourseCards(5, SERVER_ORDER);
    return [...context.courseCardOpen[5]].sort();
  };
  for (const filter of ["in_progress", "upcoming", "ended"]) assert.deepEqual(openWith(filter), openWith("all"), filter);
});

test("the saved open ids of the cards that the filter hides are kept", () => {
  const { context } = loadRender({ realOpen: true, saved: [109, 105], storage: memoryStorage({ [KEY]: JSON.stringify({ filter: "in_progress" }) }) });
  context.renderCourseCards(5, SERVER_ORDER);
  assert.deepEqual([...context.courseCardOpen[5]].sort(), [105, 109, 110]);
});

test("no sitting has started: the open card is the newest one from the server, whatever the sort and filter", () => {
  const later = [
    sitting(121, "第3堂", "2026-12-29T09:00:00Z"),
    sitting(120, "第2堂", "2026-12-22T09:00:00Z"),
    sitting(119, "第1堂", "2026-12-16T09:00:00Z"),
  ];
  for (const sort of ["status", "oldest", "newest"]) {
    for (const filter of ["all", "upcoming"]) {
      const { context } = loadRender({ realOpen: true, storage: memoryStorage({ [KEY]: JSON.stringify({ sort, filter }) }) });
      context.renderCourseCards(5, later);
      assert.deepEqual([...context.courseCardOpen[5]], [121], `${sort} ${filter}`);
    }
  }
});

// ---------- The 狀態 select in the Class detail panel ----------

function loadDetailPanel(course) {
  const detail = { innerHTML: "" };
  const context = {
    localStorage: memoryStorage({ [KEY]: JSON.stringify({ sort: "oldest", filter: "ended" }) }),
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

test("the 狀態 select sits in the view box above the cards, also once the Class has ended", () => {
  for (const course of [ACTIVE, ENDED]) {
    const html = loadDetailPanel({ id: 5, name: "Demo", member_count: 0, ...course });
    const box = html.indexOf('id="courseCardView"');
    const select = html.indexOf('aria-label="狀態"');
    const cards = html.indexOf('id="sessions-panel"');
    assert.ok(box >= 0 && box < select && select < cards, html);
    assert.match(html, /<option value="ended" selected>/);
  }
});
