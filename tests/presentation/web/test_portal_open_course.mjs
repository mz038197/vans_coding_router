// 系統管理 and the model settings page lead to the right teacher and Class in 我的課程 (VC-707, ADR 0125).
import assert from "node:assert/strict";
import { test } from "node:test";

import { httpError, openPortal } from "./portal_page.mjs";

const ADMIN = 1;
const WANG = 2;
const CHEN = 3;
const PEOPLE = {
  [ADMIN]: { name: "Vans", email: "vans@example.com", standing: { admin: true, teacher: true } },
  [WANG]: { name: "王小明", email: "wang@example.com", standing: { admin: false, teacher: true } },
  [CHEN]: { name: "陳老師", email: "chen@example.com", standing: { admin: false, teacher: true } },
};
const COURSES = [
  [10, ADMIN, "管理員的課", "active"],
  [11, ADMIN, "管理員的舊課", "ended"],
  [20, WANG, "王的 AI 課", "active"],
  [21, WANG, "王的 Python 課", "active"],
  [22, WANG, "王的舊課", "ended"],
  [30, CHEN, "陳的課", "active"],
].map(([id, teacher_id, name, status]) => ({
  id, teacher_id, name, status, member_count: 1, teacher_name: PEOPLE[teacher_id].name, teacher_email: PEOPLE[teacher_id].email,
}));

// The Class Session of Class 21 is 210. `failures` is path -> message.
function makeServer({ me = ADMIN } = {}) {
  const failures = {};
  const owned = (id) => COURSES.filter((item) => item.teacher_id === id);
  const sessionOf = (classId) => ({
    id: classId * 10, class_id: classId, name: `課堂${classId}`, status: "active", invite_code: `C${classId}`,
    session_at: "2026-01-01T01:00:00Z", expires_at: "2099-01-01T01:00:00Z", session_chat_language_models: [], classroom_model_choice: "picked",
  });
  function respond(method, path) {
    if (failures[path]) throw httpError(500, failures[path]);
    if (path === "/auth/me") return { id: me, ...PEOPLE[me], roles: ["teacher"], keys: [], classes: owned(me) };
    if (path.startsWith("/admin/") && me !== ADMIN) throw httpError(403, "forbidden");
    if (path === "/admin/teachers") return { items: Object.entries(PEOPLE).map(([id, item]) => ({ id: Number(id), name: item.name, email: item.email })) };
    if (path === "/admin/classes") return { items: COURSES };
    if (path.startsWith("/admin/")) return { items: [] };
    if (path.includes("resource-types")) return [];
    if (path === "/teacher/upstream-model-catalog/full") return { models: [], unread_providers: [] };
    if (path === "/teacher/router-model-template") return [];
    const list = path.match(/^\/teacher\/classes(?:\?teacher_id=(\d+))?$/);
    if (list) return { items: owned(Number(list[1] ?? me)) };
    const sessions = path.match(/^\/teacher\/classes\/(\d+)\/sessions(\/\d+)?$/);
    if (sessions) return sessions[2] ? sessionOf(Number(sessions[1])) : { items: [sessionOf(Number(sessions[1]))] };
    return { items: [] };
  }
  return { failures, respond };
}

async function open({ me, search } = {}) {
  const server = makeServer({ me });
  const page = await openPortal({ respond: server.respond, search });
  return { server, page };
}

async function openAdminTable() {
  const opened = await open();
  await opened.page.press("系統管理");
  await opened.page.press("載入系統管理資料");
  return opened;
}

const buttonIn = (node, text) => node.elements().find((item) => item.tag === "button" && item.textContent.trim() === text);

// Press 課堂 in the row of this Class in the course table.
async function pressSessions(page, courseName) {
  const row = page.element("admin").elements().find((node) => node.tag === "tr" && node.textContent.includes(courseName));
  await page.pressNode(buttonIn(row, "課堂"));
}

const leaveModelSettings = (page) => page.pressNode(buttonIn(page.element("modelSettingsPage"), "取消"));

const shownCourse = (page) => [page.selected("teacherSelect"), page.selected("courseSelect").split(" · ")[0]];

/* ---------- From the course table of 系統管理 ---------- */

test("課堂 opens the Class of another teacher in 我的課程, with the cards", async () => {
  const { page } = await openAdminTable();
  await pressSessions(page, "王的 Python 課");
  assert.equal(page.isShown("adminTab"), false);
  assert.deepEqual(shownCourse(page), ["王小明", "王的 Python 課"]);
  assert.equal(page.text("teacherPickerViewing"), "正在看：王小明 的課程");
  assert.match(page.text("courseDetail"), /王的 Python 課.*課堂21/);
  assert.match(page.text("sessions-panel"), /安裝清單/);
});

