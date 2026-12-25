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

function loadLogout(page, logoutResponse = { success: true }) {
  const calls = { api: [], reloads: 0 };
  const location = {
    href: "http://router.test/current",
    reload() {
      calls.reloads += 1;
    },
  };
  const context = {
    modelSettingsPage: null,
    portalLeaving: false,
    location,
    async api(url, options) {
      calls.api.push([url, options?.method]);
      return logoutResponse;
    },
  };
  vm.createContext(context);
  vm.runInContext(extractNamedFunction(readPage(page), "logout"), context);
  return { context, calls, location };
}

test("Portal logout reloads the Portal, which then shows its signed-out screen", async () => {
  const { context, calls, location } = loadLogout("portal.html");
  await context.logout();
  assert.deepEqual(calls.api, [["/auth/logout", "POST"]]);
  assert.equal(calls.reloads, 1);
  assert.equal(location.href, "http://router.test/current");
});

test("lobby host logout goes to /portal", async () => {
  const { context, calls, location } = loadLogout("lobby_host.html");
  await context.logout();
  assert.deepEqual(calls.api, [["/auth/logout", "POST"]]);
  assert.equal(location.href, "/portal");
});

for (const page of ["portal.html", "lobby_host.html"]) {
  test(`${page} logout never goes to Google (VC-325)`, async () => {
    const { context, location } = loadLogout(page, {
      success: true,
      google_logout_url: "https://accounts.google.com/Logout",
    });
    await context.logout();
    assert.doesNotMatch(location.href, /google/);
  });
}
