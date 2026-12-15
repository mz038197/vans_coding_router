import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

function readPage(name) {
  return readFileSync(
    new URL(`../../../src/presentation/fastapi/web/${name}`, import.meta.url),
    "utf8",
  );
}

function extractNamedFunction(source, name) {
  const needle = `function ${name}(`;
  const at = source.indexOf(needle);
  if (at < 0) throw new Error(`missing function ${name}`);
  const asyncPrefix = "async ";
  const start =
    at >= asyncPrefix.length && source.slice(at - asyncPrefix.length, at) === asyncPrefix
      ? at - asyncPrefix.length
      : at;
  // Skip a default parameter such as "opts = {}": the body starts at ") {".
  const brace = source.indexOf(") {", start) + 2;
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

function loadApi(status, body = "") {
  const replaced = [];
  const location = {
    href: "http://router.test/lobby/host",
    replace(url) {
      replaced.push(url);
    },
  };
  const context = {
    location,
    JSON,
    Error,
    async fetch() {
      return {
        status,
        ok: status >= 200 && status < 300,
        statusText: "status",
        async text() {
          return body;
        },
      };
    },
  };
  vm.createContext(context);
  const page = readPage("lobby_host.html");
  const leavingState = page.match(/let lobbyLeaving = false;/);
  if (!leavingState) throw new Error("missing lobbyLeaving");
  vm.runInContext(`${leavingState[0]}\n${extractNamedFunction(page, "api")}`, context);
  return { context, replaced, location };
}

// Resolves "pending" when the promise has not settled after the event loop runs.
async function settledState(promise) {
  const marker = Symbol("pending");
  const result = await Promise.race([
    promise.then(() => "resolved", () => "rejected"),
    new Promise((resolve) => setTimeout(() => resolve(marker), 20)),
  ]);
  return result === marker ? "pending" : result;
}

test("lobby host goes to /signin?expired=1 on a 401", async () => {
  const { context, replaced, location } = loadApi(401);
  await settledState(context.api("/lobby/admin/rooms"));
  assert.deepEqual(replaced, ["/signin?expired=1"]);
  assert.equal(location.href, "http://router.test/lobby/host");
});

test("lobby host leaves one time and its calls never end after a 401", async () => {
  const { context, replaced } = loadApi(401);
  const states = await Promise.all([
    settledState(context.api("/lobby/admin/rooms")),
    settledState(context.api("/lobby/admin/rooms/1")),
  ]);
  assert.deepEqual(states, ["pending", "pending"]);
  assert.equal(await settledState(context.api("/lobby/admin/rooms")), "pending");
  assert.deepEqual(replaced, ["/signin?expired=1"]);
});

test("lobby host does not leave the page on a 403", async () => {
  const { context, replaced, location } = loadApi(403);
  await assert.rejects(context.api("/lobby/admin/rooms"), /權限不足/);
  assert.deepEqual(replaced, []);
  assert.equal(location.href, "http://router.test/lobby/host");
});

test("lobby host does not leave the page on a 500", async () => {
  const { context, replaced, location } = loadApi(500, '{"detail":"boom"}');
  await assert.rejects(context.api("/lobby/admin/rooms"), /boom/);
  assert.deepEqual(replaced, []);
  assert.equal(location.href, "http://router.test/lobby/host");
});

test("lobby host returns the data on a 200", async () => {
  const { context, replaced } = loadApi(200, '{"rooms":[]}');
  const data = await context.api("/lobby/admin/rooms");
  assert.equal(JSON.stringify(data), '{"rooms":[]}');
  assert.deepEqual(replaced, []);
});
