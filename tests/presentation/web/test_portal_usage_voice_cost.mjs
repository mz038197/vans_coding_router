import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const portalHtml = readFileSync(
  new URL("../../../src/presentation/fastapi/web/portal.html", import.meta.url),
  "utf8",
);

function extractNamedFunction(source, name) {
  const at = source.indexOf(`function ${name}(`);
  if (at < 0) throw new Error(`missing function ${name}`);
  const brace = source.indexOf("{", source.indexOf(")", at));
  let depth = 0;
  for (let i = brace; i < source.length; i += 1) {
    if (source[i] === "{") depth += 1;
    else if (source[i] === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(source.slice(at - 6, at) === "async " ? at - 6 : at, i + 1);
    }
  }
  throw new Error(`unclosed function ${name}`);
}

const FIRST = 11;
const SECOND = 12;

function cost(conversations, knownUsd, marks = {}) {
  return { conversations, known_usd: knownUsd, unknown: 0, incomplete: 0, running: 0, ...marks };
}

function student(voice, sessions = [], fields = {}) {
  return {
    user_id: 1, name: "小明", email: "ming@example.com",
    prompt_tokens: 10, completion_tokens: 20, total_tokens: 30, request_count: 2,
    voice_conversations: voice, sessions, ...fields,
  };
}

// The teacher picks a class and maybe one sitting, and presses 用量.
async function pressUsage(items, sessionId = null) {
  const elements = { monitorClassId: { value: "7" }, logs: {}, logsHint: {} };
  const context = {
    document: { getElementById: (id) => elements[id] },
    api: async (url) => {
      assert.equal(url, "/teacher/classes/7/usage");
      return { items };
    },
    getSelectedMonitorSessionId: () => sessionId,
    monitorSessions: [],
    monitorSessionOptionLabel: () => "第一堂",
    showLogsError: (message) => assert.fail(message),
  };
  vm.createContext(context);
  for (const name of ["escapeHtml", "filterUsageBySession", "voiceConversationCostHtml", "renderUsageTable", "loadUsage"]) {
    vm.runInContext(extractNamedFunction(portalHtml, name), context);
  }
  await context.loadUsage();
  const html = elements.logs.innerHTML;
  const text = (cell) => cell.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
  const cells = (tag) => [...html.matchAll(new RegExp(`<${tag}\\b[^>]*>([\\s\\S]*?)</${tag}>`, "g"))].map((m) => text(m[1]));
  const columns = cells("th");
  const values = cells("td");
  const rows = [];
  for (let i = 0; i < values.length; i += columns.length) rows.push(values.slice(i, i + columns.length));
  return { columns, rows, voice: rows.map((row) => row.at(-1)), text: text(html) };
}

test("the usage table has a column for the cost of Voice Conversations", async () => {
  const table = await pressUsage([student(cost(2, 1.925))]);
  assert.deepEqual(table.columns, ["學生", "Email", "Prompt", "Completion", "Total", "語音對話金額（US$）"]);
  assert.deepEqual(table.rows, [["小明", "ming@example.com", "10", "20", "30", "1.9250"]]);
});

test("one sitting shows only the cost of that sitting", async () => {
  const items = [
    student(cost(3, 1.925), [
      { session_id: FIRST, prompt_tokens: 1, completion_tokens: 2, total_tokens: 3, voice_conversations: cost(2, 0.8) },
      { session_id: SECOND, prompt_tokens: 9, completion_tokens: 18, total_tokens: 27, voice_conversations: null },
    ]),
  ];
  assert.deepEqual((await pressUsage(items, FIRST)).rows, [["小明", "ming@example.com", "1", "2", "3", "0.8000"]]);
  assert.deepEqual((await pressUsage(items, SECOND)).voice, ["-"]);
  assert.deepEqual((await pressUsage(items, 99)).voice, ["-"]);
});

test("a student with no Voice Conversation keeps the other columns", async () => {
  const table = await pressUsage([student(null)]);
  assert.deepEqual(table.rows, [["小明", "ming@example.com", "10", "20", "30", "-"]]);
});

test("a cost without a price is unknown and not 0", async () => {
  const { voice } = await pressUsage([student(cost(2, 0, { unknown: 2 }))]);
  assert.deepEqual(voice, ["未知"]);
});

test("known, unknown, incomplete and running show together", async () => {
  const { voice } = await pressUsage([
    student(cost(2, 0.0072056, { unknown: 1 })),
    student(cost(1, 0.1, { unknown: 1 })),
    student(cost(2, 0, { unknown: 1 })),
    student(cost(1, 0.5, { incomplete: 1 })),
    student(cost(1, 0, { unknown: 1, incomplete: 1 })),
    student(cost(1, 0, { running: 1 })),
    student(cost(6, 0.5, { unknown: 3, incomplete: 2, running: 1 })),
  ]);
  assert.deepEqual(voice, [
    "0.0072 1 次未知",
    "0.1000 1 次未知",
    "0.0000 1 次未知",
    "0.5000 1 次不完整",
    "未知 1 次不完整",
    "0.0000 1 次進行中",
    "0.5000 3 次未知 2 次不完整 1 次進行中",
  ]);
});

test("a very small cost does not look like 0", async () => {
  const { voice } = await pressUsage([student(cost(1, 0.00002))]);
  assert.deepEqual(voice, ["&lt;0.0001"]);
});

test("the page says that the cost is an estimate", async () => {
  const { text } = await pressUsage([student(null)]);
  assert.ok(text.endsWith("語音對話金額是估計值，包含字幕費用；正式帳單以 OpenAI 為準。"), text);
});

test("the page explains only the marks that the table shows", async () => {
  const meanings = async (...costs) => {
    const { text } = await pressUsage(costs.map((voice) => student(voice)));
    return [...text.split("以 OpenAI 為準。")[1].matchAll(/(\S+?)：/g)].map((m) => m[1]);
  };
  assert.deepEqual(await meanings(cost(1, 0, { unknown: 1 })), ["未知"]);
  assert.deepEqual(await meanings(cost(1, 0.5, { incomplete: 1 }), null, cost(1, 0.5, { running: 1 })), ["不完整", "進行中"]);
});
