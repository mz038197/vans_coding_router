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
  const brace = source.indexOf("{", start);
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

function loadEndCourse({ userId, roles, classes = [], confirmAnswer = true }) {
  const calls = { confirm: [], api: [], refresh: 0 };
  const context = {
    currentUserId: userId,
    currentRoles: roles,
    teacherClasses: classes,
    window: {
      confirm(message) {
        calls.confirm.push(message);
        return confirmAnswer;
      },
    },
    async api(url, options) {
      calls.api.push({ url, options });
      return {};
    },
    async refresh() {
      calls.refresh += 1;
    },
  };
  vm.createContext(context);
  for (const name of ["endCourseButtonHtml", "endCourse"]) {
    vm.runInContext(extractNamedFunction(portalHtml, name), context);
  }
  return { context, calls };
}

const ownCourse = { id: 7, name: "AI 入門", status: "active", teacher_id: 1 };

test("the course owner sees 結束課程", () => {
  const { context } = loadEndCourse({ userId: 1, roles: ["teacher"] });
  assert.match(context.endCourseButtonHtml(ownCourse), /結束課程/);
});

test("an admin sees 結束課程", () => {
  const { context } = loadEndCourse({ userId: 99, roles: ["admin"] });
  assert.match(context.endCourseButtonHtml(ownCourse), /結束課程/);
});

test("another teacher does not see 結束課程", () => {
  const { context } = loadEndCourse({ userId: 2, roles: ["teacher"] });
  assert.equal(context.endCourseButtonHtml(ownCourse), "");
});

test("an ended course shows no 結束課程", () => {
  const { context } = loadEndCourse({ userId: 1, roles: ["teacher"] });
  assert.equal(context.endCourseButtonHtml({ ...ownCourse, status: "ended" }), "");
});

test("declining the confirm sends nothing", async () => {
  const { context, calls } = loadEndCourse({
    userId: 1,
    roles: ["teacher"],
    classes: [ownCourse],
    confirmAnswer: false,
  });
  await context.endCourse(7);
  assert.equal(calls.confirm.length, 1);
  assert.match(calls.confirm[0], /結束後學生無法再用邀請碼加入，只有管理員能重新開啟/);
  assert.deepEqual(calls.api, []);
});

test("the owner's confirmed end goes to the teacher endpoint", async () => {
  const { context, calls } = loadEndCourse({
    userId: 1,
    roles: ["teacher"],
    classes: [ownCourse],
  });
  await context.endCourse(7);
  assert.equal(calls.api.length, 1);
  assert.equal(calls.api[0].url, "/teacher/classes/7");
  assert.equal(calls.api[0].options.method, "PATCH");
  assert.deepEqual(JSON.parse(calls.api[0].options.body), { status: "ended" });
  assert.equal(calls.refresh, 1);
});

test("an admin ending someone else's course goes to the admin endpoint", async () => {
  const { context, calls } = loadEndCourse({
    userId: 99,
    roles: ["admin"],
    classes: [ownCourse],
  });
  await context.endCourse(7);
  assert.equal(calls.api[0].url, "/admin/classes/7");
});

// The course toolbar of 我的課程 as the admin sees it, over a server that keeps the course state.
function loadReopenCourse({ courses, selected, filter, confirmAnswer = true, failure = null }) {
  const server = courses.map((course) => ({ ...course }));
  const seen = { confirm: [], alert: [], api: [] };
  const elements = {
    courseStatusFilter: { value: filter },
    courseSearch: { value: "" },
    courseSelect: { value: String(selected), innerHTML: "" },
    courseDetail: { innerHTML: "" },
    courseCardView: {},
  };
  const context = {
    currentUserId: 99,
    currentRoles: ["admin"],
    teacherClasses: courses,
    selectedCourseId: String(selected),
    courseToOpen: null,
    chosenTeacherId: null,
    window: {
      confirm(message) {
        seen.confirm.push(message);
        return confirmAnswer;
      },
    },
    alert: (message) => seen.alert.push(message),
    document: { getElementById: (id) => elements[id] },
    async api(url, options) {
      seen.api.push({ url, method: options.method, body: JSON.parse(options.body) });
      if (failure) throw new Error(failure);
      const course = server.find((item) => url === `/admin/classes/${item.id}`);
      Object.assign(course, JSON.parse(options.body));
      return course;
    },
    async refresh() {
      context.teacherClasses = server.map((course) => ({ ...course }));
      context.syncCourseSelect();
    },
    escapeHtml: String,
    renderStatusTag: (_kind, status) => `[${status}]`,
    defaultDatetimeLocalValue: () => "",
    defaultSessionEndValue: () => "",
    courseCardViewHtml: () => "",
    readCourseCardView: () => "",
    loadClassSessions: async () => {},
  };
  vm.createContext(context);
  for (const name of [
    "filterCourses",
    "syncCourseSelect",
    "hiddenCoursesHtml",
    "otherChosenTeacher",
    "getSelectedCourse",
    "renderCourseDetailPanel",
    "endCourseButtonHtml",
    "reopenCourseButtonHtml",
    "reopenCourse",
  ]) {
    vm.runInContext(extractNamedFunction(portalHtml, name), context);
  }
  context.renderCourseDetailPanel();
  return { context, seen, elements, server };
}

