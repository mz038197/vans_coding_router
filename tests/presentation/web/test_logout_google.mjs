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

function loadLogout(page, logoutResponse) {
  const calls = { api: [], reloads: 0 };
  const location = {
    href: "http://router.test/current",
    reload() {
      calls.reloads += 1;
    },
  };
  const context = {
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

const GOOGLE_LOGOUT = "https://accounts.google.com/Logout";

test("Portal logout goes to the Google logout URL when the router gives one", async () => {
  const { context, calls, location } = loadLogout("portal.html", {
    success: true,
    google_logout_url: GOOGLE_LOGOUT,
  });
  await context.logout();
  assert.deepEqual(calls.api, [["/auth/logout", "POST"]]);
  assert.equal(location.href, GOOGLE_LOGOUT);
  assert.equal(calls.reloads, 0);
});

test("Portal logout reloads the page when the router gives no Google logout URL", async () => {
  const { context, calls, location } = loadLogout("portal.html", { success: true });
  await context.logout();
  assert.deepEqual(calls.api, [["/auth/logout", "POST"]]);
  assert.equal(calls.reloads, 1);
  assert.equal(location.href, "http://router.test/current");
});

test("lobby host logout goes to the Google logout URL when the router gives one", async () => {
  const { context, calls, location } = loadLogout("lobby_host.html", {
    success: true,
    google_logout_url: GOOGLE_LOGOUT,
  });
  await context.logout();
  assert.deepEqual(calls.api, [["/auth/logout", "POST"]]);
  assert.equal(location.href, GOOGLE_LOGOUT);
});

test("lobby host logout goes back to /portal when the router gives no Google logout URL", async () => {
  const { context, location } = loadLogout("lobby_host.html", { success: true });
  await context.logout();
  assert.equal(location.href, "/portal");
});
