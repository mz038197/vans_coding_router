import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

// The Invite Code card shows a refusal, with a link to the Sign-in Page (ADR 0113, VC-229).
// A nickname student joins another Class there, with that Class's Invite Code and a new nickname.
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

function fakeElement() {
  const classes = new Set(["hidden"]);
  return {
    value: "",
    textContent: "",
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name),
    },
  };
}

function loadRedeem(api) {
  const elements = {};
  const context = {
    api,
    refresh: async () => {},
    portalPublicUrl: "http://router.test",
    sessionDisplayName: () => "Week 1",
    formatLocalDateTime: (iso) => iso,
    document: { getElementById: (id) => (elements[id] ??= fakeElement()) },
  };
  vm.createContext(context);
  vm.runInContext(`async ${extractNamedFunction(portalHtml, "redeem")}`, context);
  return { redeem: context.redeem, elements };
}

const card = between(portalHtml, '<section id="student"', "</section>");

test("the refusal notice of the Invite Code card links to the Sign-in Page", () => {
  const notice = between(card, 'id="redeemNotice"', "</p>");
  assert.match(notice, /<a [^>]*href="\/signin"[^>]*>[^<]*登入頁[^<]*<\/a>/);
});

test("a refused Invite Code shows the reason and the link on the card", async () => {
  const refusal = "這個邀請碼屬於其他班級。要加入那個班級，請到登入頁（/signin）輸入邀請碼和新的暱稱，成為那個班級的另一位學生。";
  const { redeem, elements } = loadRedeem(async () => {
    throw new Error(refusal);
  });

  await redeem();

  assert.equal(elements.redeemNotice.classList.contains("hidden"), false);
  assert.equal(elements.redeemNoticeText.textContent, refusal);
});

test("a redeemed Invite Code hides an earlier refusal", async () => {
  const { redeem, elements } = loadRedeem(async () => ({
    api_key: "vcr_sk_test",
    session: { class_name: "302 班", expires_at: "2026-12-14T12:00:00Z" },
  }));
  elements.redeemNotice = fakeElement();
  elements.redeemNotice.classList.remove("hidden");

  await redeem();

  assert.equal(elements.redeemNotice.classList.contains("hidden"), true);
  assert.equal(elements.redeemResultWrap.classList.contains("hidden"), false);
});
