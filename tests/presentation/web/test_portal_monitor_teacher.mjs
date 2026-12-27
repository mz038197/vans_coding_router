import assert from "node:assert/strict";
import { test } from "node:test";

import { httpError, openPortal } from "./portal_page.mjs";

const ADMIN = 1;
const WANG = 2;
const CHEN = 3;
const NEW = 4;

// 王 has two Classes. 陳 and the admin have one each. 新 has none.
const PEOPLE = {
  [ADMIN]: { name: "Vans", roles: ["admin", "teacher"], classes: [[10, "管理員的課"]] },
  [WANG]: { name: "王老師", roles: ["teacher"], classes: [[20, "王的 AI 課"], [21, "王的 Python 課"]] },
  [CHEN]: { name: "陳老師", roles: ["teacher"], classes: [[30, "陳的課"]] },
  [NEW]: { name: "新老師", roles: ["teacher"], classes: [] },
};

function makeServer(me) {
  const holds = [];
  const failures = {};  // start of a path -> message
  const classesOf = (id) => PEOPLE[id].classes.map(([classId, name]) => ({
    id: classId, name, teacher_id: id, teacher_name: PEOPLE[id].name, status: "active", member_count: 1,
  }));
  const answer = (path) => {
    if (path === "/auth/me") {
      const { name } = PEOPLE[me];
      const roles = server.roles ?? PEOPLE[me].roles;
      return { id: me, name, email: "me@example.com", roles, standing: { admin: roles.includes("admin"), teacher: true }, keys: [], classes: classesOf(me) };
    }
    if (path === "/admin/teachers") return { items: Object.entries(PEOPLE).map(([id, { name }]) => ({ id: Number(id), name, email: `t${id}@example.com` })) };
    if (path.includes("resource-types")) return [{ key: "text", label: "文字" }];
    const list = path.match(/^\/teacher\/classes(?:\?teacher_id=(\d+))?$/);
    if (list) return { items: classesOf(Number(list[1] ?? me)) };
    const [, classId, part, itemId] = path.match(/^\/teacher\/classes\/(\d+)\/([\w-]+)(?:\/(\d+))?/) || [];
    if (part === "sessions") {
      return { items: [{ id: classId * 10, class_id: Number(classId), name: `課堂${classId}`, status: "active", session_at: "2026-12-28T01:00:00Z", expires_at: "2026-12-28T09:00:00Z" }] };
    }
    if (part === "usage") {
      return { items: [{ user_id: 9, name: `用量${classId}`, email: "s@example.com", total_tokens: 4321, sessions: [{ session_id: classId * 10, total_tokens: 1234 }] }] };
    }
    if (part === "prompt-logs" && itemId) {
      return { id: Number(itemId), user_name: "學生甲", model: "m", status: "ok", created_at: "2026-12-28T01:00:00Z", messages: [{ role: "user", content: `完整問題${classId}` }, { role: "assistant", content: `完整回答${classId}` }] };
    }
    if (part === "prompt-logs") {
      return { items: [{ id: classId * 100, user_name: "學生甲", model: "m", status: "ok", message_preview: `問題${classId}`, created_at: "2026-12-28T01:00:00Z", api_endpoint: "/v1/chat/completions" }], limit: 10 };
    }
    return { items: [] };
  };
  const server = {
    failures,
    roles: null,  // new roles of the signed-in person
    // The next answer for a path that starts with this text waits until release().
    hold(start) {
      const held = { start };
      held.until = new Promise((release) => { held.release = release; });
      holds.push(held);
      return held;
    },
    async respond(method, path) {
      const failure = Object.keys(failures).find((start) => path.startsWith(start));
      const at = holds.findIndex(({ start }) => path.startsWith(start));
      if (at >= 0) await holds.splice(at, 1)[0].until;
      if (failure) throw httpError(500, failures[failure]);
      return answer(path);
    },
  };
  return server;
}

async function openMonitor(me = ADMIN) {
  const server = makeServer(me);
  const page = await openPortal({ respond: server.respond });
  await page.press("Prompt 監控");
  return { server, page };
}

const lastRequest = (page, part) => page.requests.filter(({ path }) => path.includes(part)).at(-1)?.path;

test("an admin sees the teacher list and starts with their own Class", async () => {
  const { page } = await openMonitor();
  assert.equal(page.selected("teacherSelect"), "我自己");
  assert.equal(page.text("teacherPickerViewing"), "");
  assert.deepEqual(page.options("monitorClassId"), ["請選擇課程", "管理員的課"]);
  assert.match(page.text("logs"), /問題10/);
});

