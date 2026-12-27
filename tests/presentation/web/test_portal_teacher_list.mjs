import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { httpError, openPortal } from "./portal_page.mjs";

const ADMIN = 1;
const WANG = 2;
const CHEN = 3;
const NEW = 4;
const FORMER = 5;

// The server of the Portal, with the state that the page can change.
function makeServer({ me = ADMIN } = {}) {
  const people = {
    [ADMIN]: { name: "Vans", email: "vans@example.com", roles: ["admin", "teacher"] },
    [WANG]: { name: "王小明", email: "wang@example.com", roles: ["teacher"] },
    [CHEN]: { name: "陳老師", email: "chen@example.com", roles: ["teacher"] },
    [NEW]: { name: "王小明", email: "new@example.com", roles: ["teacher"] },
    [FORMER]: { name: "林老師", email: "lin@example.com", roles: ["student"] },
  };
  const course = (id, teacher_id, name) => ({
    id, name, teacher_id, status: "active", member_count: 1, teacher_name: people[teacher_id].name, teacher_email: people[teacher_id].email,
  });
  const server = {
    people,
    courses: [course(10, ADMIN, "管理員的課"), course(20, WANG, "王的 AI 課"), course(21, WANG, "王的 Python 課"), course(30, CHEN, "陳的課"), course(50, FORMER, "林的舊課")],
    sessions: [10, 20, 21, 30, 50].map((id) => ({
      id: id * 10, class_id: id, name: `課堂${id}`, status: "active", invite_code: `C${id}`, prompt_logging_enabled: true,
      session_at: new Date(Date.now() - 3600e3).toISOString(), expires_at: new Date(Date.now() + 3600e3).toISOString(),
    })),
    holds: [],     // { match, release } of the answers that wait
    failures: {},  // path -> message
    hold(match) {
      const held = { match };
      held.until = new Promise((release) => { held.release = release; });
      server.holds.push(held);
      return held;
    },
    async respond(method, path, body) {
      const held = server.holds.find((item) => item.match === path && !item.used);
      const answer = () => {
        if (server.failures[path]) throw httpError(500, server.failures[path]);
        return structuredClone(server.answer(method, path, body));
      };
      if (!held) return answer();
      held.used = true;
      // The answer is from the time of the request. Only its arrival is late.
      const early = answer();
      await held.until;
      return early;
    },
    answer(method, path, body) {
      const owned = (id) => server.courses.filter((item) => item.teacher_id === id);
      const { roles, ...person } = people[me];
      if (path === "/auth/me") {
        return { id: me, ...person, roles, standing: { admin: roles.includes("admin"), teacher: roles.includes("teacher") }, keys: [], classes: owned(me) };
      }
      if (path === "/admin/teachers") {
        return { items: Object.entries(people).map(([id, item]) => ({ id: Number(id), name: item.name, email: item.email, can_create_class: item.roles.includes("teacher") })) };
      }
      if (path.includes("resource-types")) return [{ key: "text", label: "文字" }];
      const list = path.match(/^\/teacher\/classes(?:\?teacher_id=(\d+))?$/);
      if (list) return { items: owned(Number(list[1] ?? me)) };
      const klass = path.match(/^\/(?:teacher|admin)\/classes\/(\d+)(?:\/(\w+(?:-\w+)*))?(?:\/(\d+))?/);
      if (!klass) return {};
      const [, classId, part, itemId] = klass;
      if (!part && method === "PATCH") return Object.assign(server.courses.find((item) => item.id === Number(classId)), body);
      if (part === "sessions" && method === "PATCH") return Object.assign(server.sessions.find((item) => item.id === Number(itemId)), body);
      if (part === "sessions" && method === "POST") {
        const made = { ...server.sessions[0], ...body, id: 999, class_id: Number(classId) };
        server.sessions.unshift(made);
        return made;
      }
      if (part === "sessions") return { items: server.sessions.filter((item) => item.class_id === Number(classId)) };
      if (part === "usage") {
        return { items: [{ user_id: 9, name: "學生甲", email: "s@example.com", total_tokens: 4321, request_count: 3, sessions: [{ session_id: Number(classId) * 10, total_tokens: 4321, request_count: 3 }] }] };
      }
      if (part === "prompt-logs") {
        return { items: [{ id: 1, user_name: "學生甲", user_email: "s@example.com", model: "m", status: "ok", message_preview: `問題${classId}`, created_at: new Date().toISOString(), api_endpoint: "/v1/chat/completions" }], limit: 10 };
      }
      return { items: [] };
    },
  };
  return server;
}

