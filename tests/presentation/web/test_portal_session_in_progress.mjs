// The Portal's 進行中 rule answers every case in the table the router's rule answers
// (tests/fixtures/class_session_in_progress_cases.json, ADR 0101, ADR 0103).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const portalHtml = readFileSync(
  new URL("../../../src/presentation/fastapi/web/portal.html", import.meta.url),
  "utf8",
);
const table = JSON.parse(
  readFileSync(new URL("../../fixtures/class_session_in_progress_cases.json", import.meta.url), "utf8"),
);
const NOW = Date.parse(table.now);

function extractNamedFunction(source, name) {
  const needle = `function ${name}(`;
  const at = source.indexOf(needle);
  if (at < 0) throw new Error(`missing function ${name}`);
  const brace = source.indexOf("{", source.indexOf(")", at));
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

function loadPortal() {
  const RealDate = Date;
  class FrozenDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) super(NOW);
      else super(...args);
    }
    static now() {
      return NOW;
    }
  }
  const names = ["sessionInProgressAt", "isSessionExpired", "isSessionUpcoming", "isSessionActive", "sessionStatusAt", "sessionStatusTagParts", "sessionStatusCell"];
  const context = { Date: FrozenDate };
  vm.createContext(context);
  vm.runInContext(names.map((name) => extractNamedFunction(portalHtml, name)).join("\n"), context);
  return context;
}

for (const item of table.cases) {
  const session = { id: 7, session_at: item.session_at, expires_at: item.expires_at };

  test(`sessionInProgressAt: ${item.name}`, () => {
    const { sessionInProgressAt } = loadPortal();
    assert.equal(sessionInProgressAt(session, item.class_status, NOW, item.class_ends_at ?? null), item.in_progress);
  });

  // The status tag does not get the Class end date yet; it covers the cases without one.
  // Teacher Classes lists only Classes in progress, so there the end date has not passed.
  if (item.class_ends_at !== undefined) continue;

  test(`sessionStatusAt gives the status the router gives (ADR 0104): ${item.name}`, () => {
    const { sessionStatusAt } = loadPortal();
    assert.equal(sessionStatusAt(session, item.class_status, NOW), item.status);
  });

  test(`the Portal status tag says 進行中 only when in progress: ${item.name}`, () => {
    const { sessionStatusCell } = loadPortal();
    const label = sessionStatusCell(3, session, item.class_status).replace(/<[^>]*>/g, "");
    assert.equal(label === "進行中", item.in_progress, `tag was ${label}`);
  });
}