test("a teacher has no teacher list, and the page is as before", async () => {
  const { page } = await openMonitor(WANG);
  assert.equal(page.isShown("teacherPicker"), false);
  assert.deepEqual(page.options("monitorClassId"), ["請選擇課程", "王的 AI 課", "王的 Python 課"]);
  assert.equal(page.text("logs"), "");
  assert.equal(page.text("monitorCoursesNotice"), "");
  await page.choose("monitorClassId", 21);
  assert.match(page.text("logs"), /問題21/);
});

test("我的課程 and Prompt 監控 share the chosen teacher, in both directions", async () => {
  const { page } = await openMonitor();
  await page.choose("teacherSelect", CHEN);
  await page.press("我的課程");
  assert.equal(page.selected("teacherSelect"), "陳老師");
  assert.match(page.text("courseDetail"), /陳的課/);
  await page.choose("teacherSelect", WANG);
  await page.press("Prompt 監控");
  assert.equal(page.selected("teacherSelect"), "王老師");
  assert.deepEqual(page.options("monitorClassId"), ["請選擇課程", "王的 AI 課", "王的 Python 課"]);
});

test("another teacher: the row with the name sticks, and nothing of the earlier teacher stays", async () => {
  const { page } = await openMonitor();
  await page.press("用量");
  assert.match(page.text("logs"), /用量10/);
  await page.choose("teacherSelect", WANG);
  assert.equal(page.text("teacherPickerViewing"), "正在看：王老師 的課程");
  assert.equal(page.element("teacherPicker").classList.contains("is-other-teacher"), true);
  assert.deepEqual(page.options("monitorSessionId"), ["全部課堂"]);
  assert.equal(page.text("logs"), "");
  assert.equal(page.text("logsHint"), "");
});

test("the old logs leave the page before the Classes of the new teacher come", async () => {
  const { server, page } = await openMonitor();
  const late = server.hold(`/teacher/classes?teacher_id=${WANG}`);
  await page.choose("teacherSelect", WANG);
  assert.equal(page.text("logs"), "");
  assert.deepEqual(page.options("monitorClassId"), ["請選擇課程"]);
  assert.match(page.text("monitorCoursesNotice"), /載入中/);
  late.release();
  await page.settle();
  assert.equal(page.text("monitorCoursesNotice"), "");
});

test("the admin filters the logs, opens one, and sees the usage of a Class Session", async () => {
  const { page } = await openMonitor();
  await page.choose("teacherSelect", WANG);
  await page.choose("monitorClassId", 21);
  await page.choose("monitorSessionId", 210);
  page.type("monitorKeyword", "迴圈");
  await page.choose("monitorResourceType", "text");
  await page.press("查詢");
  assert.equal(lastRequest(page, "/prompt-logs"), `/teacher/classes/21/prompt-logs?session_id=210&resource_type=text&keyword=${encodeURIComponent("迴圈")}`);
  assert.match(page.text("logs"), /問題21/);

  await page.press("查看詳情");
  assert.match(page.text("promptDetailContent"), /完整問題21.*完整回答21/);
  await page.press("關閉");

  await page.press("用量");
  assert.match(page.text("logs"), /用量21.*1234/);
  assert.match(page.text("logsHint"), /課堂：課堂21/);
});

test("a person who is not an admin any more keeps nothing of the other teacher", async () => {
  const { server, page } = await openMonitor();
  await page.choose("teacherSelect", CHEN);
  assert.match(page.text("logs"), /問題30/);
  server.roles = ["teacher"];
  // 我的課程 and Prompt 監控 each ask for the Class Sessions.
  server.hold("/teacher/classes/10/sessions");
  server.hold("/teacher/classes/10/sessions");
  await page.refresh();
  assert.equal(page.isShown("teacherPicker"), false);
  assert.deepEqual(page.options("monitorClassId"), ["請選擇課程", "管理員的課"]);
  assert.equal(page.text("logs"), "");
});

