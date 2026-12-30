// The whole Portal page for a test: portal.html with its own script, over a small DOM and a server
// that the test gives. A test reads what a person sees and does what a person does.
//
//   const page = await openPortal({ respond: (method, path, body) => json });
//   await page.press("我的課程");             // a button that is on the page, by its text
//   await page.choose("teacherSelect", 5);  // a select, by its id
//   page.text("courseDetail");              // the visible text
//
// respond() can return a promise (a late answer), or throw httpError(status, detail).
import { readFileSync } from "node:fs";
import vm from "node:vm";

const portalHtml = readFileSync(
  new URL("../../../src/presentation/fastapi/web/portal.html", import.meta.url),
  "utf8",
);
const readWeb = (name) => readFileSync(new URL(`../../../src/presentation/fastapi/web/${name}`, import.meta.url), "utf8");
const MODEL_SETTINGS_FILES = ["catalog.js", "tiers.js", "draft.js", "settings_file.js", "view.js", "tiers_view.js", "page.js"];
const VOID_TAGS = new Set(["input", "br", "img", "link", "meta", "hr", "path", "rect", "animate"]);
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'", "#039": "'" };
const decode = (text) => text.replace(/&(#?\w+);/g, (all, name) => ENTITIES[name] ?? all);

export function httpError(status, detail) {
  return Object.assign(new Error(detail), { status });
}

class Node {
  constructor(tag, attrs = {}) {
    Object.assign(this, { tag, tagName: tag.toUpperCase(), attrs, childNodes: [], parentNode: null, listeners: {}, style: {} });
    this.dataset = Object.fromEntries(Object.entries(attrs).filter(([name]) => name.startsWith("data-"))
      .map(([name, value]) => [name.slice(5).replace(/-(\w)/g, (_, letter) => letter.toUpperCase()), value]));
    const names = () => new Set((this.attrs.class || "").split(/\s+/).filter(Boolean));
    const save = (set) => { this.attrs.class = [...set].join(" "); };
    this.classList = {
      contains: (name) => names().has(name),
      add: (...added) => save(new Set([...names(), ...added])),
      remove: (...gone) => save(new Set([...names()].filter((name) => !gone.includes(name)))),
      toggle: (name, on = !names().has(name)) => {
        if (on) this.classList.add(name);
        else this.classList.remove(name);
        return on;
      },
    };
  }

  get id() { return this.attrs.id; }
  get hidden() { return "hidden" in this.attrs; }
  set hidden(on) { if (on) this.attrs.hidden = ""; else delete this.attrs.hidden; }
  get className() { return this.attrs.class || ""; }
  set className(value) { this.attrs.class = value; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  focus() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
  get isConnected() { return this.closest("body") !== null; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 0, height: 0, bottom: 0, right: 0 }; }

  appendChild(node) { return this.insertBefore(node, null); }
  insertBefore(node, before) {
    if (node.parentNode) node.parentNode.childNodes = node.parentNode.childNodes.filter((child) => child !== node);
    const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
    this.childNodes.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }

  set innerHTML(html) {
    this.childNodes = [];
    delete this.typed;
    let parent = this;
    for (const [token, , closing, tag, attrText] of String(html).matchAll(/(<!--[^]*?-->)|<(\/?)([a-zA-Z][\w-]*)((?:"[^"]*"|'[^']*'|[^>"'])*)>|[^<]+/g)) {
      if (token.startsWith("<!--")) continue;
      if (!tag) {
        parent.childNodes.push(decode(token));
      } else if (closing) {
        let open = parent;
        while (open !== this && open.tag !== tag) open = open.parentNode;
        if (open !== this) parent = open.parentNode;
      } else {
        const attrs = {};
        for (const [, name, , double, single] of attrText.matchAll(/([^\s=/"']+)(=(?:"([^"]*)"|'([^']*)'))?/g)) {
          attrs[name] = decode(double ?? single ?? "");
        }
        const node = parent.appendChild(new Node(tag, attrs));
        if (!VOID_TAGS.has(tag) && !attrText.endsWith("/")) parent = node;
      }
    }
  }
  set outerHTML(html) {
    const parent = this.parentNode;
    const holder = new Node("div");
    holder.innerHTML = html;
    for (const child of holder.elements().filter((node) => node.parentNode === holder)) parent.insertBefore(child, this);
    parent.childNodes = parent.childNodes.filter((child) => child !== this);
  }
  get textContent() { return this.childNodes.map((child) => (typeof child === "string" ? child : child.textContent)).join(""); }
  set textContent(value) { this.childNodes = value === "" ? [] : [String(value)]; }

  get options() { return this.elements().filter((node) => node.tag === "option"); }
  get value() {
    if (this.tag === "option") return this.attrs.value ?? this.textContent;
    if (this.tag !== "select") return this.typed ?? this.attrs.value ?? "";
    if (this.typed !== undefined) return this.typed;
    return (this.options.find((option) => "selected" in option.attrs) || this.options[0])?.value ?? "";
  }
  set value(value) {
    const text = String(value);
    this.typed = this.tag !== "select" || this.options.some((option) => option.value === text) ? text : "";
  }

  elements() { return this.childNodes.flatMap((child) => (typeof child === "string" ? [] : [child, ...child.elements()])); }
  matches(selector) {
    return selector.split(",").some((one) => {
      const parts = one.trim().split(/\s+/);
      const own = parts.pop();
      if (!this.matchesOne(own)) return false;
      let at = this.parentNode;
      while (parts.length) {
        while (at && !at.matchesOne(parts.at(-1))) at = at.parentNode;
        if (!at) return false;
        parts.pop();
        at = at.parentNode;
      }
      return true;
    });
  }
  matchesOne(selector) {
    return [...selector.matchAll(/^\*|^[\w-]+|#[\w-]+|\.[\w-]+|\[([\w-]+)(?:="([^"]*)")?\]/g)].every(([part, name, value]) => {
      if (part === "*") return true;
      if (part[0] === "#") return this.id === part.slice(1);
      if (part[0] === ".") return this.classList.contains(part.slice(1));
      if (part[0] === "[") return name in this.attrs && (value === undefined || this.attrs[name] === value);
      return this.tag === part;
    });
  }
  querySelectorAll(selector) { return this.elements().filter((node) => node.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  closest(selector) { return this.matches(selector) ? this : this.parentNode?.closest?.(selector) ?? null; }

  // The rule at the top of model_settings/page.css: the model settings page takes the place of the rest.
  get isCovered() {
    if (!this.matches(".has-model-settings .teacher-menu-button, .has-model-settings .page-main *")) return false;
    if (this.classList.contains("teacher-menu-button")) return true;
    return this.parentNode.classList.contains("page-main") && !this.matches(".model-settings, .portal-session-notice");
  }
  get isHidden() { return Boolean(this.hidden) || this.classList.contains("hidden") || this.isCovered; }
  get shown() {
    for (let at = this; at; at = at.parentNode) if (at.isHidden) return false;
    return true;
  }
  shownText() {
    if (this.isHidden) return "";
    return this.childNodes.map((child) => (typeof child === "string" ? child : child.shownText())).join(" ");
  }
}

function memoryStorage() {
  const kept = new Map();
  return { kept, getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, String(value)), removeItem: (key) => kept.delete(key) };
}

// `search` is the query of the address, such as "?model_settings=12/34".
export async function openPortal({ respond, confirm = () => true, search = "" }) {
  const root = new Node("html");
  root.innerHTML = portalHtml.slice(portalHtml.indexOf("<body>"), portalHtml.lastIndexOf("  <script>"));
  const script = portalHtml.slice(portalHtml.lastIndexOf("  <script>") + "  <script>".length, portalHtml.lastIndexOf("</script>"));
  const requests = [];
  const alerts = [];
  const tools = new Map();
  const sizeObservers = [];
  const documentListeners = [];
  const intervals = new Map();
  let clock = 0;
  let lastInterval = 0;
  root.style.setProperty = (name, value) => { root.style[name] = value; };
  const document = {
    documentElement: root,
    body: root.querySelector("body"),
    activeElement: null,
    hidden: false,
    addEventListener(type, listener) { documentListeners.push({ type, listener }); },
    removeEventListener() {},
    createElement: (tag) => new Node(tag),
    getElementById: (id) => root.elements().find((node) => node.id === id) ?? null,
    querySelector: (selector) => root.querySelector(selector),
    querySelectorAll: (selector) => root.querySelectorAll(selector),
    modelContext: { registerTool: (tool) => tools.set(tool.name, tool) },
  };
  const context = {
    document,
    location: { pathname: "/portal", search, replace() {}, reload() {} },
    history: { replaceState: (_state, _title, url) => { context.location.search = url.includes("?") ? url.slice(url.indexOf("?")) : ""; } },
    scrollTo() {},
    addEventListener() {},
    AbortController,
    navigator: { userAgent: "Test", platform: "Test" },
    localStorage: memoryStorage(),
    sessionStorage: memoryStorage(),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    ResizeObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(node) { sizeObservers.push({ node, callback: this.callback }); }
      disconnect() {}
    },
    VansAvatarMenu: { mount: () => ({ show() {}, clear() {} }) },
    confirm,
    alert: (message) => alerts.push(message),
    // The timers of the page do not run by themselves: the test moves the clock with advance().
    setInterval(callback, every) {
      lastInterval += 1;
      intervals.set(lastInterval, { callback, every, next: clock + every });
      return lastInterval;
    },
    clearInterval: (id) => { intervals.delete(id); },
    cancelAnimationFrame() {},
    setTimeout, clearTimeout, URLSearchParams, URL, console, performance,
    async fetch(url, options = {}) {
      const method = options.method || "GET";
      const body = options.body ? JSON.parse(options.body) : undefined;
      requests.push({ method, path: url, body });
      try {
        const answer = JSON.stringify((await respond(method, url, body)) ?? {});
        return { ok: true, status: 200, text: async () => answer, json: async () => JSON.parse(answer) };
      } catch (error) {
        if (!error.status) throw error;
        const answer = JSON.stringify({ detail: error.message });
        return { ok: false, status: error.status, statusText: "", text: async () => answer, json: async () => JSON.parse(answer) };
      }
    },
  };
  context.window = context;
  context.globalThis = context;
  vm.createContext(context);
  vm.runInContext(readFileSync(new URL("../../../src/presentation/fastapi/web/portal_webmcp.js", import.meta.url), "utf8"), context);
  for (const name of MODEL_SETTINGS_FILES) vm.runInContext(readWeb(`model_settings/${name}`), context);
  vm.runInContext(script, context);

  // Every answer that is ready now is on the page after this.
  const settle = async () => { for (let turn = 0; turn < 5; turn += 1) await new Promise((done) => setImmediate(done)); };
  const element = (id) => {
    const found = document.getElementById(id);
    if (!found) throw new Error(`no #${id} on the page`);
    return found;
  };
  const fire = async (node, code) => {
    context.eventTarget = node;
    vm.runInContext(`(function () { ${code} }).call(eventTarget)`, context);
    await settle();
  };
  const buttons = (text) => root.querySelectorAll("button").filter((node) => node.shown && node.textContent.trim() === text);

  const pressNode = async (button) => {
    if (button.attrs.onclick) return fire(button, button.attrs.onclick);
    for (let at = button; at; at = at.parentNode) {
      for (const listener of at.listeners.click || []) listener({ target: button });
    }
    return settle();
  };

  await settle();
  return {
    requests,
    alerts,
    tools,
    search: () => context.location.search,
    storage: [context.localStorage, context.sessionStorage],
    settle,
    element,
    isShown: (id) => Boolean(document.getElementById(id)?.shown),
    hasButton: (text) => buttons(text).length > 0,
    text: (id) => (element(id).shown ? element(id).shownText().replace(/\s+/g, " ").trim() : ""),
    options: (id) => element(id).options.map((option) => option.textContent.trim()),
    selected: (id) => element(id).options.find((option) => option.value === element(id).value)?.textContent.trim() ?? "",
    type: (id, value) => { element(id).value = value; },
    // This DOM has no layout: the test gives the height, and the page hears about it.
    resize(id, height) {
      element(id).offsetHeight = height;
      for (const { node, callback } of sizeObservers) if (node === element(id)) callback();
    },
    // Let this many seconds pass for the timers of the page.
    async advance(seconds) {
      const end = clock + seconds * 1000;
      for (;;) {
        const [due] = [...intervals.values()].filter(({ next }) => next <= end).sort((a, b) => a.next - b.next);
        if (!due) break;
        clock = due.next;
        due.next += due.every;
        due.callback();
        await settle();
      }
      clock = end;
    },
    // The person goes to another browser tab (true), or comes back to this one (false).
    async setHidden(hidden) {
      document.hidden = hidden;
      for (const { type, listener } of documentListeners) if (type === "visibilitychange") listener();
      await settle();
    },
    cssVariable: (name) => root.style[name] ?? "",
    // The page hears that the person typed in this field.
    input: (id) => fire(element(id), element(id).attrs.oninput),
    async press(text) {
      const [button] = buttons(text);
      if (!button) throw new Error(`no button ${text} on the page`);
      return pressNode(button);
    },
    // For a text that more than one button has.
    pressNode,
    async choose(id, value) {
      const select = element(id);
      if (!select.shown) throw new Error(`#${id} is not on the page`);
      select.value = value;
      if (select.value !== String(value)) throw new Error(`#${id} has no option ${value}`);
      return fire(select, select.attrs.onchange);
    },
    // Load the sign-in data again, as the page does after it changes something.
    refresh: () => fire(root, "refresh()"),
  };
}
