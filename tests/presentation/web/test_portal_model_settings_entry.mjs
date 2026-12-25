// The three entries of the model settings page, and the way back (VC-585, ADR 0122).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const web = "../../../src/presentation/fastapi/web/";
const read = (path) => readFileSync(new URL(web + path, import.meta.url), "utf8").replaceAll("\r\n", "\n");
const window = {};
const context = vm.createContext({ window, URLSearchParams });
for (const file of ["catalog.js", "tiers.js", "draft.js", "settings_file.js", "view.js", "tiers_view.js", "page.js"]) {
  vm.runInContext(read(`model_settings/${file}`), context);
}
const { page } = window.VansModelSettings;
const portalHtml = read("portal.html");

function functionOf(name) {
  const found = portalHtml.match(new RegExp(`    (?:async )?function ${name}\\([\\s\\S]*?\\n    }\\n`));
  assert.ok(found, `missing function ${name}`);
  return found[0];
}

const ENTRY_FUNCTIONS = ["openModelSettings", "openModelSettingsFromUrl", "modelSettingsPlace", "leaveModelSettings"];

// The functions of the Portal, with only the elements that they use. `tab` is the tab on the screen.
// `rows` are the settings buttons on the screen, as `<tab> <session id>`.
function portal({ search = "", tab = "inviteTab", selectedCourseId = "", rows = [], reload = async () => {} } = {}) {
  const seen = { shown: [], mounted: [], focused: [], reloaded: [], errors: [] };
  const classes = new Set();
  const body = { classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name) } };
  const host = { hidden: true, focus: () => seen.focused.push("page") };
  const elements = {
    modelSettingsPage: host,
    teacher: { classList: { contains: () => false } },
    courseSelect: { options: [{ value: "12" }], value: "", focus: () => seen.focused.push("courseSelect") },
  };
  const box = vm.createContext({
    window: { VansModelSettings: { page: { ...page, mount: (options) => seen.mounted.push(options) } } },
    location: { search, pathname: "/portal" },
    history: { replaceState: (_state, _title, url) => { box.location.search = url.includes("?") ? `?${url.split("?")[1]}` : ""; } },
    scrollTo() {},
    document: {
      getElementById: (id) => elements[id],
      querySelector(selector) {
        const row = selector.match(/^#(\w+) \.session-model-settings-btn\[data-session-id="(\d+)"\]$/);
        if (row && !rows.includes(`${row[1]} ${row[2]}`)) return null;
        return { focus: () => { seen.focused.push(selector); box.document.activeElement = selector; } };
      },
      body,
      activeElement: body,
    },
    api: async () => [],
    showTab: (id) => seen.shown.push(id),
    currentTeacherTabId: () => tab,
    reloadSessionViews: async (classId) => { seen.reloaded.push(classId); await reload(box); },
    showSessionError: (classId, message) => seen.errors.push([classId, message]),
    sessionDisplayName: (session) => session.name,
    formatLocalDateTime: (value) => value,
    teacherClasses: [{ id: 12, name: "我的班" }],
    adminData: { classes: { items: [{ id: 99, name: "別人的班" }] } },
    selectedCourseId,
    downloadTextFile() {},
    portalLeaving: false,
  });
  vm.runInContext(`let routerModelTemplate = ['old']; ${ENTRY_FUNCTIONS.map(functionOf).join("\n")}
    this.cached = () => routerModelTemplate;`, box);
  return { box, host, classes, ...seen };
}

const tabMarkup = (id) => portalHtml.split(`<div id="${id}"`)[1].split(/<div id="\w+Tab"/)[0];
const clickOf = (button) => button.match(/onclick="([^"]+)"/)[1];

/* ---------- The entries ---------- */

for (const [place, tab] of [["key", "keyTab"], ["course", "classTab"]]) {
  test(`the button 預設模型設定 of ${tab} opens the template, and the page goes back there`, () => {
    const [button] = tabMarkup(tab).match(/<button[^>]*open-model-template[^>]*>預設模型設定<\/button>/);
    const { box, host, shown, mounted, focused, classes } = portal();
    vm.runInContext(clickOf(button), box);
    assert.equal(box.location.search, `?model_settings=template/${place}`);
    assert.equal(host.hidden, false);
    assert.ok(classes.has("has-model-settings"));
    const [{ source, onLeave }] = mounted;
    assert.equal(source.isTemplate, true);
    onLeave();
    assert.deepEqual(shown, [tab]);
    assert.deepEqual(focused, ["page", `#${tab} .open-model-template`]);
    assert.equal(host.hidden, true);
    assert.equal(box.location.search, "");
    assert.equal(classes.size, 0);
    // The usage list reads the model names again, because the template can be new.
    assert.equal(box.cached(), null);
  });
}

