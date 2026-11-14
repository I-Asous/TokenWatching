import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { buildSync } from "esbuild";

const require = createRequire(import.meta.url);
const compile = (entry, external) => buildSync({ entryPoints: [new URL(entry, import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false, external }).outputFiles[0].text;
const hookCode = compile("../src/hooks/useAuditIssueStats.ts", ["react", "@clerk/chrome-extension"]);
const statsCode = compile("../src/pages/Stats.tsx", ["react", "@clerk/chrome-extension", "chart.js", "chart.js/auto",
  "react-chartjs-2", "../api", "../hooks/usePreferences", "../hooks/useAuditIssueStats", "../components/AuditIssueChart"]);

function runtime() {
  const state = [];
  const effects = new Map();
  let cursor = 0;
  let pending = [];
  const react = { ...React,
    useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = typeof initial === "function" ? initial() : initial;
      return [state[index], (value) => { state[index] = typeof value === "function" ? value(state[index]) : value; }];
    },
    useEffect(callback, deps) {
      const index = cursor++;
      const previous = effects.get(index);
      if (!previous || deps.some((dep, offset) => !Object.is(dep, previous.deps[offset]))) {
        pending.push(() => {
          previous?.cleanup?.();
          effects.set(index, { deps, cleanup: callback() });
        });
      }
    },
  };
  return { react,
    render(callback) {
      cursor = 0;
      const result = callback();
      const work = pending;
      pending = [];
      work.forEach((effect) => effect());
      return result;
    },
    unmount() { for (const effect of effects.values()) effect.cleanup?.(); },
  };
}
function load(code, imports) {
  const compiled = { exports: {} };
  new Function("module", "exports", "require", code)(compiled, compiled.exports, (name) => imports[name] ?? require(name));
  return compiled.exports;
}
const settle = () => new Promise((resolve) => setImmediate(resolve));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((accept, fail) => { resolve = accept; reject = fail; });
  return { promise, resolve, reject };
};
const start = Date.parse("2026-11-13T00:00:00Z");
const end = Date.parse("2026-11-14T00:00:00Z");
const audit = (id, ownerId = "account-a") => ({ id, ownerId, createdAt: "2026-11-13T12:00:00Z", prompt: "Example", target: "chatgpt",
  result: { promptTypes: [], auditResult: { issues: ["Wordiness"], severity: "Low", token_count: 10, estimatedCost: 0 } } });

function auditHook(get) {
  const app = runtime();
  let userId = "account-a";
  let records = [];
  const keys = [];
  const listeners = new Set();
  globalThis.window = new EventTarget();
  globalThis.chrome = { storage: { local: { get: async (key) => { keys.push(key); return get(key); } },
    onChanged: { addListener: (listener) => listeners.add(listener), removeListener: (listener) => listeners.delete(listener) } } };
  const { useAuditIssueStats } = load(hookCode, { react: app.react,
    "@clerk/chrome-extension": { useAuth: () => ({ userId }) } });
  return { keys,
    render: () => app.render(() => useAuditIssueStats(records, start, end)),
    account: (value) => { userId = value; records = []; },
    prompts: (value) => { records = value; },
    changed: (changes, area = "local") => { for (const listener of listeners) listener(changes, area); },
    unmount: app.unmount,
  };
}

test("the hook reads the same local audit History key and ignores separate capture-log changes", async () => {
  let stored = [audit("saved")];
  const app = auditHook(async (key) => ({ [key]: stored }));
  app.prompts([{ org_prompt_id: 1, org_prompt_input_time: "2026-11-13T10:00:00Z", audit_issues: null }]);
  assert.equal(app.render().loading, true);
  await settle();
  let stats = app.render();
  assert.equal(stats.auditOnlyCount, 1);
  assert.equal(stats.missingOptimizationCount, 1);
  assert.deepEqual(app.keys, ["auditHistory:account-a"]);
  app.changed({ "auditIssueStats:account-a": {} });
  assert.equal(app.keys.length, 1);
  stored = [];
  app.changed({ "auditHistory:account-a": {} });
  assert.equal(app.render().loading, true);
  await settle();
  stats = app.render();
  assert.equal(stats.auditOnlyCount, 0, "A deleted History entry no longer contributes");
  assert.equal(stats.historyEntryCount, 1);
  app.unmount();
});

