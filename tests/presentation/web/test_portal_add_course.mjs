import assert from "node:assert/strict";
import { test } from "node:test";

import { httpError, openPortal } from "./portal_page.mjs";

const ADMIN = 1;
const WANG = 2;
const NEW = 3;
const FORMER = 4;
const REFUSAL = "這個人現在不是老師，不能替他開課程";

// The server of the Portal. `hold()` keeps the next answer to a create request until release().
function makeServer({ me = ADMIN } = {}) {
  const people = {
    [ADMIN]: { name: "Vans", roles: ["admin", "teacher"] },
    [WANG]: { name: "王老師", roles: ["teacher"] },
    [NEW]: { name: "新老師", roles: ["teacher"] },
    [FORMER]: { name: "林老師", roles: ["student"] },
  };
  const course = (id, teacher_id, name) => ({
    id, name, teacher_id, status: "active", member_count: 0, teacher_name: people[teacher_id].name, teacher_email: "t@example.com",
  });
  const courses = [course(10, ADMIN, "管理員的課"), course(20, WANG, "王的課"), course(40, FORMER, "林的舊課")];
  const owned = (id) => courses.filter((item) => item.teacher_id === id);
  const server = {
    people,
    names: (id) => owned(id).map((item) => item.name),
    hold() {
      let release;
      server.waiting = new Promise((done) => { release = done; });
      return release;
    },
    async respond(method, path, body) {
      if (method === "POST" && path === "/teacher/classes") {
        const waiting = server.waiting;
        server.waiting = null;
        const owner = body.teacher_id ?? me;
        const allowed = people[owner].roles.includes("teacher");
        const made = course(100 + courses.length, owner, body.name);
        if (allowed) courses.push(made);
        await waiting;
        if (!allowed) throw httpError(400, REFUSAL);
        return made;
      }
      if (path === "/auth/me") {
        const { name, roles } = people[me];
        return { id: me, name, email: "me@example.com", roles, standing: { admin: roles.includes("admin"), teacher: true }, keys: [], classes: owned(me) };
      }
      if (path === "/admin/teachers") {
        return { items: Object.entries(people).map(([id, { name, roles }]) => ({ id: Number(id), name, email: `${id}@example.com`, can_create_class: roles.includes("teacher") })) };
      }
      if (path.includes("resource-types")) return [];
      const list = path.match(/^\/teacher\/classes(?:\?teacher_id=(\d+))?$/);
      if (list) return { items: owned(Number(list[1] ?? me)) };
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

async function fillIn(page, name) {
  await page.press("＋ 課程");
  page.type("className", name);
}

const createBodies = (page) => page.requests
  .filter(({ method, path }) => method === "POST" && path === "/teacher/classes").map(({ body }) => body);

test("＋ 課程 creates the Class for the chosen teacher, and the page stays on that teacher", async () => {
  const { server, page } = await openCourses();
  await page.choose("teacherSelect", WANG);
  await fillIn(page, "王的新課");
  await page.press("建立");

  assert.deepEqual(server.names(WANG), ["王的課", "王的新課"]);
  assert.deepEqual(server.names(ADMIN), ["管理員的課"]);
  assert.equal(page.selected("teacherSelect"), "王老師");
  await page.pressNode(page.element("courseSelect"));
  assert.deepEqual(page.element("courseMenu").querySelectorAll("button").slice(0, -1).map(b => b.textContent.trim()), ["王的課 · 0 位", "王的新課 · 0 位"]);
  await page.pressNode(page.element("courseSelect"));
  assert.equal(page.isShown("addCourseForm"), false);
});

test("the first Class of a teacher opens after the create", async () => {
  const { page } = await openCourses();
  await page.choose("teacherSelect", NEW);
  assert.match(page.text("courseDetail"), /新老師 還沒有課程/);
  await fillIn(page, "第一門課");
  await page.press("建立");

  assert.equal(page.selected("teacherSelect"), "新老師");
  assert.match(page.text("courseSelect"), /第一門課/);
});

test("＋ 課程 is hidden only for a person who cannot get a new Class", async () => {
  const { page } = await openCourses();
  for (const [id, shown] of [[WANG, true], [FORMER, false], [NEW, true], [FORMER, false], [ADMIN, true]]) {
    await page.choose("teacherSelect", id);
    assert.equal(page.hasButton("＋ 課程"), shown, `teacher ${id}`);
  }
});

test("a teacher, and an admin on themselves, send the same request as before", async () => {
  for (const me of [WANG, ADMIN]) {
    const { server, page } = await openCourses({ me });
    await fillIn(page, "我的新課");
    await page.press("建立");
    assert.deepEqual(createBodies(page), [{ name: "我的新課" }]);
    assert.ok(server.names(me).includes("我的新課"));
    await page.pressNode(page.element("courseSelect"));
    assert.ok(page.hasButton("我的新課 · 0 位"));
  }
});

test("with the form open, the Class goes to the teacher that the page shows at the press", async () => {
  const { server, page } = await openCourses();
  await page.choose("teacherSelect", WANG);
  await fillIn(page, "一門課");
  await page.choose("teacherSelect", FORMER);
  assert.equal(page.isShown("addCourseForm"), false);
  await page.choose("teacherSelect", NEW);
  await page.press("建立");
  assert.deepEqual(server.names(NEW), ["一門課"]);
  assert.deepEqual(server.names(WANG), ["王的課"]);
});

test("a teacher that the admin chooses during the create stays, with the name typed for them", async () => {
  const { server, page } = await openCourses();
  await page.choose("teacherSelect", WANG);
  await fillIn(page, "王的新課");
  const release = server.hold();
  await page.press("建立");
  await page.choose("teacherSelect", NEW);
  page.type("className", "給新老師的課");
  release();
  await page.settle();

  assert.deepEqual(server.names(WANG), ["王的課", "王的新課"]);
  assert.equal(page.selected("teacherSelect"), "新老師");
  assert.match(page.text("courseDetail"), /新老師 還沒有課程/);
  assert.equal(page.isShown("addCourseForm"), true);
  assert.equal(page.element("className").value, "給新老師的課");
});

test("a refusal says which teacher and why, and keeps the form", async () => {
  const { server, page } = await openCourses();
  await page.choose("teacherSelect", WANG);
  await fillIn(page, "王的新課");
  server.people[WANG].roles = ["student"];
  await page.press("建立");

  assert.deepEqual(page.alerts, [`沒有替 王老師 建立「王的新課」：${REFUSAL}`]);
  assert.deepEqual(server.names(WANG), ["王的課"]);
  assert.equal(page.selected("teacherSelect"), "王老師");
  assert.equal(page.element("className").value, "王的新課");
});
