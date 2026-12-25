import assert from "node:assert/strict";
import { test } from "node:test";

import { pressUsage, student as studentWith } from "./portal_usage_table.mjs";

const FIRST = 11;
const SECOND = 12;

function usage(translations, seconds, knownUsd, marks = {}) {
  return { translations, sound_seconds: seconds, known_usd: knownUsd, unknown: 0, running: 0, ...marks };
}

function student(translation, sessions) {
  return studentWith({ realtime_translations: translation }, sessions);
}

async function cells(items, sessionId) {
  return (await pressUsage(items, sessionId)).column("即時口譯");
}

test("the column shows the minutes and the estimated cost, beside the Voice Conversations", async () => {
  const voice = { conversations: 1, known_usd: 0.5, unknown: 0, incomplete: 0, running: 0 };
  const table = await pressUsage([
    studentWith({ voice_conversations: voice, realtime_translations: usage(2, 750, 0.425) }),
  ]);
  assert.deepEqual(table.columns.slice(-2), ["語音對話金額（US$）", "即時口譯"]);
  assert.deepEqual(table.rows[0].slice(-2), ["0.5000", "12.5 分鐘 · US$0.4250"]);
});

test("a student with no translation shows a dash", async () => {
  assert.deepEqual(await cells([student(null)]), ["-"]);
});

test("one sitting shows only the translations of that sitting", async () => {
  const items = [
    student(usage(3, 180, 0.102), [
      { session_id: FIRST, realtime_translations: usage(2, 120, 0.068) },
      { session_id: SECOND, realtime_translations: null },
    ]),
  ];
  assert.deepEqual(await cells(items), ["3.0 分鐘 · US$0.1020"]);
  assert.deepEqual(await cells(items, FIRST), ["2.0 分鐘 · US$0.0680"]);
  assert.deepEqual(await cells(items, SECOND), ["-"]);
  assert.deepEqual(await cells(items, 99), ["-"]);
});

test("a cost without a price is unknown and not 0, and the minutes stay", async () => {
  assert.deepEqual(
    await cells([student(usage(2, 90, 0, { unknown: 2 })), student(usage(3, 150, 0.034, { unknown: 2 }))]),
    ["1.5 分鐘 · 金額未知", "2.5 分鐘 · US$0.0340 2 次未知"],
  );
});

test("the translations that run now are counted", async () => {
  assert.deepEqual(
    await cells([student(usage(2, 75, 0.0425, { running: 1 })), student(usage(2, 75, 0, { unknown: 2, running: 2 }))]),
    ["1.3 分鐘 · US$0.0425 1 次進行中", "1.3 分鐘 · 金額未知 2 次進行中"],
  );
});

test("less than one minute does not look like 0", async () => {
  assert.deepEqual(
    await cells([
      student(usage(1, 0.1, 0.0000567)),
      student(usage(1, 1, 0.000567)),
      student(usage(1, 59.9, 0.0339)),
      student(usage(1, 60, 0.034)),
    ]),
    [
      "不到 1 分鐘 · &lt;US$0.0001",
      "不到 1 分鐘 · US$0.0006",
      "不到 1 分鐘 · US$0.0339",
      "1.0 分鐘 · US$0.0340",
    ],
  );
});

test("a translation that has no sound yet shows 0", async () => {
  assert.deepEqual(await cells([student(usage(1, 0, 0, { running: 1 }))]), ["0 分鐘 · US$0.0000 1 次進行中"]);
});

test("the page says how the cost is estimated, and explains only the marks that the table shows", async () => {
  const estimate = "即時口譯金額是估計值，用送出的聲音長度計算，安靜的時間也算，包含「顯示原文」的費用；正式帳單以 OpenAI 為準。";
  const unknown = "未知：口譯或原文的模型沒有設定價格，沒有算進金額，分鐘數照樣計算。";
  const running = "進行中：口譯還沒結束，分鐘數和金額只算到目前為止。";
  const hint = async (...all) => (await pressUsage(all.map((one) => student(one)))).hints[1];
  assert.equal(await hint(null), estimate);
  assert.equal(await hint(usage(1, 60, 0, { unknown: 1 })), `${estimate} ${unknown}`);
  assert.equal(await hint(null, usage(1, 60, 0.034, { running: 1 })), `${estimate} ${running}`);
});

test("the marks of a translation do not change the text about the Voice Conversations", async () => {
  const { hints } = await pressUsage([student(usage(1, 60, 0, { unknown: 1, running: 1 }))]);
  assert.equal(hints[0], "語音對話金額是估計值，包含字幕費用；正式帳單以 OpenAI 為準。");
});
