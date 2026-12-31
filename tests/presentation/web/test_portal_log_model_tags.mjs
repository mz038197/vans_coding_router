import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const portalHtml = readFileSync(
  new URL("../../../src/presentation/fastapi/web/portal.html", import.meta.url),
  "utf8",
);
const portalCss = readFileSync(
  new URL("../../../src/presentation/fastapi/web/portal.css", import.meta.url),
  "utf8",
);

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

// The functions both logs share: the Personal API Key log table and the course live log.
function load() {
  const names = [
    "escapeHtml",
    "modelIdPrefix",
    "upstreamLogoHtml",
    "shortModelName",
    "modelNamesOf",
    "logModelName",
    "logModelTagHtml",
    "renderLogModel",
    "logResourceTypeOptionsHtml",
  ];
  const context = {};
  vm.createContext(context);
  vm.runInContext(names.map((name) => extractNamedFunction(portalHtml, name)).join("\n"), context);
  return context;
}

test("an OpenAI model shows the OpenAI logo and a short name, not the raw Model ID", () => {
  const { logModelTagHtml } = load();
  const html = logModelTagHtml({ model: "openai@gpt-transcribe" });
  assert.match(html, /class="upstream-logo upstream-logo-openai" role="img" aria-label="OpenAI"/);
  assert.match(html, /<span class="model-label-name">gpt-transcribe<\/span>/);
  assert.match(html, /title="openai@gpt-transcribe"/);
  assert.match(html, /class="tag log-model-tag"/);
});

test("each known upstream draws its own logo", () => {
  const { logModelTagHtml } = load();
  for (const [id, logo] of [
    ["anthropic@claude-haiku-5-5", "anthropic"],
    ["openrouter@z-ai/glm-5.3-flash", "openrouter"],
    ["ollama_cloud@deepseek-v4.1-flash:cloud", "ollama"],
  ]) {
    assert.match(logModelTagHtml({ model: id }), new RegExp(`upstream-logo-${logo}"`), id);
  }
});

test("a name the teacher gave the model wins over the short id", () => {
  const { logModelTagHtml, modelNamesOf } = load();
  const names = modelNamesOf([
    { provider: "anthropic", models: [{ id: "anthropic@claude-haiku-5-5", name: "Claude Haiku 5.5" }] },
  ]);
  const html = logModelTagHtml({ model: "anthropic@claude-haiku-5-5" }, names);
  assert.match(html, />Claude Haiku 5\.5</);
});

test("an upstream without a logo gets the default icon, named for screen readers, never raw text", () => {
  const { logModelTagHtml } = load();
  const html = logModelTagHtml({ model: "mystery@some-model" });
  assert.match(html, /class="upstream-logo upstream-logo-unknown" role="img" aria-label="mystery"/);
  assert.match(html, />some-model</);
  assert.doesNotMatch(html, /session-model-upstream/);
});

test("a router model with no upstream gets the router icon and a Chinese name", () => {
  const { logModelTagHtml } = load();
  const search = logModelTagHtml({ model: "web-search" });
  assert.match(search, /upstream-logo-router/);
  assert.match(search, />網路搜尋</);
  assert.match(logModelTagHtml({ model: "web-fetch" }), />網頁讀取</);
  assert.match(logModelTagHtml({ model: "vcr-auto" }), /upstream-logo-router[^]*>vcr-auto</);
  assert.match(logModelTagHtml({ model: "fake-model" }), /upstream-logo-router[^]*>fake-model</);
});

test("a log without a model has no tag", () => {
  const { logModelTagHtml } = load();
  assert.equal(logModelTagHtml({ model: "" }), "");
  assert.equal(logModelTagHtml({ model: null }), "");
});

test("an extra class is added to the tag for the course card", () => {
  const { logModelTagHtml } = load();
  assert.match(logModelTagHtml({ model: "openai@gpt-5" }, null, "course-card-log-model"), /class="tag log-model-tag course-card-log-model"/);
});

test("the log table cell shows the tag, then the Auto Tier name and confidence", () => {
  const { renderLogModel } = load();
  const html = renderLogModel({ model: "openai@gpt-5", tier_name: "難", tier_confidence: 0.8 });
  assert.match(html, /upstream-logo-openai[^]*>gpt-5</);
  assert.match(html, /<div class="hint">難 · 0\.80<\/div>/);
  assert.equal(renderLogModel({ model: "" }), "-");
});