test("the template opened from 我的課程 does not draw the course again, so a typed class name stays", () => {
  const { box, shown, mounted } = portal({ tab: "classTab" });
  box.openModelSettings("template/course");
  mounted[0].onLeave();
  assert.deepEqual(shown, []);
});

function rowCell(session) {
  const box = vm.createContext({
    sessionShelfModels: () => [], sessionAutoSelectionBadge: () => "", sessionModelChoiceLabel: () => "",
  });
  vm.runInContext(functionOf("sessionModelAllowlistCell"), box);
  return box.sessionModelAllowlistCell(12, session);
}

test("模型設定 on the row of a Class Session opens that Class Session", () => {
  const { box, mounted } = portal({ tab: "classTab", selectedCourseId: "12" });
  const [button] = rowCell({ id: 34 }).match(/<button[^>]*>模型設定<\/button>/);
  assert.match(button, /data-session-id="34"/);
  vm.runInContext(clickOf(button), box);
  assert.equal(box.location.search, "?model_settings=12/34");
  assert.ok(!mounted[0].source.isTemplate);
  assert.equal(mounted[0].source.title, "課堂模型設定");
});

/* ---------- The way back ---------- */

const settle = () => new Promise((resolve) => { setImmediate(resolve); });

test("back to the row: its list is new, the tab does not change, and the button has the focus", async () => {
  // The new list takes the focused button away.
  const reload = async (box) => { box.document.activeElement = box.document.body; };
  const { box, shown, mounted, focused, reloaded } = portal({ tab: "classTab", selectedCourseId: "12", rows: ["classTab 34"], reload });
  box.openModelSettings("12/34");
  mounted[0].onLeave();
  await settle();
  assert.deepEqual(shown, []);
  assert.deepEqual(reloaded, [12]);
  const button = '#classTab .session-model-settings-btn[data-session-id="34"]';
  assert.deepEqual(focused, ["page", button, button]);
});

test("the focus stays where the teacher went during the reload", async () => {
  const reload = async (box) => { box.document.activeElement = "courseSearch"; };
  const { box, mounted, focused } = portal({ tab: "classTab", selectedCourseId: "12", rows: ["classTab 34"], reload });
  box.openModelSettings("12/34");
  mounted[0].onLeave();
  await settle();
  assert.equal(focused.length, 2);
});

test("an admin goes back to the list of the admin, also for the class of another teacher", async () => {
  const { box, shown, mounted, focused, reloaded } = portal({ tab: "adminTab", rows: ["adminTab 7"] });
  box.openModelSettings("99/7");
  mounted[0].onLeave();
  await settle();
  assert.deepEqual(shown, []);
  assert.deepEqual(reloaded, [99]);
  assert.equal(focused[1], '#adminTab .session-model-settings-btn[data-session-id="7"]');
  assert.equal(box.modelSettingsPlace({ class_id: 99, name: "第一堂" }), "別人的班｜第一堂");
});

test("a list that cannot be read after the page says why", async () => {
  const reload = async () => { throw new Error("壞了"); };
  const { box, mounted, errors } = portal({ tab: "classTab", selectedCourseId: "12", reload });
  box.openModelSettings("12/34");
  mounted[0].onLeave();
  await settle();
  assert.deepEqual(errors, [[12, "壞了"]]);
});

test("the page opened from its address goes back to the course of that Class Session", () => {
  const { box, shown, mounted, focused } = portal({ search: "?model_settings=12/34" });
  box.openModelSettingsFromUrl();
  assert.ok(!mounted[0].source.isTemplate);
  mounted[0].onLeave();
  assert.deepEqual(shown, ["classTab"]);
  assert.deepEqual(focused, ["courseSelect"]);
});

test("the six-step wizard is gone", () => {
  assert.doesNotMatch(portalHtml, /wizard|editSessionChatModels|output_modalities/i);
  assert.doesNotMatch(read("portal.css"), /wizard|auto-tier|model-tier|model-editor|session-chat-models/);
});