const endedCourse = { ...ownCourse, status: "ended", ends_at: "2026-12-31T00:00:00Z" };
const activeCourse = { id: 8, name: "Python 基礎", status: "active", teacher_id: 99 };

test("an admin sees 重新開啟 on an ended course, also on another teacher's", () => {
  for (const teacher_id of [1, 99]) {
    const { elements } = loadReopenCourse({
      courses: [{ ...endedCourse, teacher_id }],
      selected: 7,
      filter: "ended",
    });
    assert.match(elements.courseDetail.innerHTML, /onclick="reopenCourse\(7\)">重新開啟</);
  }
});

test("a course in progress shows no 重新開啟", () => {
  const { elements } = loadReopenCourse({ courses: [activeCourse], selected: 8, filter: "active" });
  assert.doesNotMatch(elements.courseDetail.innerHTML, /重新開啟/);
});

test("a teacher does not see 重新開啟 on their own ended course", () => {
  const { context, elements } = loadReopenCourse({
    courses: [endedCourse],
    selected: 7,
    filter: "ended",
  });
  context.currentUserId = 1;
  context.currentRoles = ["teacher"];
  context.renderCourseDetailPanel();
  assert.match(elements.courseDetail.innerHTML, /此課程已結束/);
  assert.doesNotMatch(elements.courseDetail.innerHTML, /重新開啟/);
});

test("declining 重新開啟 changes nothing", async () => {
  const { context, seen, elements } = loadReopenCourse({
    courses: [activeCourse, endedCourse],
    selected: 7,
    filter: "ended",
    confirmAnswer: false,
  });
  await context.reopenCourse(7);
  assert.equal(seen.confirm.length, 1);
  assert.match(seen.confirm[0], /AI 入門/);
  assert.deepEqual(seen.api, []);
  assert.equal(elements.courseStatusFilter.value, "ended");
});

for (const [filter, filterAfter] of [["ended", "active"], ["all", "all"]]) {
  test(`a reopened course stays selected and takes new sessions (filter ${filter})`, async () => {
    const { context, seen, elements } = loadReopenCourse({
      courses: [activeCourse, endedCourse],
      selected: 7,
      filter,
    });
    await context.reopenCourse(7);
    // Only the status goes to the server, so the end date stays.
    assert.deepEqual(seen.api, [
      { url: "/admin/classes/7", method: "PATCH", body: { status: "active" } },
    ]);
    assert.equal(elements.courseSelect.value, "7");
    assert.equal(elements.courseStatusFilter.value, filterAfter);
    assert.match(elements.courseDetail.innerHTML, /AI 入門[\s\S]*\[active\][\s\S]*新增課堂<\/button>/);
    assert.deepEqual(seen.alert, []);
  });
}

test("a failed 重新開啟 shows the error and keeps the course on the page", async () => {
  const { context, seen, elements } = loadReopenCourse({
    courses: [endedCourse],
    selected: 7,
    filter: "ended",
    failure: "需要管理員權限",
  });
  await context.reopenCourse(7);
  assert.deepEqual(seen.alert, ["需要管理員權限"]);
  assert.equal(elements.courseStatusFilter.value, "ended");
  assert.match(elements.courseDetail.innerHTML, /此課程已結束/);
});
