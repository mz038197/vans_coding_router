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
  const brace = source.indexOf(") {", at) + 2;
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

function load(names, context = {}) {
  vm.createContext(context);
  for (const name of names) vm.runInContext(extractNamedFunction(portalHtml, name), context);
  return context;
}

const { renderMySittings, portalStanding } = load(["renderMySittings", "portalStanding", "escapeHtml"], {
  formatLocalDateTime: (iso) => `local(${iso})`,
});

test("「我的課堂」 shows one row for each student Standing with a button that takes its key", () => {
  const html = renderMySittings([
    {
      class_session_id: 7,
      class_name: "302 班",
      session_name: "第 3 堂",
      display_name: "小明 <b>",
      expires_at: "2026-12-14T12:00:00Z",
    },
  ]);
  assert.match(html, /302 班/);
  assert.match(html, /第 3 堂/);
  assert.match(html, /小明 &lt;b&gt;/);
  assert.match(html, /local\(2026-12-14T12:00:00Z\)/);
  assert.match(html, /revealSittingKey\(7\)/);
  assert.match(html, /取回 API Key/);
});

test("「我的課堂」 says so when the user has no student Standing", () => {
  assert.match(renderMySittings([]), /目前沒有進行中的課堂/);
});

test("the teacher parts follow the Standing, not the roles", () => {
  const standing = (me) => JSON.parse(JSON.stringify(portalStanding(me)));
  assert.deepEqual(standing({ roles: ["teacher"], standing: { teacher: false, admin: false } }), {
    teacher: false,
    admin: false,
  });
  assert.deepEqual(standing({ roles: ["student"], standing: { teacher: true, admin: false } }), {
    teacher: true,
    admin: false,
  });
  assert.deepEqual(standing({ standing: { teacher: false, admin: true } }), { teacher: true, admin: true });
  assert.deepEqual(standing({}), { teacher: false, admin: false });
});
