// The Class Session cards under 新增課堂 sort by status by default (VC-273, spec VC-270):
// 進行中 (oldest start first), then 未開始 (oldest start first), then 已結束 (newest start first).
// The status is the one on the card's tag (sessionStatusAt, ADR 0101 / 0103 / 0104).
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
const VIEW_FUNCTIONS = ["COURSE_CARD_STATUSES", "COURSE_CARD_FILTERS", "COURSE_CARD_SORTS", "COURSE_CARD_VIEW_STORAGE_KEY", "courseCardViewStore", "normalizeCourseCardView", "readCourseCardView"];

function load(names, context = {}) {
  vm.createContext(context);
  vm.runInContext([...new Set(names)].map((name) => extractNamed(portalHtml, name)).join("\n"), context);
  return context;
}

// A fixed "now": the day of the screenshot in VC-270.
const NOW = Date.parse("2026-12-15T10:00:00Z");
const ACTIVE = { status: "active", ends_at: null };
const ENDED = { status: "ended", ends_at: null };
// Status still active, but the Class end date has passed (ADR 0103).
const PAST_END_DATE = { status: "active", ends_at: "2026-12-14T00:00:00Z" };

function sitting(id, name, start, hours = 2) {
  const startAt = Date.parse(start);
  return {
    id,
    name,
    session_at: start,
    expires_at: new Date(startAt + hours * 3600 * 1000).toISOString(),
    created_at: "2026-09-01T00:00:00Z",
  };
}

function names(sessions) {
  return Array.from(sessions, (session) => session.name);
}

function sortedNames(sessions, options = {}) {
  const { sortCourseCardSessions } = load(SORT_FUNCTIONS);
  return names(sortCourseCardSessions(sessions, { course: ACTIVE, now: NOW, ...options }));
}

// The list in VC-270's background, in the server's order (start time, newest first).
// 第0堂 started on 11/14 and is still open; 第8堂 starts tomorrow.
const lesson8 = sitting(109, "第8堂", "2026-12-16T09:00:00Z");
const lesson7 = sitting(108, "第7堂", "2026-12-09T09:00:00Z");
const lesson6 = sitting(107, "第6堂", "2026-12-02T09:00:00Z");
const lesson5 = sitting(106, "第5堂", "2026-11-25T09:00:00Z");
const lesson0 = sitting(110, "第0堂", "2026-11-14T09:00:00Z", 24 * 60);
const lesson4 = sitting(105, "第4堂", "2026-11-11T09:00:00Z");
const lesson3 = sitting(104, "第3堂", "2026-11-04T09:00:00Z");
const SERVER_ORDER = [lesson8, lesson7, lesson6, lesson5, lesson0, lesson4, lesson3];

test("the example in VC-270: 進行中 第0堂 first, then 未開始 第8堂, then the ended ones", () => {
  assert.deepEqual(sortedNames(SERVER_ORDER), ["第0堂", "第8堂", "第7堂", "第6堂", "第5堂", "第4堂", "第3堂"]);
});

test("the default sort is by status", () => {
  const { sortCourseCardSessions } = load(SORT_FUNCTIONS);
  assert.deepEqual(
    names(sortCourseCardSessions(SERVER_ORDER, { course: ACTIVE, now: NOW })),
    names(sortCourseCardSessions(SERVER_ORDER, { course: ACTIVE, now: NOW, sort: "status" })),
  );
});

test("an unknown sort choice falls back to the sort by status", () => {
  assert.deepEqual(sortedNames(SERVER_ORDER, { sort: "nonsense" }), sortedNames(SERVER_ORDER));
});

test("in progress sittings: the one that started first is on top", () => {
  const early = sitting(1, "early", "2026-12-15T08:00:00Z", 4);
  const late = sitting(2, "late", "2026-12-15T09:30:00Z", 4);
  assert.deepEqual(sortedNames([late, early]), ["early", "late"]);
});

test("upcoming sittings: the one that starts soonest is on top", () => {
  const soon = sitting(1, "soon", "2026-12-16T09:00:00Z");
  const later = sitting(2, "later", "2026-12-23T09:00:00Z");
  assert.deepEqual(sortedNames([later, soon]), ["soon", "later"]);
});

test("ended sittings: the most recent one is on top", () => {
  const recent = sitting(1, "recent", "2026-12-08T09:00:00Z");
  const old = sitting(2, "old", "2026-12-01T09:00:00Z");
  assert.deepEqual(sortedNames([old, recent]), ["recent", "old"]);
});

test("the same start time: the larger id is on top, in every group and every sort", () => {
  const at = { live: "2026-12-15T09:00:00Z", upcoming: "2026-12-16T09:00:00Z", ended: "2026-12-08T09:00:00Z" };
  for (const [group, start] of Object.entries(at)) {
    const small = sitting(1, `${group}-1`, start);
    const big = sitting(2, `${group}-2`, start);
    for (const sort of ["status", "newest", "oldest"]) {
      assert.deepEqual(sortedNames([small, big], { sort }), [`${group}-2`, `${group}-1`], `${group} / ${sort}`);
      assert.deepEqual(sortedNames([big, small], { sort }), [`${group}-2`, `${group}-1`], `${group} / ${sort}`);
    }
  }
});

