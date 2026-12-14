import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

// The Portal's signed-out screen keeps the Login Network and one 登入 button (ADR 0113, VC-231).
const portalHtml = readFileSync(
  new URL("../../../src/presentation/fastapi/web/portal.html", import.meta.url),
  "utf8",
);

function between(source, start, end) {
  const from = source.indexOf(start);
  if (from < 0) throw new Error(`missing ${start}`);
  return source.slice(from, source.indexOf(end, from));
}

function extractNamedFunction(source, name) {
  const at = source.indexOf(`function ${name}(`);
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

const loginPane = between(portalHtml, '<section id="login"', "</section>");

test("the signed-out screen has one 登入 button that opens the Sign-in Page", () => {
  const links = [...loginPane.matchAll(/<a [^>]*href="([^"]*)"[^>]*>([\s\S]*?)<\/a>/g)];
  assert.equal(links.length, 1);
  assert.equal(links[0][1], "/signin");
  assert.match(links[0][2], /登入/);
});

test("the signed-out screen has no Google button and no sign-in form", () => {
  assert.doesNotMatch(loginPane, /\/auth\/google\/login/);
  assert.doesNotMatch(loginPane, /fa-google/);
  assert.doesNotMatch(loginPane, /invite/i);
  assert.doesNotMatch(portalHtml, /href="\/auth\/google\/login"/);
});

test("the development login stays on the Portal's screen", () => {
  assert.match(loginPane, /id="devLogin"/);
  assert.match(loginPane, /開發模式登入/);
});

test("the Login Network stays in the brand panel of the signed-out screen", () => {
  const brand = between(portalHtml, 'class="login-brand-panel"', '<section id="login"');
  assert.match(brand, /id="loginNetworkRoot"/);
});

function fakeElement() {
  return { hidden: true, textContent: "", href: "", attributes: {}, setAttribute(k, v) { this.attributes[k] = v; } };
}

for (const kind of ["expired", "expiring"]) {
  test(`the ${kind} notice button opens the Sign-in Page, with or without Google`, () => {
    for (const portalOauthEnabled of [true, false]) {
      const elements = {
        portalSessionNotice: fakeElement(),
        portalSessionNoticeText: fakeElement(),
        portalSessionNoticeAction: fakeElement(),
      };
      const context = load(["renderPortalSessionNotice"], {
        portalOauthEnabled,
        document: { getElementById: (id) => elements[id] ?? null },
      });
      context.renderPortalSessionNotice({ kind, message: "登入已過期", action: "重新登入" });
      assert.equal(elements.portalSessionNoticeAction.href, "/signin");
    }
  });
}

test("a nickname student's profile line shows the nickname and no made-up email", () => {
  const { renderProfileLine } = load(["renderProfileLine"], {
    escapeHtml: (value) => String(value ?? ""),
    renderRoleTags: () => "",
  });
  const line = renderProfileLine({ name: "小明", email: "nn.3.abc@nickname.invalid", roles: ["student"] });
  assert.match(line, /小明/);
  assert.doesNotMatch(line, /nickname\.invalid/);
  assert.match(renderProfileLine({ name: "王小明", email: "ming@gmail.com", roles: [] }), /ming@gmail\.com/);
});