async function openCourses(options) {
  const server = makeServer(options);
  const page = await openPortal({ respond: server.respond });
  await page.press("我的課程");
  return { server, page };
}

const WATCHING_CHEN = "正在看：陳老師 的課程";

test("an admin starts with their own Classes and sees no name of another teacher", async () => {
  const { page } = await openCourses();
  assert.equal(page.isShown("teacherSelect"), true);
  assert.equal(page.selected("teacherSelect"), "我自己");
  assert.equal(page.text("teacherPickerViewing"), "");
  assert.match(page.text("courseDetail"), /管理員的課/);
  assert.equal(page.hasButton("＋ 課程"), true);
  assert.equal(page.hasButton("預設模型設定"), true);
});

test("a teacher has no teacher list and does not ask for it", async () => {
  const { page } = await openCourses({ me: WANG });
  assert.equal(page.isShown("teacherPicker"), false);
  assert.match(page.text("courseDetail"), /王的 AI 課/);
  assert.equal(page.hasButton("＋ 課程"), true);
  assert.equal(page.hasButton("預設模型設定"), true);
  assert.deepEqual(page.requests.filter(({ path }) => path === "/admin/teachers" || path.includes("teacher_id")), []);
});

test("the list is only on 我的課程", async () => {
  const { page } = await openCourses();
  await page.press("個人 API Key");
  assert.equal(page.isShown("teacherPicker"), false);
});

test("the list has every teacher, and an Email only for a name that two people have", async () => {
  const { page } = await openCourses();
  assert.deepEqual(page.options("teacherSelect"), [
    "我自己", "王小明（wang@example.com）", "陳老師", "王小明（new@example.com）", "林老師",
  ]);
});

test("a new teacher is in the list when the admin comes back to 我的課程", async () => {
  const { server, page } = await openCourses();
  server.people[6] = { name: "周老師", email: "chou@example.com", roles: ["teacher"] };
  await page.press("個人 API Key");
  await page.press("我的課程");
  assert.ok(page.options("teacherSelect").includes("周老師"));
});

test("a chosen teacher: only their Classes, with the settings, usage and newest logs of the cards", async () => {
  const { page } = await openCourses();
  await page.choose("teacherSelect", WANG);

  assert.deepEqual(page.options("courseSelect"), ["請選擇課程", "王的 AI 課 · 1 位", "王的 Python 課 · 1 位"]);
  assert.equal(page.text("teacherPickerViewing"), "正在看：王小明（wang@example.com） 的課程");
  assert.match(page.text("courseDetail"), /王的 AI 課.*結束課程.*整門課用量 4\.3k.*課堂20.*學生甲.*問題20/);
  assert.equal(page.hasButton("新增課堂"), true);
  assert.equal(page.hasButton("＋ 課程"), true);
  assert.equal(page.hasButton("預設模型設定"), false);

  await page.choose("teacherSelect", ADMIN);
  assert.equal(page.text("teacherPickerViewing"), "");
  assert.match(page.text("courseDetail"), /管理員的課/);
  assert.equal(page.hasButton("＋ 課程"), true);
  assert.equal(page.hasButton("預設模型設定"), true);
});

test("the row with the name of another teacher sticks below the top bar", async () => {
  const { page } = await openCourses();
  assert.equal(page.element("teacherPicker").classList.contains("is-other-teacher"), false);
  await page.choose("teacherSelect", CHEN);
  assert.equal(page.element("teacherPicker").classList.contains("is-other-teacher"), true);
});

test("the page stays on the teacher and the Class after 新增課堂", async () => {
  const { page } = await openCourses();
  await page.choose("teacherSelect", WANG);
  await page.choose("courseSelect", 21);
  page.type("sessionName", "新的一堂");
  await page.press("新增課堂");

  assert.equal(page.requests.some(({ method, path }) => method === "POST" && path === "/teacher/classes/21/sessions"), true);
  assert.equal(page.element("teacherSelect").value, String(WANG));
  assert.match(page.text("courseDetail"), /王的 Python 課.*新的一堂/);
});