// Each action of the page that asks the server, while the Class of the admin is chosen.
const LATE = [
  ["logs", "/teacher/classes/10/prompt-logs?", (page) => page.press("查詢")],
  ["usage", "/teacher/classes/10/usage", (page) => page.press("用量")],
  ["Class Sessions", "/teacher/classes/10/sessions", (page) => page.choose("monitorClassId", 10)],
  ["one log", "/teacher/classes/10/prompt-logs/1000", (page) => page.press("查看詳情")],
];
for (const [name, path, act] of LATE) {
  for (const failure of name === "one log" ? [null] : [null, "壞掉了"]) {
    for (const [next, logs, sessions] of [[CHEN, /問題30/, 2], [WANG, /^$/, 1]]) {
      test(`a late ${failure ? "error" : "answer"} for the ${name} of the earlier teacher is dropped (${PEOPLE[next].name})`, async () => {
        const { server, page } = await openMonitor();
        const late = server.hold(path);
        if (failure) server.failures[path] = failure;
        await act(page);
        await page.choose("teacherSelect", next);
        late.release();
        await page.settle();
        assert.match(page.text("logs"), logs);
        assert.doesNotMatch(page.text("logs"), /10|壞掉了|請先選擇/);
        assert.equal(page.options("monitorSessionId").length, sessions);
        assert.doesNotMatch(page.options("monitorSessionId").join(), /課堂10/);
        assert.equal(page.element("promptDetailModal").classList.contains("show"), false);
        assert.equal(page.element("promptDetailContent").textContent, "");
      });
    }
  }
}

test("of two Classes of one teacher, a late answer for the first does not replace the second", async () => {
  const { server, page } = await openMonitor();
  await page.choose("teacherSelect", WANG);
  const lateSessions = server.hold("/teacher/classes/20/sessions");
  await page.choose("monitorClassId", 20);
  await page.choose("monitorClassId", 21);
  lateSessions.release();
  await page.settle();
  assert.match(page.options("monitorSessionId").join(), /課堂21/);
  assert.match(page.text("logs"), /問題21/);
});

test("用量 after 查詢 stays when the logs are late", async () => {
  const { server, page } = await openMonitor();
  const late = server.hold("/teacher/classes/10/prompt-logs?");
  await page.press("查詢");
  await page.press("用量");
  late.release();
  await page.settle();
  assert.match(page.text("logs"), /用量10/);
});

test("a failed load of the usage shows the error", async () => {
  const { server, page } = await openMonitor();
  server.failures["/teacher/classes/10/usage"] = "壞掉了";
  await page.press("用量");
  assert.match(page.text("logs"), /壞掉了/);
});

test("a teacher with no Class, and a failed load of the Classes, each show a notice", async () => {
  const { server, page } = await openMonitor();
  await page.choose("teacherSelect", NEW);
  assert.equal(page.text("monitorCoursesNotice"), "新老師 還沒有課程。");
  const path = `/teacher/classes?teacher_id=${CHEN}`;
  server.failures[path] = "壞掉了";
  await page.choose("teacherSelect", CHEN);
  assert.match(page.text("monitorCoursesNotice"), /課程載入失敗：壞掉了/);
  delete server.failures[path];
  await page.press("再試一次");
  assert.equal(page.text("monitorCoursesNotice"), "");
  assert.match(page.text("logs"), /問題30/);
});

test("a status filter that hides every Class of another teacher: the notice has the name", async () => {
  const { page } = await openMonitor();
  await page.choose("monitorStatusFilter", "ended");
  assert.equal(page.text("monitorCoursesNotice"), "");
  await page.choose("teacherSelect", CHEN);
  assert.equal(page.text("monitorCoursesNotice"), "陳老師 沒有符合篩選條件的課程。");
  await page.choose("monitorStatusFilter", "active");
  assert.equal(page.text("monitorCoursesNotice"), "");
  assert.match(page.text("logs"), /問題30/);
});

test("a teacher whose Classes the status filter hides sees no notice", async () => {
  const { page } = await openMonitor(WANG);
  await page.choose("monitorStatusFilter", "ended");
  assert.equal(page.text("monitorCoursesNotice"), "");
});

test("WebMCP with no Class named uses the Class and the Class Session of this page", async () => {
  const { server, page } = await openMonitor();
  const context = () => ({ ...page.tools.get("get_portal_working_context").execute().working_context });
  await page.choose("teacherSelect", WANG);
  assert.equal(context().class_id, null);
  await page.choose("monitorClassId", 20);
  await page.choose("monitorSessionId", 200);
  assert.deepEqual(context(), { class_id: 20, class_name: "王的 AI 課", session_id: 200, session_name: "課堂20" });
  await page.tools.get("get_class_session").execute({});
  assert.equal(page.requests.at(-1).path, "/teacher/classes/20/sessions/200");

  // The Class Session of the earlier Class is not a target while the new list loads.
  server.hold("/teacher/classes/21/sessions");
  await page.choose("monitorClassId", 21);
  assert.deepEqual(context(), { class_id: 21, class_name: "王的 Python 課" });
});
