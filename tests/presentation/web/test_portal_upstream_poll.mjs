import assert from "node:assert/strict";
import { test } from "node:test";

import { httpError, openPortal } from "./portal_page.mjs";

const TEACHER = {
  id: 2, name: "王老師", email: "t@example.com", roles: ["teacher"],
  standing: { teacher: true, admin: false }, keys: [], classes: [],
};

async function openTeacherPortal() {
  const server = { signedOut: false };
  const page = await openPortal({
    respond(method, path) {
      if (server.signedOut) throw httpError(401, "請先登入");
      if (path === "/auth/me") return TEACHER;
      if (path === "/teacher/upstream-pools") return { providers: {} };
      if (path.includes("resource-types")) return [];
      return { items: [] };
    },
  });
  // The number of pool requests since the last call.
  let seen = 0;
  const newPoolRequests = () => {
    const all = page.requests.filter(({ path }) => path === "/teacher/upstream-pools").length;
    const added = all - seen;
    seen = all;
    return added;
  };
  return { server, page, newPoolRequests };
}

test("the upstream pools load when the tab opens, and then every 30 seconds", async () => {
  const { page, newPoolRequests } = await openTeacherPortal();
  await page.press("Prompt 監控");
  assert.equal(newPoolRequests(), 1);
  await page.advance(29);
  assert.equal(newPoolRequests(), 0);
  await page.advance(1);
  assert.equal(newPoolRequests(), 1);
  await page.advance(60);
  assert.equal(newPoolRequests(), 2);
  assert.match(page.text("upstreamPools"), /本機即時狀態，約每 30 秒更新/);
});

test("a browser tab in the background asks nothing, and updates at once when it comes back", async () => {
  const { page, newPoolRequests } = await openTeacherPortal();
  await page.press("Prompt 監控");
  newPoolRequests();
  await page.advance(20);
  await page.setHidden(true);
  await page.advance(300);
  assert.equal(newPoolRequests(), 0);
  await page.setHidden(false);
  assert.equal(newPoolRequests(), 1);
  // The 30 seconds start again from the return.
  await page.advance(29);
  assert.equal(newPoolRequests(), 0);
  await page.advance(1);
  assert.equal(newPoolRequests(), 1);
});

test("a Portal tab that opens in the background waits until the person sees it", async () => {
  const { page, newPoolRequests } = await openTeacherPortal();
  await page.setHidden(true);
  await page.press("Prompt 監控");
  await page.advance(60);
  assert.equal(newPoolRequests(), 0);
  await page.setHidden(false);
  assert.equal(newPoolRequests(), 1);
});

test("the return to the browser tab asks nothing when no upstream view is open", async () => {
  const { page, newPoolRequests } = await openTeacherPortal();
  await page.press("Prompt 監控");
  await page.press("個人 API Key");
  newPoolRequests();
  await page.setHidden(true);
  await page.setHidden(false);
  await page.advance(60);
  assert.equal(newPoolRequests(), 0);
});

test("the return to the browser tab asks nothing after the sign-in ended", async () => {
  const { server, page, newPoolRequests } = await openTeacherPortal();
  await page.press("Prompt 監控");
  server.signedOut = true;
  await page.advance(30);
  newPoolRequests();
  await page.setHidden(true);
  await page.setHidden(false);
  await page.advance(60);
  assert.equal(newPoolRequests(), 0);
});

test("重新整理 updates the upstream pools at once", async () => {
  const { page, newPoolRequests } = await openTeacherPortal();
  await page.press("Prompt 監控");
  newPoolRequests();
  const button = page.element("upstreamPools").querySelector("button");
  assert.equal(button.textContent.trim(), "重新整理");
  await page.pressNode(button);
  assert.equal(newPoolRequests(), 1);
});