test("failed local History reads finish loading and report incomplete counts; retry clears the error", async () => {
  let failed = true;
  const app = auditHook(async (key) => {
    if (failed) throw new Error("Storage unavailable");
    return { [key]: [audit("saved")] };
  });
  app.render();
  await settle();
  let stats = app.render();
  assert.equal(stats.loading, false);
  assert.match(stats.error, /Could not load local audit history/);
  assert.equal(stats.auditCount, 0);
  failed = false;
  window.dispatchEvent(new Event("prompt-history-updated"));
  await settle();
  stats = app.render();
  assert.equal(stats.error, "");
  assert.equal(stats.auditCount, 1);
  app.unmount();
});

test("account switches hide old local History immediately and discard its delayed load", async () => {
  const a = deferred();
  const b = deferred();
  const app = auditHook((key) => key.endsWith("account-a") ? a.promise : b.promise);
  app.render();
  app.account("account-b");
  assert.equal(app.render().auditCount, 0);
  a.resolve({ "auditHistory:account-a": [audit("a")] });
  await settle();
  assert.equal(app.render().auditCount, 0);
  b.resolve({ "auditHistory:account-b": [audit("b", "account-b")] });
  await settle();
  assert.equal(app.render().auditCount, 1);
  app.account(null);
  const loggedOut = app.render();
  assert.equal(loggedOut.auditCount, 0);
  assert.equal(loggedOut.loading, false);
  assert.deepEqual(app.keys, ["auditHistory:account-a", "auditHistory:account-b"]);
  app.unmount();
});

test("newer local History refreshes win when reads finish out of order", async () => {
  const first = deferred();
  const second = deferred();
  let calls = 0;
  const app = auditHook(() => ++calls === 1 ? first.promise : second.promise);
  app.render();
  window.dispatchEvent(new Event("prompt-history-updated"));
  second.resolve({ "auditHistory:account-a": [] });
  await settle();
  first.resolve({ "auditHistory:account-a": [audit("deleted")] });
  await settle();
  const stats = app.render();
  assert.equal(stats.loading, false);
  assert.equal(stats.auditCount, 0);
  app.unmount();
});

function statsPage(preferences = null) {
  const app = runtime();
  let userId = "account-a";
  const requests = [];
  const snapshots = [];
  const ChartView = () => null;
  const api = (path) => { const request = { path, ...deferred() }; requests.push(request); return request.promise; };
  const Stats = load(statsCode, { react: app.react,
    "@clerk/chrome-extension": { useAuth: () => ({ userId }) },
    "chart.js": { Chart: { defaults: { font: {} } } }, "chart.js/auto": {}, "react-chartjs-2": { Bar: () => null },
    "../api": { useApi: () => api }, "../hooks/usePreferences": { usePreferences: () => preferences },
    "../hooks/useAuditIssueStats": { useAuditIssueStats: (records, periodStart, periodEnd) => {
      snapshots.push({ records, periodStart, periodEnd });
      return { counts: [], auditCount: 0, missingOptimizationCount: records.length, loading: false, error: "" };
    } }, "../components/AuditIssueChart": ChartView,
  }).default;
  globalThis.window = new EventTarget();
  const nodes = (node) => !node || typeof node !== "object" ? [] : Array.isArray(node)
    ? node.flatMap(nodes) : [node, ...nodes(node.props?.children)];
  return { requests, snapshots,
    render: () => nodes(app.render(Stats)).find((node) => node.type === ChartView).props,
    page: () => nodes(app.render(Stats)),
    account: (value) => { userId = value; }, unmount: app.unmount,
  };
}