test("a sitting without session_at starts at its created_at", () => {
  const { courseCardStartAt } = load(SORT_FUNCTIONS);
  const unscheduled = { id: 3, session_at: null, created_at: "2026-12-05T09:00:00Z" };
  assert.equal(courseCardStartAt(unscheduled), Date.parse("2026-12-05T09:00:00Z"));
  // It is ended (it has no session_at), so it sits among the ended ones by its created_at.
  const ended1 = sitting(1, "12/08", "2026-12-08T09:00:00Z");
  const ended2 = sitting(2, "12/01", "2026-12-01T09:00:00Z");
  assert.deepEqual(sortedNames([ended2, { ...unscheduled, name: "unscheduled" }, ended1]), ["12/08", "unscheduled", "12/01"]);
});

test("once the Class has ended, every sitting is ended and sorts newest first", () => {
  assert.deepEqual(sortedNames(SERVER_ORDER, { course: ENDED }), ["第8堂", "第7堂", "第6堂", "第5堂", "第0堂", "第4堂", "第3堂"]);
});

test("once the Class end date has passed, every sitting is ended too (ADR 0103)", () => {
  assert.deepEqual(sortedNames(SERVER_ORDER, { course: PAST_END_DATE }), ["第8堂", "第7堂", "第6堂", "第5堂", "第0堂", "第4堂", "第3堂"]);
});

test("the sort order agrees with the status on each card's tag", () => {
  const { sortCourseCardSessions, sessionStatusAt } = load(SORT_FUNCTIONS);
  const rank = { in_progress: 0, upcoming: 1, ended: 2 };
  const ranks = Array.from(sortCourseCardSessions(SERVER_ORDER, { course: ACTIVE, now: NOW }), (s) => rank[sessionStatusAt(s, ACTIVE, NOW)]);
  assert.deepEqual(ranks, [...ranks].sort((a, b) => a - b));
});

test("newest and oldest sort by start time only, without status groups", () => {
  assert.deepEqual(sortedNames(SERVER_ORDER, { sort: "newest" }), ["第8堂", "第7堂", "第6堂", "第5堂", "第0堂", "第4堂", "第3堂"]);
  assert.deepEqual(sortedNames(SERVER_ORDER, { sort: "oldest" }), ["第3堂", "第4堂", "第0堂", "第5堂", "第6堂", "第7堂", "第8堂"]);
});

test("the sort does not change the input list", () => {
  const input = [...SERVER_ORDER];
  sortedNames(input);
  assert.deepEqual(names(input), names(SERVER_ORDER));
});

test("no sittings, or a missing list, gives an empty list", () => {
  assert.deepEqual(sortedNames([]), []);
  assert.deepEqual(sortedNames(null), []);
});

test("25 sittings: in progress, then upcoming, then ended, each group in its own direction", () => {
  // Weekly sittings, 20 before now and 4 after; one more started an hour ago and is still open.
  const sessions = [];
  for (let week = -20; week <= 4; week += 1) {
    if (week === 0) continue;
    const start = new Date(NOW + week * 7 * 86400 * 1000).toISOString();
    sessions.push(sitting(100 + week, `w${week}`, start));
  }
  sessions.push(sitting(200, "live", new Date(NOW - 3600 * 1000).toISOString()));
  // Server order: newest start first.
  sessions.sort((a, b) => Date.parse(b.session_at) - Date.parse(a.session_at));
  assert.equal(sessions.length, 25);
  const expected = ["live", "w1", "w2", "w3", "w4"];
  for (let week = -1; week >= -20; week -= 1) expected.push(`w${week}`);
  assert.deepEqual(sortedNames(sessions), expected);
});

// ---------- Wiring: the card list sorts on a full redraw, the timer does not move cards ----------

function cardPanel() {
  return { innerHTML: "" };
}

function loadRender({ course = ACTIVE, now = NOW } = {}) {
  const panel = cardPanel();
  const RealDate = Date;
  class FrozenDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) super(now);
      else super(...args);
    }
    static now() {
      return now;
    }
  }
  const context = {
    Date: FrozenDate,
    window: {},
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
  };
  load([...SORT_FUNCTIONS, "COURSE_CARD_FILTERS", "filterCourseCardSessions", "countCourseCardStatuses", ...VIEW_FUNCTIONS, "renderCourseCards"], context);
  return { context, panel };
}

test("a full redraw of the card list draws the cards sorted by status", () => {
  const { context, panel } = loadRender();
  context.renderCourseCards(5, SERVER_ORDER);
  assert.equal(panel.innerHTML, "[第0堂][第8堂][第7堂][第6堂][第5堂][第4堂][第3堂]");
  assert.deepEqual(names(context.courseCardSessions[5]), ["第0堂", "第8堂", "第7堂", "第6堂", "第5堂", "第4堂", "第3堂"]);
});

test("the timer swaps a stale status tag but does not move the cards", () => {
  const { context } = loadRender();
  context.renderCourseCards(5, SERVER_ORDER);
  const before = names(context.courseCardSessions[5]);
  // A day later 第8堂 is in progress and would sort first on a full redraw.
  const later = NOW + 86400 * 1000;
  const swapped = [];
  const tags = {};
  const refresh = load([...STATUS_FUNCTIONS, "refreshCourseCardStatusTags"], {
    courseCardSessions: context.courseCardSessions,
    document: {
      querySelector: (selector) => {
        const id = Number(selector.match(/course-card-(\d+)/)[1]);
        tags[id] = tags[id] || {
          textContent: "",
          set outerHTML(html) {
            swapped.push(id);
          },
        };
        return tags[id];
      },
    },
    sessionStatusCell: (classId, session) => `<span>${session.id}</span>`,
    Date: { now: () => later, parse: Date.parse },
  });
  refresh.refreshCourseCardStatusTags(5, { id: 5, ...ACTIVE });
  assert.ok(swapped.length > 0, "the timer swapped the tags");
  assert.deepEqual(names(context.courseCardSessions[5]), before);
});