test("課堂 of the admin's own Class goes back from another teacher to the admin", async () => {
  const { page } = await openAdminTable();
  await pressSessions(page, "陳的課");
  await page.press("系統管理");
  await pressSessions(page, "管理員的課");
  assert.deepEqual(shownCourse(page), ["我自己", "管理員的課"]);
});

test("the search text and the status filter do not hide the Class", async () => {
  const { page } = await openAdminTable();
  page.type("courseSearch", "AI");
  await pressSessions(page, "王的舊課");
  assert.deepEqual(shownCourse(page), ["王小明", "王的舊課"]);
  assert.match(page.text("courseDetail"), /此課程已結束.*課堂22/);

  await page.choose("courseStatusFilter", "ended");
  await page.press("系統管理");
  await pressSessions(page, "王的 AI 課");
  assert.deepEqual(shownCourse(page), ["王小明", "王的 AI 課"]);
});

test("a status filter that shows the Class does not change", async () => {
  const { page } = await openAdminTable();
  await pressSessions(page, "陳的課");
  assert.equal(page.element("courseStatusFilter").value, "active");
});

test("再試一次 after a failed load still opens the Class", async () => {
  const { server, page } = await openAdminTable();
  server.failures[`/teacher/classes?teacher_id=${WANG}`] = "伺服器錯誤";
  await pressSessions(page, "王的舊課");
  assert.match(page.text("courseDetail"), /課程載入失敗：伺服器錯誤/);
  delete server.failures[`/teacher/classes?teacher_id=${WANG}`];
  await page.press("再試一次");
  assert.deepEqual(shownCourse(page), ["王小明", "王的舊課"]);
});

test("a teacher that the admin chooses after a failed load opens as usual", async () => {
  const { server, page } = await openAdminTable();
  server.failures[`/teacher/classes?teacher_id=${WANG}`] = "伺服器錯誤";
  await pressSessions(page, "王的舊課");
  await page.choose("teacherSelect", CHEN);
  delete server.failures[`/teacher/classes?teacher_id=${WANG}`];
  await page.choose("teacherSelect", WANG);
  assert.deepEqual(shownCourse(page), ["王小明", "王的 AI 課"]);
  assert.equal(page.element("courseStatusFilter").value, "active");
});

/* ---------- The model settings page ---------- */

test("the model settings page names the other teacher, and goes back to the teacher and the Class", async () => {
  const { page } = await openAdminTable();
  await pressSessions(page, "王的 Python 課");
  await page.press("模型設定");
  assert.equal(page.search(), "?model_settings=21/210");
  assert.match(page.text("modelSettingsPage"), /王的 Python 課｜老師：王小明｜課堂21/);
  await leaveModelSettings(page);
  assert.equal(page.isShown("modelSettingsPage"), false);
  assert.deepEqual(shownCourse(page), ["王小明", "王的 Python 課"]);
  assert.match(page.text("sessions-panel"), /課堂21/);
});

test("the address of a Class Session of another teacher: the name, and then the teacher and the Class", async () => {
  for (const [target, course] of [["21/210", "王的 Python 課"], ["22/220", "王的舊課"]]) {
    const { page } = await open({ search: `?model_settings=${target}` });
    assert.match(page.text("modelSettingsPage"), new RegExp(`${course}｜老師：王小明｜課堂`));
    await leaveModelSettings(page);
    assert.equal(page.isShown("classTab"), true);
    assert.deepEqual(shownCourse(page), ["王小明", course]);
    assert.equal(page.search(), "");
  }
});

test("the address of the admin's own Class Session has no teacher name, and goes back to the Class", async () => {
  const { page } = await open({ search: "?model_settings=11/110" });
  assert.match(page.text("modelSettingsPage"), /管理員的舊課｜課堂11/);
  await leaveModelSettings(page);
  assert.deepEqual(shownCourse(page), ["我自己", "管理員的舊課"]);
});

test("the model settings page still opens when the owner cannot be read", async () => {
  const server = makeServer();
  server.failures["/admin/classes"] = "伺服器錯誤";
  const page = await openPortal({ respond: server.respond, search: "?model_settings=21/210" });
  assert.match(page.text("modelSettingsPage"), /課堂21/);
  assert.equal(page.isShown("loginShell"), false);
});