test("the resource type filter lists every type the router sent, with 全部類型 first", () => {
  const { logResourceTypeOptionsHtml } = load();
  const html = logResourceTypeOptionsHtml(
    [{ key: "text", label: "文字對話" }, { key: "transcript", label: "語音轉文字（STT）" }],
    "transcript",
  );
  assert.equal(
    html,
    '<option value="">全部類型</option><option value="text">文字對話</option><option value="transcript" selected>語音轉文字（STT）</option>',
  );
});

test("the default and router icons have a style of their own", () => {
  assert.match(portalCss, /\.upstream-logo-unknown \{/);
  // The router icon is the route V as a mask, monochrome like the other logos (ADR 0045: colour means status).
  assert.match(portalCss, /\.upstream-logo-router \{ --logo: url\("data:image\/svg\+xml/);
});

test("both logs and the monitor have a resource type filter", () => {
  for (const id of ["myLogsResourceType", "monitorResourceType"]) {
    assert.match(portalHtml, new RegExp(`<select id="${id}"`), id);
  }
  assert.match(portalHtml, /course-card-log-type-/);
});

// The detail window of one log, with the elements that it fills.
function loadDetail() {
  const elements = {};
  const context = { document: { getElementById: (id) => (elements[id] ??= {}) }, lastPromptDetailAssistantText: "" };
  vm.createContext(context);
  const constants = portalHtml.match(/const VOICE_CONVERSATION_ENDPOINT[\s\S]*?const ENDPOINT_TAGS = \{[\s\S]*?\n    \};/)[0];
  const helpers = ["escapeHtml", "renderLogEndpointTag"].map((name) => extractNamedFunction(portalHtml, name));
  // One slice: the string '[{' in formatLogDetailContent breaks the brace count of extractNamedFunction.
  const detail = portalHtml.slice(
    portalHtml.indexOf("function formatLogDetailRole("),
    portalHtml.indexOf("async function copyPromptResponse("),
  );
  vm.runInContext([constants, ...helpers, detail].join("\n"), context);
  return { context, elements };
}

test("the detail of a Realtime Translation shows the original words, then the translation", () => {
  const { context, elements } = loadDetail();
  const messages = [
    { role: "user", content: "（語音，沒有開原文）" },
    { role: "assistant", content: "Good morning" },
  ];
  context.renderPromptDetail({ api_endpoint: "/v1/realtime/translations", messages });
  assert.match(elements.promptDetailContent.innerHTML, /沒有開原文[\s\S]*助手回覆[\s\S]*Good morning/);
  assert.match(elements.promptDetailMeta.innerHTML, /class="tag tag-endpoint-audio">realtime-translation</);
});

test("the detail of a Voice Conversation shows both sides in their order", () => {
  const { context, elements } = loadDetail();
  const messages = [
    { role: "user", content: "（語音，沒有開字幕）" },
    { role: "assistant", content: "第一答" },
    { role: "user", content: "<b>第二問</b>" },
    { role: "assistant", content: "第二答" },
  ];
  context.renderPromptDetail({ api_endpoint: "/v1/realtime/conversation", messages });
  const html = elements.promptDetailContent.innerHTML;
  assert.match(html, /沒有開字幕[\s\S]*第一答[\s\S]*&lt;b&gt;第二問[\s\S]*第二答/);
  assert.match(elements.promptDetailMeta.innerHTML, />voice-conversation</);
  assert.equal(elements.copyPromptResponseBtn.disabled, false);

  context.renderPromptDetail({ api_endpoint: "/v1/chat/completions", messages });
  assert.match(elements.promptDetailContent.innerHTML, /第二問[\s\S]*助手回覆[\s\S]*第一答/);
});

test("the detail shows inert attachment names and leaves an old image label alone", () => {
  const { context, elements } = loadDetail();
  context.renderPromptDetail({ messages: [
    { role: "user", content: "（圖片，未儲存）" },
    { role: "user", content: "print(1)", attachments: [{ kind: "file", name: "<b>.py" }, { kind: "image", name: "" }] },
  ] });
  const html = elements.promptDetailContent.innerHTML;
  assert.match(html, /（圖片，未儲存）[\s\S]*print\(1\)[\s\S]*fa-file-alt[\s\S]*&lt;b&gt;.py[\s\S]*fa-image[\s\S]*圖片/);
  assert.doesNotMatch(html, /<a |<button|<b>/);
});