test("overall cost savings use each model's configured rate across History, independently of the selected period", async () => {
  const app = statsPage({ inputTokenPrices: { chatgpt: 0.01, claude: 0.02 } });
  app.render();
  const saved = (id, date, target, tokens) => ({ org_prompt_id: id, org_prompt_input_time: date,
    org_prompt_tokens: 5000, tokens_saved: tokens, target });
  const today = new Date().toISOString();
  app.requests[0].resolve([
    saved(1, today, "chatgpt", 100),
    saved(2, "2000-01-01T12:00:00Z", "claude", 2000),
    saved(3, today, "unknown-model", 9000),
    saved(4, today, "chatgpt", null),
  ]);
  await settle();
  const textOf = (node) => node == null ? "" : typeof node !== "object" ? String(node)
    : Array.isArray(node) ? node.map(textOf).join("") : textOf(node.props?.children);
  const costs = () => app.page().filter((node) => node.type === "section"
    && node.props.className.includes("activity-card-cost")).map(textOf);
  const week = costs();
  assert.equal(week.length, 2);
  assert.match(week[0], /Estimated Cost Saved\$0\.0011 of 3 prompts/);
  assert.match(week[1], /Overall Estimated Cost Saved\$0\.0412 of 4 prompts/);
  const monthButton = app.page().find((node) => node.type === "button" && node.props.children === "Month");
  monthButton.props.onClick();
  const monthInput = app.page().find((node) => node.type === "input" && node.props.type === "month");
  monthInput.props.onChange({ target: { value: "2000-01" } });
  const january = costs();
  assert.match(january[0], /Estimated Cost Saved\$0\.041 of 1 prompts/);
  assert.equal(january[1], week[1], "Changing the selected period does not change overall savings");
  app.unmount();
});

test("Stats forwards its actual saved API History rows and refreshes after deletion", async () => {
  const app = statsPage();
  assert.equal(app.render().loading, true);
  const saved = { org_prompt_id: 1, org_prompt_input_time: "2020-01-01T12:00:00Z", audit_issues: ["Wordiness"] };
  const missing = { ...saved, org_prompt_id: 2, audit_issues: null };
  app.requests[0].resolve([saved, missing, { ...saved, org_prompt_id: 3, user_id: "account-b" }]);
  await settle();
  const chart = app.render();
  assert.deepEqual(app.snapshots.at(-1).records, [saved, missing]);
  assert.equal(app.snapshots.at(-1).records[0], saved, "Existing saved rows reach the hook directly");
  assert.equal(chart.missingOptimizationCount, 2);
  assert.equal(chart.loading, false);
  window.dispatchEvent(new Event("prompt-history-updated"));
  app.requests[1].resolve([missing]);
  await settle();
  app.render();
  assert.deepEqual(app.snapshots.at(-1).records, [missing]);
  assert.ok(app.requests.every(({ path }) => path === "/prompt-w-optimized"));
  app.unmount();
});

test("Stats isolates account snapshots, rejects delayed previous-account responses, and reports API failures", async () => {
  const app = statsPage();
  app.render();
  const old = { org_prompt_id: 1, org_prompt_input_time: "2026-11-13T12:00:00Z", audit_issues: ["Wordiness"] };
  app.requests[0].resolve([old]);
  await settle();
  app.render();
  assert.equal(app.snapshots.at(-1).records.length, 1);
  window.dispatchEvent(new Event("prompt-history-updated"));
  app.account("account-b");
  assert.equal(app.render().loading, true);
  assert.deepEqual(app.snapshots.at(-1).records, [], "Legacy rows without user_id are hidden during an account switch");
  app.requests[1].resolve([old]);
  await settle();
  app.render();
  assert.deepEqual(app.snapshots.at(-1).records, []);
  app.requests[2].reject(new Error("Access denied"));
  await settle();
  const failed = app.render();
  assert.equal(failed.loading, false);
  assert.match(failed.error, /Could not load saved optimization history: Access denied/);
  app.account(null);
  assert.equal(app.render().loading, false);
  assert.equal(app.requests.length, 3, "Signed-out Stats does not request another account's History");
  app.unmount();
});