test("a teacher sees no change: no teacher name, no admin request, and the same way back", async () => {
  const { page } = await open({ me: WANG, search: "?model_settings=21/210" });
  assert.match(page.text("modelSettingsPage"), /王的 Python 課｜課堂21/);
  assert.doesNotMatch(page.text("modelSettingsPage"), /老師：/);
  await leaveModelSettings(page);
  assert.equal(page.isShown("teacherPicker"), false);
  assert.equal(page.selected("courseSelect"), "王的 Python 課 · 1 位");
  assert.deepEqual(page.requests.filter(({ path }) => path.startsWith("/admin/") || path.includes("teacher_id")), []);
});

test("預設模型設定 is the admin's own, and goes back to the tab that opened it", async () => {
  const { page } = await openAdminTable();
  await pressSessions(page, "陳的課");
  await page.press("個人 API Key");
  await page.press("預設模型設定");
  assert.doesNotMatch(page.text("modelSettingsPage"), /陳老師/);
  await leaveModelSettings(page);
  assert.equal(page.isShown("keyTab"), true);
  assert.deepEqual(page.requests.filter(({ path }) => /router-model-template\?/.test(path)), []);
});

/* ---------- The default Class of WebMCP on the model settings page ---------- */

const workingContext = (page) => ({ ...page.tools.get("get_portal_working_context").execute().working_context });

// The Class that gets a new Class Session when the call names no Class.
async function classOfNewSession(page) {
  await page.tools.get("create_class_session").execute({ name: "新的一堂", session_at: "2026-01-01T01:00:00Z", expires_at: "2026-01-01T02:00:00Z" });
  const { path } = page.requests.filter(({ method }) => method === "POST").at(-1);
  return Number(path.match(/^\/teacher\/classes\/(\d+)\/sessions$/)[1]);
}

for (const [name, classId, className] of [
  ["another teacher's Class", 21, "王的 Python 課"],
  ["another teacher's ended Class", 22, "王的舊課"],
  ["the admin's own Class", 10, "管理員的課"],
  ["the admin's own ended Class", 11, "管理員的舊課"],
]) {
  test(`WebMCP uses the Class of the model settings page that the address opens, and after the return: ${name}`, async () => {
    const { page } = await open({ search: `?model_settings=${classId}/${classId * 10}` });
    assert.deepEqual(workingContext(page), { class_id: classId, class_name: className });
    assert.equal(await classOfNewSession(page), classId);
    await leaveModelSettings(page);
    assert.deepEqual(workingContext(page), { class_id: classId, class_name: className });
    assert.equal(await classOfNewSession(page), classId);
  });
}

test("WebMCP uses the Class of the model settings page that a button opens, and after the return the Class on the page", async () => {
  const { page } = await openAdminTable();
  await pressSessions(page, "王的 Python 課");
  await page.press("模型設定");
  assert.equal(workingContext(page).class_id, 21);
  assert.equal(await classOfNewSession(page), 21);
  await leaveModelSettings(page);
  assert.equal(workingContext(page).class_id, 21);
  await page.choose("courseSelect", 20);
  assert.equal(workingContext(page).class_id, 20);
});

test("WebMCP uses the Class of the model settings page also when its owner cannot be read", async () => {
  const server = makeServer();
  server.failures["/admin/classes"] = "伺服器錯誤";
  const page = await openPortal({ respond: server.respond, search: "?model_settings=21/210" });
  assert.deepEqual(workingContext(page), { class_id: 21, class_name: null });
});

test("預設模型設定 has no Class: WebMCP keeps the Class of 我的課程", async () => {
  const { page } = await openAdminTable();
  await pressSessions(page, "管理員的舊課");
  await page.press("預設模型設定");
  assert.equal(workingContext(page).class_id, 11);
});

/* ---------- A late answer for the owner of the Class in the address ---------- */

for (const [name, chosen] of [["陳老師", [CHEN]], ["我自己", [CHEN, ADMIN]]]) {
  test(`the teacher that the admin chose stays when the owner of the Class in the address comes late: ${name}`, async () => {
    const server = makeServer();
    let release;
    const late = new Promise((done) => { release = done; });
    const page = await openPortal({
      search: "?model_settings=21/210",
      async respond(method, path) {
        if (path === "/admin/classes") await late;
        return server.respond(method, path);
      },
    });
    await page.press("我的課程");
    for (const id of chosen) await page.choose("teacherSelect", id);
    release();
    await page.settle();
    assert.equal(page.selected("teacherSelect"), name);
    assert.match(page.text("modelSettingsPage"), /課堂21/);
    await leaveModelSettings(page);
    assert.equal(page.selected("teacherSelect"), name);
  });
}
