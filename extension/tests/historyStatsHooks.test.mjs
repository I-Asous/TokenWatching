import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildSync } from "esbuild";

const require = createRequire(import.meta.url);
const compile = (entry, external) => buildSync({ entryPoints: [new URL(entry, import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false, external }).outputFiles[0].text;
const hookCode = compile("../src/hooks/useAuditIssueStats.ts", ["react", "@clerk/chrome-extension"]);
const diffCode = compile("../src/components/DiffText.tsx", ["react"]);
const appCode = compile("../src/App.tsx", ["react", "@clerk/chrome-extension", "./pages/*", "./components/*", "./GoogleTab"]);
const activityCode = compile("../src/pages/Activity.tsx", ["react", "@clerk/chrome-extension", "../api",
  "../hooks/useAuditIssueStats", "../components/AuditIssueChart", "../components/AuditFindings", "../components/DiffText",
  "../auditHistory"]);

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
    useRef(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = { current: initial };
      return state[index];
    },
    useEffect(callback, deps) {
      const index = cursor++;
      const previous = effects.get(index);
      // no dependency list: runs after every render, as in React
      if (!previous || !deps || deps.some((dep, offset) => !Object.is(dep, previous.deps?.[offset]))) {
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

test("routing a History rerun opens the existing Home view with the saved prompt", () => {
  const app = runtime();
  const Show = () => null;
  const Chatbox = () => null;
  const Activity = () => null;
  const View = () => null;
  globalThis.window = new EventTarget();
  window.location = { search: "" };
  globalThis.chrome = { runtime: {} };
  const App = load(appCode, {
    react: app.react,
    "@clerk/chrome-extension": { Show, SignIn: View, SignUp: View, useAuth: () => ({ userId: "account-a" }) },
    "./pages/Chatbox": Chatbox, "./pages/Activity": Activity, "./pages/Settings": View,
    "./components/PasswordStrength": View, "./components/Shortcuts": View, "./GoogleTab": View,
  }).default;
  const workspace = () => app.render(() => {
    const signedIn = App().props.children.find((node) => node.type === Show && node.props.when === "signed-in");
    const child = signedIn.props.children;
    return child.type(child.props).props.children;
  });
  const panel = (items) => items.find((node) => node?.props?.children?.type === Chatbox);
  const initial = workspace();
  initial[0].props.children.find((node) => node.type === "nav").props.children
    .find((node) => node.props.children === "Activity").props.onClick();
  const history = workspace();
  assert.equal(panel(history).props.hidden, true);
  const saved = { org_prompt_txt: "Saved original", target: "claude" };
  history.find((node) => node?.type === Activity).props.onRerun(saved);
  const home = panel(workspace());
  assert.equal(home.props.hidden, false);
  assert.deepEqual(home.props.children.props.historyPrompt, saved);
  home.props.children.props.onHistoryPromptStarted();
  assert.equal(panel(workspace()).props.children.props.historyPrompt, undefined);
  app.unmount();
});

const settle = () => new Promise((resolve) => setImmediate(resolve));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((accept, fail) => { resolve = accept; reject = fail; });
  return { promise, resolve, reject };
};
const start = Date.parse("2026-11-13T00:00:00Z");
const end = Date.parse("2026-11-14T00:00:00Z");
const audit = (id, ownerId = "account-a") => ({ id, ownerId, createdAt: "2026-11-13T12:00:00Z", prompt: "Example", target: "chatgpt",
  result: { promptTypes: [], auditResult: { issues: ["Wordiness"], severity: "Low", token_count: 10 } } });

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

function activityPage(stored = {}, audits = []) {
  const app = runtime();
  let userId = "account-a";
  const requests = [];
  const snapshots = [];
  const reruns = [];
  const ChartView = () => null;
  const DiffView = () => null;
  const api = (path) => { const request = { path, ...deferred() }; requests.push(request); return request.promise; };
  const exports = load(activityCode, { react: app.react,
    "@clerk/chrome-extension": { useAuth: () => ({ userId }) },
    "../api": { useApi: () => api, useOrchestrator: () => async () => ({}) },
    "../hooks/useAuditIssueStats": { useAuditIssueStats: (records, periodStart, periodEnd) => {
      snapshots.push({ records, periodStart, periodEnd });
      return { counts: [], auditCount: 0, missingOptimizationCount: records.length, loading: false, error: "" };
    } },
    "../components/AuditIssueChart": ChartView, "../components/AuditFindings": () => null, "../components/DiffText": DiffView,
    "../auditHistory": { loadAuditHistory: async () => audits, removeAuditHistory: async (_owner, ids) => ids },
  });
  globalThis.window = new EventTarget();
  globalThis.chrome = { storage: { session: {
    get: async (key) => ({ [key]: structuredClone(stored[key]) }),
    set: async (values) => { Object.assign(stored, structuredClone(values)); },
    remove: async (key) => { delete stored[key]; },
  } } };
  const nodes = (node) => !node || typeof node !== "object" ? [] : Array.isArray(node)
    ? node.flatMap(nodes) : [node, ...nodes(node.props?.children)];
  const textOf = (node) => node == null || typeof node === "boolean" ? "" : typeof node !== "object" ? String(node)
    : Array.isArray(node) ? node.map(textOf).join("") : textOf(node.props?.children);
  const page = () => nodes(app.render(() => exports.default({ onRerun: (item) => reruns.push(item) })));
  return { requests, snapshots, reruns, periodBounds: exports.periodBounds, page,
    historyRows: () => page().filter((node) => node.type === "button" && node.props.className?.split(" ").includes("li")),
    diff: () => page().find((node) => node.type === DiffView),
    chart: () => page().find((node) => node.type === ChartView).props,
    totals: () => page().find((node) => node.props?.className === "kpis"),
    totalsText: () => textOf(page().find((node) => node.props?.className === "kpis")),
    button: (label) => page().find((node) => node.type === "button" && node.props["aria-label"] === label),
    range: (label) => page().find((node) => node.type === "button" && node.props.children === label),
    alert: () => textOf(page().find((node) => node.props?.role === "alert")),
    account: (value) => { userId = value; }, unmount: app.unmount,
  };
}

test("Activity forwards its actual saved API History rows and refreshes after deletion", async () => {
  const app = activityPage();
  assert.equal(app.totals().props["aria-busy"], true);
  const saved = { org_prompt_id: 1, org_prompt_input_time: "2020-01-01T12:00:00Z", audit_issues: ["Wordiness"] };
  const missing = { ...saved, org_prompt_id: 2, audit_issues: null };
  app.requests[0].resolve([saved, missing, { ...saved, org_prompt_id: 3, user_id: "account-b" }]);
  await settle();
  const chart = app.chart();
  assert.deepEqual(app.snapshots.at(-1).records, [saved, missing]);
  assert.equal(app.snapshots.at(-1).records[0], saved, "Existing saved rows reach the hook directly");
  assert.equal(chart.missingOptimizationCount, 2);
  assert.equal(app.totals().props["aria-busy"], false);
  window.dispatchEvent(new Event("prompt-history-updated"));
  app.requests[1].resolve([missing]);
  await settle();
  app.page();
  assert.deepEqual(app.snapshots.at(-1).records, [missing]);
  assert.ok(app.requests.every(({ path }) => path === "/prompt-w-optimized"));
  app.unmount();
});

test("Activity shows cached history and metrics on reopen and keeps them if refresh fails", async () => {
  const stored = {};
  const first = activityPage(stored);
  const record = { org_prompt_id: 1, org_prompt_txt: "Saved prompt", org_prompt_input_time: new Date().toISOString(),
    org_prompt_tokens: 100, tokens_saved: 20, target: "chatgpt" };
  first.page();
  first.requests[0].resolve([record]);
  await settle();
  first.unmount();

  const reopened = activityPage(stored);
  reopened.page();
  await settle();
  assert.equal(reopened.totals().props["aria-busy"], false);
  assert.match(reopened.totalsText(), /1Prompts20Tokens saved20%Avg cut/);
  assert.deepEqual(reopened.snapshots.at(-1).records, [record]);
  reopened.requests[0].reject(new Error("Offline"));
  await settle();
  assert.match(reopened.alert(), /Showing cached data/);
  assert.match(reopened.totalsText(), /20Tokens saved/);
  reopened.unmount();
});

test("expanded Activity History replaces each preview with full text in the same row", async () => {
  const now = new Date().toISOString();
  const auditEntry = { ...audit("saved"), createdAt: now, prompt: "Audit this\nprompt." };
  const original = { org_prompt_id: 10, org_prompt_txt: "Keep this\noriginal prompt.", org_prompt_input_time: now };
  const optimized = { ...original, org_prompt_id: 11, org_prompt_txt: "Please write an outline.",
    optimized_prompt_txt: "Write an outline." };
  const app = activityPage({}, [auditEntry]);
  app.page();
  app.requests[0].resolve([original, optimized]);
  await settle();

  for (const [index, preview, fullText] of [
    [0, "Keep this original prompt.", original.org_prompt_txt],
    [1, optimized.org_prompt_txt, optimized.org_prompt_txt],
    [2, "Audit · Audit this prompt.", `Audit · ${auditEntry.prompt}`],
  ]) {
    const row = () => app.historyRows()[index];
    const rowText = () => row().props.children[1].props.children;
    const toggle = () => {
      const control = app.page().find((node) => node.props?.label === "Show removed text");
      return control && control.type(control.props);
    };
    assert.equal(rowText(), preview);
    row().props.onClick();
    assert.equal(row().props["aria-expanded"], true);
    if (index === 1) {
      const actions = app.page().find((node) => node.props?.className === "btns history-actions");
      assert.equal(actions.props.children.at(-1).props.className, "history-diff-switch");
      actions.props.children.find((node) => node.props?.children?.[0]?.trim?.() === "Rerun").props.onClick();
      assert.deepEqual(app.reruns, [optimized]);
      assert.equal(app.requests.length, 1, "History hands the prompt off without running it locally");
      const [on, off] = toggle().props.children;
      assert.equal(toggle().props.className, "seg");
      assert.deepEqual([on, off].map((node) => node.props.children), ["On", "Off"]);
      assert.deepEqual([on, off].map((node) => node.props["aria-pressed"]), [false, true]);
      assert.equal(rowText().props.original, fullText);
      assert.equal(rowText().props.showRemoved, false);
      on.props.onClick();
      assert.deepEqual(toggle().props.children.map((node) => node.props["aria-pressed"]), [true, false]);
      assert.deepEqual(app.diff().props, { as: "span", original: optimized.org_prompt_txt,
        result: optimized.optimized_prompt_txt, showRemoved: true });
      off.props.onClick();
      assert.equal(rowText().props.showRemoved, false);
    } else {
      assert.equal(rowText(), fullText);
      assert.equal(toggle(), undefined);
      assert.equal(app.diff(), undefined);
    }
    assert.equal(app.page().filter((node) => node.props?.className === "result-prompt").length, 0);
    row().props.onClick();
    assert.equal(rowText(), preview);
  }
  app.unmount();
});

test("History strike-through marks the same text without adding layout characters", () => {
  const DiffText = load(diffCode, { react: React }).default;
  const original = "Please write an outline.";
  const result = "Write an outline.";
  const markup = (showRemoved) => renderToStaticMarkup(React.createElement(DiffText, { original, result, as: "span", showRemoved }));
  const text = (html) => html.replace(/<[^>]+>/g, "");
  assert.equal(text(markup(false)), original);
  assert.equal(text(markup(true)), original);
  assert.doesNotMatch(markup(false), /class="del"/);
  assert.match(markup(true), /class="del"/);
});

test("a deletion committed when leaving Activity clears the cached prompt", async () => {
  const stored = {};
  const app = activityPage(stored);
  const record = { org_prompt_id: 42, org_prompt_txt: "Prompt to delete", org_prompt_input_time: new Date().toISOString(),
    org_prompt_tokens: 100, tokens_saved: 20, target: "chatgpt" };
  app.page();
  app.requests[0].resolve([record]);
  await settle();
  app.page().find((node) => node.type === "button" && node.props.className?.split(" ").includes("li")).props.onClick();
  app.page().find((node) => node.type === "button" && node.props.className === "btn btn-fill").props.onClick();
  app.unmount();
  assert.equal(app.requests[1].path, "/prompts/42");
  app.requests[1].resolve({});
  await settle();
  assert.deepEqual(stored["promptHistory:v1:account-a"], []);
});

test("week stepping updates the totals and the findings period together and stops at the current week", async () => {
  const app = activityPage();
  app.page();
  const currentStart = new Date();
  currentStart.setHours(0, 0, 0, 0);
  currentStart.setDate(currentStart.getDate() - currentStart.getDay());
  const previousStart = new Date(currentStart);
  previousStart.setDate(previousStart.getDate() - 7);
  const previousEnd = new Date(currentStart.getTime() - 1);
  const saved = (id, date, tokens) => ({ org_prompt_id: id, org_prompt_input_time: date.toISOString(),
    org_prompt_tokens: 1000, optimized_prompt_tokens: 1000 - tokens, tokens_saved: tokens, percent_saved: tokens / 10, target: "chatgpt" });
  app.requests[0].resolve([saved(1, currentStart, 50), saved(2, previousStart, 100), saved(3, previousEnd, 200)]);
  await settle();
  assert.equal(app.button("Next period").props.disabled, true);
  assert.match(app.totalsText(), /^1Prompts50Tokens saved5%Avg cut$/);
  app.button("Previous period").props.onClick();
  app.page();
  assert.equal(app.snapshots.at(-1).periodStart, previousStart.getTime());
  assert.equal(app.snapshots.at(-1).periodEnd, currentStart.getTime());
  assert.match(app.totalsText(), /^2Prompts300Tokens saved15%Avg cut$/);
  assert.equal(app.button("Next period").props.disabled, false);
  app.button("Previous period").props.onClick();
  assert.match(app.totalsText(), /^0Prompts0Tokens saved0%Avg cut$/);
  app.button("Next period").props.onClick();
  assert.match(app.totalsText(), /300Tokens saved/);
  const reset = app.page().find((node) => node.type === "button" && node.props.className === "link");
  reset.props.onClick();
  assert.match(app.totalsText(), /50Tokens saved/);
  app.button("Next period").props.onClick();
  app.page();
  assert.equal(app.snapshots.at(-1).periodStart, currentStart.getTime());
  assert.equal(app.button("Next period").props.disabled, true);
  assert.equal(app.requests.length, 1, "Browsing weeks reuses saved History without extra requests");
  app.unmount();
});

test("Activity isolates account snapshots, rejects delayed previous-account responses, and reports API failures", async () => {
  const app = activityPage();
  app.page();
  const old = { org_prompt_id: 1, org_prompt_input_time: "2026-11-13T12:00:00Z", audit_issues: ["Wordiness"] };
  app.requests[0].resolve([old]);
  await settle();
  app.page();
  assert.equal(app.snapshots.at(-1).records.length, 1);
  window.dispatchEvent(new Event("prompt-history-updated"));
  app.account("account-b");
  assert.equal(app.totals().props["aria-busy"], true);
  assert.deepEqual(app.snapshots.at(-1).records, [], "Legacy rows without user_id are hidden during an account switch");
  app.requests[1].resolve([old]);
  await settle();
  app.page();
  assert.deepEqual(app.snapshots.at(-1).records, []);
  app.requests[2].reject(new Error("Access denied"));
  await settle();
  assert.equal(app.totals().props["aria-busy"], false);
  assert.match(app.alert(), /Could not load saved history: Access denied/);
  app.account(null);
  assert.equal(app.totals().props["aria-busy"], false);
  assert.equal(app.requests.length, 3, "Signed-out Activity does not request another account's History");
  app.unmount();
});

test("periods cross month and year boundaries, and the month view steps back from the current month", async () => {
  const app = activityPage();
  const { periodBounds } = app;
  const january = new Date(2020, 0, 15, 9, 30);
  assert.deepEqual(periodBounds("month", -1, january), { start: new Date(2019, 11, 1), end: new Date(2020, 0, 1) });
  assert.deepEqual(periodBounds("month", 0, january), { start: new Date(2020, 0, 1), end: new Date(2020, 1, 1) });
  assert.deepEqual(periodBounds("day", -15, january), { start: new Date(2019, 11, 31), end: new Date(2020, 0, 1) });
  assert.deepEqual(periodBounds("week", 0, january), { start: new Date(2020, 0, 12), end: new Date(2020, 0, 19) });
  app.page();
  app.requests[0].resolve([]);
  await settle();
  app.range("Month").props.onClick();
  app.page();
  const thisMonth = new Date();
  assert.equal(app.snapshots.at(-1).periodStart, new Date(thisMonth.getFullYear(), thisMonth.getMonth(), 1).getTime());
  assert.equal(app.button("Next period").props.disabled, true);
  app.button("Previous period").props.onClick();
  app.page();
  assert.equal(app.snapshots.at(-1).periodStart, new Date(thisMonth.getFullYear(), thisMonth.getMonth() - 1, 1).getTime());
  assert.equal(app.snapshots.at(-1).periodEnd, new Date(thisMonth.getFullYear(), thisMonth.getMonth(), 1).getTime());
  app.unmount();
});
