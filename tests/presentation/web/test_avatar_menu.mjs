import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const WEB = "../../../src/presentation/fastapi/web/";
const read = (name) => readFileSync(new URL(WEB + name, import.meta.url), "utf8");

// A small DOM: only what the avatar menu uses.
class FakeNode {
  constructor(tag, document) {
    Object.assign(this, { tag, document, children: [], attributes: {}, listeners: {}, parent: null, hidden: false });
    this.ownText = "";
  }
  set textContent(value) { this.ownText = String(value); this.children = []; }
  get textContent() { return this.ownText + this.children.map((c) => c.textContent).join(""); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  append(...nodes) { for (const n of nodes) { n.parent = this; this.children.push(n); } }
  replaceChildren(...nodes) { this.children = []; this.ownText = ""; this.append(...nodes); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.parent = null; }
  contains(node) { for (let n = node; n; n = n.parent) if (n === this) return true; return false; }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  focus() { this.document.activeElement = this; }
  fire(type, event = {}) {
    for (let n = this; n; n = n.parent) for (const fn of n.listeners[type] ?? []) fn({ target: this, ...event });
  }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
}

function page({ theme = "light" } = {}) {
  const document = { activeElement: null };
  document.createElement = (tag) => new FakeNode(tag, document);
  const root = new FakeNode("body", document);
  document.addEventListener = (type, fn) => root.addEventListener(type, fn);
  const host = new FakeNode("div", document);
  const outside = new FakeNode("main", document);
  root.append(host, outside);
  const window = {};
  vm.runInNewContext(read("avatar_menu.js"), { window, document });
  const seen = { logout: 0, opened: 0 };
  const state = { theme };
  const menu = window.VansAvatarMenu.mount(host, {
    onLogout: () => { seen.logout += 1; },
    onOpen: () => { seen.opened += 1; },
    getTheme: () => state.theme,
    applyTheme: (next) => { state.theme = next; },
  });
  const one = (match) => host.all().find(match);
  return {
    document, host, outside, menu, seen, state, root,
    avatar: () => one((n) => n.getAttribute("aria-expanded") !== null),
    panel: () => one((n) => n.id === "avatarMenuPanel"),
    photo: () => one((n) => n.tag === "img"),
    button: (text) => one((n) => n.tag === "button" && n.textContent === text),
  };
}

const ADMIN = { name: "alex Chen", email: "alex@example.com", roles: ["student", "admin", "teacher"], picture_url: null };

test("the bar shows only the first letter, and the menu starts closed", () => {
  const p = page();
  p.menu.show(ADMIN);
  assert.equal(p.avatar().textContent, "A");
  assert.equal(p.panel().hidden, true);
  assert.equal(p.avatar().getAttribute("aria-expanded"), "false");
  assert.equal(p.avatar().getAttribute("aria-controls"), "avatarMenuPanel");
  assert.equal(p.avatar().getAttribute("aria-label"), "帳號選單：alex Chen");
});

test("the menu holds the name, the email, the roles, the Theme and 登出, in this order", () => {
  const p = page();
  p.menu.show(ADMIN);
  p.avatar().fire("click");
  assert.equal(p.panel().hidden, false);
  assert.equal(p.avatar().getAttribute("aria-expanded"), "true");
  assert.equal(p.panel().textContent, "alex Chenalex@example.com管理員老師學生外觀淺色深色登出");
});

for (const [roles, tags] of [[["student"], "學生"], [["teacher", "student"], "老師學生"], [["admin"], "管理員"]]) {
  test(`the roles ${roles} show as ${tags}`, () => {
    const p = page();
    p.menu.show({ name: "王", email: "w@example.com", roles });
    assert.equal(p.panel().textContent, `王w@example.com${tags}外觀淺色深色登出`);
  });
}

test("a nickname student sees no email", () => {
  const p = page();
  p.menu.show({ name: "小火龍", email: "nn.1.abc@nickname.invalid", roles: ["student"], picture_url: null });
  assert.equal(p.avatar().textContent, "小");
  assert.equal(p.panel().textContent, "小火龍學生外觀淺色深色登出");
});

test("the first character can be an emoji", () => {
  const p = page();
  p.menu.show({ ...ADMIN, name: "🦖恐龍" });
  assert.equal(p.avatar().textContent, "🦖");
});

test("the photo covers the letter only after it loads, and it sends no Referer", () => {
  const p = page();
  p.menu.show({ ...ADMIN, picture_url: "https://photos.example.com/a.png" });
  assert.equal(p.avatar().textContent, "A");
  assert.equal(p.photo().src, "https://photos.example.com/a.png");
  assert.equal(p.photo().referrerPolicy, "no-referrer");
  assert.equal(p.photo().alt, "");
  assert.equal(p.photo().hidden, true);
  p.photo().fire("load");
  assert.equal(p.photo().hidden, false);
});

test("a photo that does not load leaves the letter and no broken image", () => {
  const p = page();
  p.menu.show({ ...ADMIN, picture_url: "https://photos.example.com/gone.png" });
  p.photo().fire("error");
  assert.equal(p.photo(), undefined);
  assert.equal(p.avatar().textContent, "A");
});

test("a person without an address makes no photo request", () => {
  const p = page();
  p.menu.show(ADMIN);
  assert.equal(p.photo(), undefined);
});

test("a press outside closes the menu, and a press inside does not", () => {
  const p = page();
  p.menu.show(ADMIN);
  p.avatar().fire("click");
  p.panel().fire("pointerdown");
  assert.equal(p.panel().hidden, false);
  p.outside.fire("pointerdown");
  assert.equal(p.panel().hidden, true);
  assert.equal(p.avatar().getAttribute("aria-expanded"), "false");
});

test("Esc closes the menu and the focus goes back to the avatar", () => {
  const p = page();
  p.menu.show(ADMIN);
  p.avatar().fire("click");
  p.button("登出").focus();
  p.root.fire("keydown", { key: "Escape" });
  assert.equal(p.panel().hidden, true);
  assert.equal(p.document.activeElement, p.avatar());
});

test("Esc with the menu closed does not take the focus", () => {
  const p = page();
  p.menu.show(ADMIN);
  p.root.fire("keydown", { key: "Escape" });
  assert.equal(p.document.activeElement, null);
});

test("Tab out of the menu closes it, and Tab inside does not", () => {
  const p = page();
  p.menu.show(ADMIN);
  p.avatar().fire("click");
  p.avatar().fire("focusout", { relatedTarget: p.button("淺色") });
  assert.equal(p.panel().hidden, false);
  p.button("登出").fire("focusout", { relatedTarget: p.outside });
  assert.equal(p.panel().hidden, true);
});

test("the Theme choice shows the current Theme and changes it with the menu open", () => {
  const p = page({ theme: "dark" });
  p.menu.show(ADMIN);
  p.avatar().fire("click");
  assert.equal(p.button("深色").getAttribute("aria-pressed"), "true");
  p.button("淺色").fire("click");
  assert.equal(p.state.theme, "light");
  assert.equal(p.button("淺色").getAttribute("aria-pressed"), "true");
  assert.equal(p.button("深色").getAttribute("aria-pressed"), "false");
  assert.equal(p.panel().hidden, false);
});

test("登出 signs out one time, and an open tells the page", () => {
  const p = page();
  p.menu.show(ADMIN);
  p.avatar().fire("click");
  assert.equal(p.seen.opened, 1);
  p.button("登出").fire("click");
  assert.equal(p.seen.logout, 1);
});

test("a second show replaces the first, and clear removes the person from the page", () => {
  const p = page();
  p.menu.show(ADMIN);
  p.menu.show({ ...ADMIN, name: "王老師" });
  assert.equal(p.avatar().textContent, "王");
  assert.doesNotMatch(p.host.textContent, /alex Chen/);
  p.menu.clear();
  assert.equal(p.host.textContent, "");
  p.outside.fire("pointerdown");
  p.root.fire("keydown", { key: "Escape" });
});

for (const name of ["portal.html", "lobby_host.html"]) {
  test(`${name} has only the avatar menu for the person, and no 登入裝置`, () => {
    const html = read(name);
    const bar = html.slice(html.indexOf('<header class="site-nav">'), html.indexOf("</header>"));
    assert.match(bar, /id="avatarMenuHost"/);
    assert.match(html, /src="\/portal\/static\/avatar_menu\.js/);
    assert.doesNotMatch(bar, /登出|data-theme-toggle|navWho/);
    assert.doesNotMatch(html, /登入裝置|auth\/sessions/);
  });
}

test("the Lobby keeps 回 Portal in the bar", () => {
  const html = read("lobby_host.html");
  assert.match(html.slice(html.indexOf("<header"), html.indexOf("</header>")), /回 Portal/);
});
