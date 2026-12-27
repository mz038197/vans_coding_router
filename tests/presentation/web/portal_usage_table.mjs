// The usage table of the Portal, as the teacher sees it after a press on 用量.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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

export function student(usage, sessions = []) {
  return {
    user_id: 1, name: "小明", email: "ming@example.com",
    prompt_tokens: 10, completion_tokens: 20, total_tokens: 30, request_count: 2,
    voice_conversations: null, realtime_translations: null, ...usage, sessions,
  };
}

// The teacher picks a class and maybe one sitting, and presses 用量.
export async function pressUsage(items, sessionId = null) {
  const elements = { monitorClassId: { value: "7" }, logs: {}, logsHint: {} };
  const context = {
    document: { getElementById: (id) => elements[id] },
    api: async (url) => {
      assert.equal(url, "/teacher/classes/7/usage");
      return { items };
    },
    getSelectedMonitorSessionId: () => sessionId,
    monitorSessions: [],
    monitorResultVersion: 0,
    monitorSessionOptionLabel: () => "第一堂",
    showLogsError: (message) => assert.fail(message),
  };
  vm.createContext(context);
  for (const name of ["escapeHtml", "filterUsageBySession", "usdHtml", "relayedUsageHtml", "voiceConversationCostHtml", "realtimeTranslationUsageHtml", "renderUsageTable", "loadUsage"]) {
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
  // What the page says below the table, one paragraph for each feature.
  const hints = cells("p");
  const column = (name) => rows.map((row) => row[columns.indexOf(name)]);
  return { columns, rows, column, hints };
}