test("the page stays on the teacher after 結束課程 and 重新開啟", async () => {
  const { server, page } = await openCourses();
  await page.choose("teacherSelect", WANG);
  await page.choose("courseStatusFilter", "all");
  await page.choose("courseSelect", 21);
  await page.press("結束課程");

  assert.equal(server.courses.find((item) => item.id === 21).status, "ended");
  assert.equal(page.element("teacherSelect").value, String(WANG));
  assert.deepEqual(page.options("courseSelect"), ["請選擇課程", "王的 AI 課 · 1 位", "王的 Python 課 · 1 位"]);
  assert.match(page.text("courseDetail"), /王的 Python 課.*此課程已結束/);

  await page.press("重新開啟");
  assert.equal(page.element("teacherSelect").value, String(WANG));
  assert.match(page.text("courseDetail"), /王的 Python 課.*新增課堂/);
  assert.deepEqual(page.alerts, []);
});

test("the page stays on the teacher after a change of a Class Session", async () => {
  const { page } = await openCourses();
  await page.choose("teacherSelect", CHEN);
  const end = page.element("courseDetail").elements().find((node) => /endSessionNow/.test(node.attrs.onclick || ""));
  assert.ok(end, "the card has a button that ends the Class Session");
  await page.press(end.textContent.trim());
  assert.equal(page.requests.some(({ method, path }) => method === "PATCH" && path === "/teacher/classes/30/sessions/300"), true);
  assert.equal(page.text("teacherPickerViewing"), WATCHING_CHEN);
  assert.match(page.text("courseDetail"), /陳的課.*課堂30/);
});

test("only the last teacher shows when the answer for an earlier one is late", async () => {
  const { server, page } = await openCourses();
  const late = server.hold(`/teacher/classes?teacher_id=${WANG}`);
  await page.choose("teacherSelect", WANG);
  assert.match(page.text("courseDetail"), /載入中/);
  assert.doesNotMatch(page.text("courseDetail"), /管理員的課/);
  await page.choose("teacherSelect", CHEN);
  late.release();
  await page.settle();

  assert.equal(page.text("teacherPickerViewing"), WATCHING_CHEN);
  assert.deepEqual(page.options("courseSelect"), ["請選擇課程", "陳的課 · 1 位"]);
  assert.match(page.text("courseDetail"), /陳的課.*課堂30/);
});

test("late Class Sessions of the earlier teacher do not replace the cards, also as an error", async () => {
  for (const failure of [null, "壞掉了"]) {
    const { server, page } = await openCourses();
    const late = server.hold("/teacher/classes/20/sessions");
    if (failure) server.failures["/teacher/classes/20/redemptions"] = failure;
    await page.choose("teacherSelect", WANG);
    await page.choose("teacherSelect", CHEN);
    late.release();
    await page.settle();
    assert.match(page.text("sessions-panel"), /課堂30/);
    assert.doesNotMatch(page.text("sessions-panel"), /課堂20|壞掉了/);
  }
});

test("a reload that started before the choice does not bring back the earlier Classes", async () => {
  const { server, page } = await openCourses();
  const late = server.hold("/auth/me");
  await page.refresh();
  await page.choose("teacherSelect", CHEN);
  late.release();
  await page.settle();
  assert.equal(page.text("teacherPickerViewing"), WATCHING_CHEN);
  assert.deepEqual(page.options("courseSelect"), ["請選擇課程", "陳的課 · 1 位"]);
});

test("a teacher with no Class: the hint has the name", async () => {
  const { page } = await openCourses();
  await page.choose("teacherSelect", NEW);
  assert.equal(page.text("courseDetail"), "王小明（new@example.com） 還沒有課程。");
});

// What the admin does in the search field.
async function search(page, text) {
  page.type("courseSearch", text);
  await page.input("courseSearch");
}

test("the search text goes away when the chosen teacher changes, and stays after a reload", async () => {
  const { page } = await openCourses();
  await search(page, "管理員");
  await page.choose("teacherSelect", WANG);
  assert.equal(page.element("courseSearch").value, "");
  assert.match(page.text("courseDetail"), /王的 AI 課/);

  await search(page, "Python");
  await page.refresh();
  assert.equal(page.element("courseSearch").value, "Python");
  await page.choose("teacherSelect", ADMIN);
  assert.equal(page.element("courseSearch").value, "");
  assert.match(page.text("courseDetail"), /管理員的課/);
});

