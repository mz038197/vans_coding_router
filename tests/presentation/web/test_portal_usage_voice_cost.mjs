import assert from "node:assert/strict";
import { test } from "node:test";

import { pressUsage, student as studentWith } from "./portal_usage_table.mjs";

const FIRST = 11;
const SECOND = 12;
const COLUMN = "語音對話金額（US$）";

function cost(conversations, knownUsd, marks = {}) {
  return { conversations, known_usd: knownUsd, unknown: 0, incomplete: 0, running: 0, ...marks };
}

function student(voice, sessions) {
  return studentWith({ voice_conversations: voice }, sessions);
}

async function voiceCells(items, sessionId) {
  return (await pressUsage(items, sessionId)).column(COLUMN);
}

test("the usage table has a column for the cost of Voice Conversations", async () => {
  const table = await pressUsage([student(cost(2, 1.925))]);
  assert.deepEqual(table.columns, ["學生", "Email", "Prompt", "Completion", "Total", COLUMN, "即時口譯"]);
  assert.deepEqual(table.rows, [["小明", "ming@example.com", "10", "20", "30", "1.9250", "-"]]);
});

test("one sitting shows only the cost of that sitting", async () => {
  const items = [
    student(cost(3, 1.925), [
      { session_id: FIRST, prompt_tokens: 1, completion_tokens: 2, total_tokens: 3, voice_conversations: cost(2, 0.8) },
      { session_id: SECOND, prompt_tokens: 9, completion_tokens: 18, total_tokens: 27, voice_conversations: null },
    ]),
  ];
  assert.deepEqual((await pressUsage(items, FIRST)).rows, [["小明", "ming@example.com", "1", "2", "3", "0.8000", "-"]]);
  assert.deepEqual(await voiceCells(items, SECOND), ["-"]);
  assert.deepEqual(await voiceCells(items, 99), ["-"]);
});

test("a student with no Voice Conversation keeps the other columns", async () => {
  const table = await pressUsage([student(null)]);
  assert.deepEqual(table.rows, [["小明", "ming@example.com", "10", "20", "30", "-", "-"]]);
});

test("a cost without a price is unknown and not 0", async () => {
  const voice = await voiceCells([student(cost(2, 0, { unknown: 2 }))]);
  assert.deepEqual(voice, ["未知"]);
});

test("known, unknown, incomplete and running show together", async () => {
  const voice = await voiceCells([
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
  const voice = await voiceCells([student(cost(1, 0.00002))]);
  assert.deepEqual(voice, ["&lt;0.0001"]);
});

test("the page says that the cost is an estimate", async () => {
  const { hints } = await pressUsage([student(null)]);
  assert.equal(hints[0], "語音對話金額是估計值，包含字幕費用；正式帳單以 OpenAI 為準。");
});

test("the page explains only the marks that the table shows", async () => {
  const meanings = async (...costs) => {
    const { hints } = await pressUsage(costs.map((voice) => student(voice)));
    return [...hints[0].matchAll(/(\S+?)：/g)].map((m) => m[1]);
  };
  assert.deepEqual(await meanings(cost(1, 0, { unknown: 1 })), ["未知"]);
  assert.deepEqual(await meanings(cost(1, 0.5, { incomplete: 1 }), null, cost(1, 0.5, { running: 1 })), ["不完整", "進行中"]);
});