test("a filter that hides every Class of another teacher: the hint has the name", async () => {
  const { server, page } = await openCourses();
  server.courses.find((item) => item.id === 30).status = "ended";
  await page.choose("teacherSelect", CHEN);
  assert.equal(page.text("courseDetail"), "陳老師 沒有符合篩選條件的課程。");
  await page.choose("courseStatusFilter", "all");
  assert.match(page.text("courseDetail"), /陳的課/);
  await search(page, "沒有這門課");
  assert.equal(page.text("courseDetail"), "陳老師 沒有符合篩選條件的課程。");
  await search(page, "");
  await page.choose("courseSelect", "");
  assert.equal(page.text("courseDetail"), "請選擇課程");
});

test("a filter that hides every own Class shows no name, for an admin and for a teacher", async () => {
  for (const me of [ADMIN, WANG]) {
    const { page } = await openCourses({ me });
    await search(page, "沒有這門課");
    assert.equal(page.text("courseDetail"), "請選擇課程");
  }
});

test("a failed load of the Classes shows the error, and 再試一次 loads them", async () => {
  const { server, page } = await openCourses();
  const path = `/teacher/classes?teacher_id=${CHEN}`;
  server.failures[path] = "伺服器錯誤";
  await page.choose("teacherSelect", CHEN);
  assert.match(page.text("courseDetail"), /課程載入失敗：伺服器錯誤/);
  assert.doesNotMatch(page.text("courseDetail"), /還沒有課程/);
  assert.equal(page.text("teacherPickerViewing"), WATCHING_CHEN);

  delete server.failures[path];
  await page.press("再試一次");
  assert.match(page.text("courseDetail"), /陳的課/);
});

test("a failed load of the list shows the error, and the admin's own Classes stay", async () => {
  const server = makeServer();
  server.failures["/admin/teachers"] = "伺服器錯誤";
  const page = await openPortal({ respond: server.respond });
  await page.press("我的課程");
  assert.match(page.text("teacherPicker"), /老師名單載入失敗：伺服器錯誤/);
  assert.match(page.text("courseDetail"), /管理員的課/);

  delete server.failures["/admin/teachers"];
  await page.press("再試一次");
  assert.doesNotMatch(page.text("teacherPicker"), /載入失敗/);
  assert.ok(page.options("teacherSelect").includes("陳老師"));
});

test("the browser does not keep the choice: a new page starts with the admin", async () => {
  const { page } = await openCourses();
  await page.choose("teacherSelect", CHEN);
  const kept = page.storage.flatMap(({ kept: items }) => [...items.keys()]);
  assert.deepEqual(kept.filter((key) => /teacher/i.test(key)), []);
  const { page: again } = await openCourses();
  assert.equal(again.selected("teacherSelect"), "我自己");
});

test("WebMCP lists the admin's own Classes, and a tool with no Class uses the one on the page", async () => {
  const { page } = await openCourses();
  await page.choose("teacherSelect", CHEN);
  const own = await page.tools.get("list_classes").execute({});
  assert.deepEqual(Array.from(own.classes, (item) => item.name), ["管理員的課"]);
  const sessions = await page.tools.get("list_class_sessions").execute({});
  assert.equal(sessions.class_id, 30);
  assert.equal(page.tools.get("get_portal_working_context").execute().working_context.class_name, "陳的課");
});

// ---- 上游狀態 and the row of the teacher: one test for each row of the table on VC-702 ----

const portalCss = readFileSync(new URL("../../../src/presentation/fastapi/web/portal.css", import.meta.url), "utf8").replace(/\/\*[^]*?\*\//g, "");
const NAV_HEIGHT = 64;

// Where 上游狀態 sticks and how tall it can be, from the rules of portal.css in a window of this size.
function railLayout(page, { width, height = 900 }) {
  const isOther = page.element("teacherPicker").classList.contains("is-other-teacher");
  const rule = (pattern) => {
    const found = portalCss.match(pattern);
    assert.ok(found, `portal.css has no rule like ${pattern}`);
    return Object.fromEntries(found.at(-1).split(";").filter((line) => line.includes(":")).map((line) => line.split(/:([^]*)/).slice(0, 2).map((part) => part.trim())));
  };
  const base = rule(/\n {4}\.upstream-kpi-board \{([^}]*)\}/);
  const narrow = rule(/@media \(max-width: 1100px\) \{[^@]*?\n {6}\.upstream-kpi-board \{([^}]*)\}/);
  const other = rule(/@media \(width > 1100px\) \{\s*\.teacher-picker\.is-other-teacher ~ #classTab \.upstream-kpi-board \{([^}]*)\}/);
  // The rule for another teacher has the higher specificity, so it comes last.
  const style = { ...base, ...(width <= 1100 ? narrow : {}), ...(isOther && width > 1100 ? other : {}) };
  const pixels = (value) => (value.startsWith("calc(") ? Function(`return ${value.slice(4)
    .replace(/var\(--nav-height\)/g, NAV_HEIGHT)
    .replace(/var\(--teacher-picker-height, 56px\)/g, page.cssVariable("--teacher-picker-height") || "56px")
    .replace(/100vh/g, height).replace(/px/g, "")}`)() : value);
  return { position: style.position, top: pixels(style.top), maxHeight: pixels(style["max-height"]), overflow: style["overflow-y"] };
}

async function openRow(teacher, rowHeight) {
  const { page } = await openCourses();
  await page.choose("teacherSelect", teacher);
  page.resize("teacherPicker", rowHeight);
  return page;
}

test("上游狀態 1: it stays 24px below the header for the admin's own Classes", async () => {
  const page = await openRow(ADMIN, 40);
  assert.deepEqual(railLayout(page, { width: 1300 }), { position: "sticky", top: NAV_HEIGHT + 24, maxHeight: 900 - NAV_HEIGHT - 48, overflow: "auto" });
});

test("上游狀態 2: it starts 16px below a row of one line", async () => {
  const page = await openRow(CHEN, 56);
  assert.equal(railLayout(page, { width: 1300 }).top, NAV_HEIGHT + 56 + 16);
});

test("上游狀態 3: it starts 16px below a row with a long name on more lines", async () => {
  const page = await openRow(CHEN, 129);
  assert.equal(railLayout(page, { width: 1300 }).top, NAV_HEIGHT + 129 + 16);
});

test("上游狀態 4: it follows the row when the height of the row changes", async () => {
  const page = await openRow(CHEN, 129);
  page.resize("teacherPicker", 56);
  assert.equal(railLayout(page, { width: 1300 }).top, NAV_HEIGHT + 56 + 16);
  page.resize("teacherPicker", 86);
  assert.equal(railLayout(page, { width: 1300 }).top, NAV_HEIGHT + 86 + 16);
});

test("上游狀態 5: in a low window its height stops 48px above the bottom, and it scrolls inside", async () => {
  const page = await openRow(CHEN, 129);
  const { top, maxHeight, overflow } = railLayout(page, { width: 1300, height: 500 });
  assert.equal(top + maxHeight, 500 - 48);
  assert.equal(overflow, "auto");
});

test("上游狀態 6: on a narrow page it does not stick and has no height limit", async () => {
  const page = await openRow(CHEN, 151);
  for (const width of [1100, 600]) {
    const { position, maxHeight } = railLayout(page, { width });
    assert.deepEqual({ position, maxHeight }, { position: "static", maxHeight: "none" });
  }
});

test("上游狀態 7: a width between 1100px and 1101px has the wide layout", async () => {
  const page = await openRow(CHEN, 129);
  assert.deepEqual(railLayout(page, { width: 1100.5 }), railLayout(page, { width: 1300 }));
  assert.equal(railLayout(page, { width: 1100.5 }).top, NAV_HEIGHT + 129 + 16);
});

test("上游狀態 8: at the end of the page the space below its column does not push it under the row", async () => {
  const page = await openRow(CHEN, 129);
  const bottomPadding = (selector) => {
    const [, value] = portalCss.match(new RegExp(`\\n {4}${selector} \\{[^}]*?padding: ([^;]*);`));
    return Number(value.match(/(\d+)px$/)[1]);
  };
  const teacherContent = portalCss.match(/\n {4}\.teacher-content \{[^}]*?padding: ([^;]*);/)[1];
  const spaceBelow = Number(teacherContent.match(/\d+/g).at(-1)) + bottomPadding("\\.page-main");
  const { top, maxHeight } = railLayout(page, { width: 1300, height: 500 });
  assert.ok(500 - spaceBelow - maxHeight >= top, `the column ends ${spaceBelow}px above the bottom`);
});
