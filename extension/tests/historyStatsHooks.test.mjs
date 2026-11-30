import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildSync } from "esbuild";

const require = createRequire(import.meta.url);
const compile = (entry, external) => buildSync({ entryPoints: [new URL(entry, import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false, external }).outputFiles[0].text;
const auditStatsCode = compile("../src/historyAuditStats.ts", []);
const statsCode = compile("../src/pages/Stats.tsx", ["react", "../historyAuditStats", "../components/AuditIssueChart"]);
const todayStatsCode = compile("../src/components/TodayStats.tsx", ["react"]);
const activityCode = compile("../src/pages/Activity.tsx", ["react", "./History", "./Stats"]);
const historyDataCode = compile("../src/hooks/useHistoryData.ts", ["react", "../api"]);
const historyPageCode = compile("../src/pages/History.tsx", ["react", "../api", "../components/HistoryPromptDetails"]);
const historyDetailsCode = compile("../src/components/HistoryPromptDetails.tsx", ["react", "../api"]);
const settingsPageCode = compile("../src/pages/Settings.tsx", ["react", "@clerk/chrome-extension", "../settings", "../components/ApiKeySettings"]);
const preferencesCode = compile("../src/settings.ts", []);
const appCode = buildSync({
  entryPoints: [new URL("../src/App.tsx", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false, loader: { ".png": "empty" },
  external: ["react", "@clerk/chrome-extension", "./pages/*", "./components/*", "./GoogleTab", "./hooks/useHistoryData"],
}).outputFiles[0].text;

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
    useRef(current) { return state[cursor++] ??= { current }; },
    useId() { return `test-id-${cursor++}`; },
    useCallback(callback, deps) {
      const index = cursor++;
      const previous = state[index];
      if (!previous || deps.some((dep, offset) => !Object.is(dep, previous.deps[offset]))) {
        state[index] = { callback, deps };
      }
      return state[index].callback;
    },
    useEffect(callback, deps) {
      const index = cursor++;
      const previous = effects.get(index);
      if (!previous || !deps || !previous.deps || deps.some((dep, offset) => !Object.is(dep, previous.deps[offset]))) {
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

test("switching tabs keeps the same Optimize view mounted and hides it while away", () => {
  const app = runtime();
  const Chatbox = () => null;
  const TodayStats = () => null;
  const Activity = () => null;
  const View = () => null;
  const Show = () => null;
  globalThis.window = Object.assign(new EventTarget(), { location: { search: "" } });
  globalThis.document = { querySelector: () => null };
  globalThis.chrome = { runtime: {} };
  const App = load(appCode, {
    react: app.react,
    "@clerk/chrome-extension": { useAuth: () => ({ userId: "account-a" }), Show, SignIn: View, SignUp: View, UserButton: View },
    "./pages/Chatbox": Chatbox, "./pages/Activity": Activity, "./pages/Settings": View,
    "./components/Shortcuts": View, "./components/TodayStats": TodayStats,
    "./components/PasswordStrength": View, "./GoogleTab": View,
    "./hooks/useHistoryData": { useHistoryData: () => ({}) },
  }).default;
  function workspace() {
    const signedIn = app.render(App).props.children.find((node) => node.type === Show && node.props.when === "signed-in");
    const child = signedIn.props.children;
    return child.type(child.props).props.children;
  }
  function shortcut(keys) {
    const event = Object.assign(new Event("keydown", { cancelable: true }), keys);
    window.dispatchEvent(event);
    return event.defaultPrevented;
  }
  const first = workspace();
  assert.deepEqual(first[0].props.children.find((child) => child.type === "nav")
    .props.children.map((button) => button.props.children), ["home", "activity", "settings"]);
  const panelIndex = first.findIndex((child) => child?.props?.children?.type === Chatbox);
  assert.equal(first[panelIndex].props.hidden, false);
  assert.equal(first[panelIndex].props.children.props.children.type, TodayStats);
  const headerActionTarget = {};
  first[0].props.children.find((child) => child.props.className === "workspace-result-action").props.ref(headerActionTarget);
  assert.equal(workspace()[panelIndex].props.children.props.resultsActionTarget, headerActionTarget);
  assert.equal(shortcut({ key: "2", code: "Digit2", ctrlKey: true }), false);
  assert.equal(shortcut({ key: "™", code: "Digit2", altKey: true, shiftKey: true }), true);
  const away = workspace();
  assert.equal(away[panelIndex].type, first[panelIndex].type);
  assert.equal(away[panelIndex].props.children.type, Chatbox);
  assert.equal(away[panelIndex].props.hidden, true);
  assert.equal(away[panelIndex].props.children.props.active, false);
  assert.equal(away[panelIndex].props.children.props.resultsActionTarget, null);
  assert.equal(away[panelIndex].props.children.props.children, false);
  away.find((child) => child?.type === Activity).props.onReoptimize(optimization);
  const home = workspace()[panelIndex];
  assert.equal(home.props.hidden, false);
  assert.deepEqual(home.props.children.props.historyPrompt, optimization);
  home.props.children.props.onHistoryPromptStarted();
  assert.equal(workspace()[panelIndex].props.children.props.historyPrompt, undefined);
  assert.equal(shortcut({ key: "#", code: "Digit3", altKey: true, shiftKey: true }), true);
  const selected = workspace()[0].props.children.find((child) => child.type === "nav")
    .props.children.find((button) => button.props["aria-current"] === "page");
  assert.equal(selected.props.children, "settings");
  assert.equal(shortcut({ key: "!", code: "Digit1", altKey: true, shiftKey: true }), true);
  assert.equal(workspace()[panelIndex].props.hidden, false);
  assert.equal(shortcut({ key: "?" }), true);
  assert.equal(workspace()[panelIndex].props.children.props.active, false);
  shortcut({ key: "Escape" });
  assert.equal(workspace()[panelIndex].props.children.props.active, true);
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

const optimization = { org_prompt_id: 1, user_id: "account-a", org_prompt_txt: "Original prompt text",
  optimized_prompt_txt: "A concise optimized prompt.", org_prompt_input_time: "2026-11-13T13:00:00Z", tokens_saved: 5 };

function historySource({ stored = {}, getAudits = async () => ({}), resolvePrompts = false } = {}) {
  const requests = [];
  const keys = [];
  const listeners = new Set();
  let app;
  let useHistoryData;
  let userId;
  const api = (path, { signal }) => {
    const request = { path, signal, ...deferred() };
    requests.push(request);
    if (resolvePrompts) request.resolve([]);
    return request.promise;
  };
  globalThis.window = new EventTarget();
  globalThis.chrome = { storage: {
    local: { get: async (key) => { keys.push(key); return getAudits(key); } },
    session: {
      get: async (key) => ({ [key]: stored[key] }),
      set: async (values) => Object.assign(stored, values),
    },
    onChanged: {
      addListener: (listener) => listeners.add(listener),
      removeListener: (listener) => listeners.delete(listener),
    },
  } };

  function account(value) {
    app?.unmount();
    userId = value;
    app = value ? runtime() : null;
    if (app) ({ useHistoryData } = load(historyDataCode, { react: app.react, "../api": { useApi: () => api } }));
  }
  account("account-a");

  return {
    requests, keys, account,
    userId: () => userId,
    render: () => app ? app.render(() => useHistoryData(userId))
      : { records: [], auditRecords: [], promptsPending: false, isHistoryLoading: false, loadError: "", auditHistoryError: "" },
    changed: (changes, area = "local") => { for (const listener of listeners) listener(changes, area); },
    unmount: () => app?.unmount(),
  };
}

test("History loads cached records before the API responds and drops deleted rows from the cache", async () => {
  const stored = { "promptHistory:v1:account-a": [optimization] };
  const { render, requests, unmount } = historySource({ stored, getAudits: async (key) => ({ [key]: [audit("saved")] }) });
  assert.equal(render().isHistoryLoading, true);
  assert.equal(requests[0].path, "/prompt-w-optimized");
  await settle();
  assert.deepEqual(render().records, [optimization]);
  assert.equal(render().auditRecords.length, 1);
  assert.equal(render().isHistoryLoading, false);
  requests[0].reject(new Error("Offline"));
  await settle();
  assert.deepEqual(render().records, [optimization]);
  assert.equal(render().loadError, "Offline");

  window.dispatchEvent(new Event("prompt-history-updated"));
  render().removeEntries(new Set(["prompt-1"]));
  window.dispatchEvent(new Event("prompt-history-updated"));
  assert.equal(requests[1].signal.aborted, true);
  requests[1].resolve([optimization]);
  requests[2].resolve([]);
  await settle();
  assert.deepEqual(render().records, []);
  assert.deepEqual(stored["promptHistory:v1:account-a"], []);
  assert.equal(render().loadError, "");
  unmount();
});

test("opening a History card expands the preview in place and shows inline details", () => {
  const app = runtime();
  const Details = () => null;
  const api = async () => [];
  const forwarded = [];
  const History = load(historyPageCode, {
    react: app.react, "../api": { useApi: () => api, useOrchestrator: () => {} },
    "../components/HistoryPromptDetails": Details,
  }).default;
  const item = { ...optimization, optimized_prompt_txt: "A concise optimized prompt.\n\nKeep this detail, too." };
  const history = { records: [item], auditRecords: [], isHistoryLoading: false };
  const render = () => app.render(() => History({ userId: "account-a", history, onReoptimize: (saved) => forwarded.push(saved) }));
  const nodes = (node) => !node || typeof node !== "object" ? [] : Array.isArray(node)
    ? node.flatMap(nodes) : [node, ...nodes(node.props?.children)];
  const hasFullPrompt = (node) => node.type === "p" && node.props.children === item.optimized_prompt_txt;
  const card = (tree) => nodes(tree).find((node) => node.props?.className === "history-item history-item-optimized");
  const summary = (tree) => nodes(card(tree)).find((node) => node.type === "summary");
  const preview = (tree) => nodes(card(tree)).find((node) => node.props?.className?.includes("history-prompt-preview"));
  let tree = render();
  assert.equal(preview(tree).props.children, optimization.optimized_prompt_txt);
  assert.equal(nodes(tree).filter(hasFullPrompt).length, 0);
  assert.equal(nodes(tree).some((node) => node.type === Details), false);

  const openCard = { open: true };
  card(tree).props.onToggle({ target: openCard, currentTarget: openCard });
  tree = render();
  assert.equal(nodes(tree).filter(hasFullPrompt).length, 1);
  assert.equal(preview(tree).props.children, item.optimized_prompt_txt);
  assert.equal(nodes(summary(tree)).some(hasFullPrompt), false);
  const cardNodes = nodes(card(tree));
  const actions = cardNodes.find((node) => node.props?.className === "history-actions");
  assert.deepEqual(nodes(actions).filter((node) => node.type === "button").map((node) => node.props.children),
    ["Copy result", "Reoptimize"]);
  assert.ok(cardNodes.indexOf(actions) < cardNodes.indexOf(preview(tree)));
  assert.equal(nodes(card(tree)).some((node) => node.type === Details && node.props.item === item), true);
  assert.equal(nodes(tree).some((node) => node.type === "button" && node.props.children === "View details"), false);
  nodes(card(tree)).find((node) => node.type === "button" && node.props.children === "Reoptimize").props.onClick();
  assert.deepEqual(forwarded, [item]);
  openCard.open = false;
  card(tree).props.onToggle({ target: openCard, currentTarget: openCard });
  tree = render();
  assert.equal(preview(tree).props.children, optimization.optimized_prompt_txt);
  assert.equal(nodes(tree).some((node) => node.type === Details), false);
});

test("History shows crossed-out removed text without the Auditor findings list", () => {
  const Details = load(historyDetailsCode, { "../api": { useApi: () => async () => [] } }).default;
  const item = {
    ...optimization, org_prompt_txt: "Please summarize the report.", optimized_prompt_txt: "summarize the report.",
    audit_issues: ["An auditor finding"], severity: "Low",
  };
  const render = (prompt, hasRewrite) => renderToStaticMarkup(React.createElement(Details, { item: prompt, hasRewrite }));
  const html = render(item, true);
  assert.match(html, /<section class="details-section details-section-auditor"><h3>Auditor<\/h3>/);
  assert.match(html, /<del[^>]*>Please<\/del>/);
  assert.doesNotMatch(html, /An auditor finding|Severity/);
  assert.match(render({ ...item, optimized_prompt_txt: item.org_prompt_txt + " Use bullets." }, true), /No text was removed or replaced/);
  assert.doesNotMatch(render({ ...item, optimized_prompt_txt: null }, false), /<h3>Auditor<\/h3>|<del/);
});

test("History delete selection keeps the three entry labels and color classes", () => {
  const app = runtime();
  const History = load(historyPageCode, {
    react: app.react, "../api": { useApi: () => async () => [] }, "../components/HistoryPromptDetails": () => null,
  }).default;
  const original = { ...optimization, org_prompt_id: 2, optimized_prompt_txt: optimization.org_prompt_txt };
  const history = { records: [optimization, original], auditRecords: [audit("saved")], isHistoryLoading: false };
  const nodes = (node) => !node || typeof node !== "object" ? [] : Array.isArray(node)
    ? node.flatMap(nodes) : [node, ...nodes(node.props?.children)];
  const render = () => nodes(app.render(() => History({ userId: "account-a", history })));
  render().find((node) => node.type === "button" && node.props.children === "Delete").props.onClick();
  const row = (tree, type) => tree.find((node) => node.type === "label"
    && node.props.className === `history-item history-item-${type} history-select-entry`);
  const checkbox = (item) => nodes(item).find((node) => node.type === "input" && node.props.type === "checkbox");
  checkbox(row(render(), "optimized")).props.onChange({ target: { checked: true } });

  const tree = render();
  for (const [type, label] of [["optimized", "Optimized"], ["audit", "Audited"], ["original", "Original kept"]]) {
    assert.ok(nodes(row(tree, type)).some((node) =>
      node.props?.className?.includes("history-entry-type") && node.props.children === label));
    assert.equal(checkbox(row(tree, type)).props.checked, type === "optimized");
  }
});

test("History search matches full prompt text and narrows the current filters", () => {
  const app = runtime();
  const History = load(historyPageCode, {
    react: app.react, "../api": { useApi: () => async () => [], useOrchestrator: () => {} },
    "../components/HistoryPromptDetails": () => null,
  }).default;
  const item = { ...optimization, org_prompt_txt: "Draft a plan. Include the kickoff\n agenda.",
    optimized_prompt_txt: "Plan the project. List three milestones." };
  const history = { records: [item], auditRecords: [{ ...audit("a"), prompt: "Review the kickoff agenda." }], isHistoryLoading: false };
  const nodes = (node) => !node || typeof node !== "object" ? [] : Array.isArray(node)
    ? node.flatMap(nodes) : [node, ...nodes(node.props?.children)];
  const page = () => nodes(app.render(() => History({ userId: "account-a", history })));
  const search = (value) => page().find((node) => node.type === "input" && node.props.type === "search").props.onChange({ target: { value } });
  const button = (label) => page().find((node) => node.type === "button" && node.props.children === label);
  const cards = () => page().filter((node) => node.type === "details" && node.props.className?.startsWith("history-item "));

  search("  KICKOFF   agenda  ");
  assert.equal(cards().length, 2);
  search("three milestones");
  assert.equal(cards().length, 1);
  assert.match(cards()[0].props.className, /history-item-optimized/);
  button("Audits").props.onClick();
  assert.equal(cards().length, 0);
  assert.match(page().find((node) => node.props?.className === "history-filter-empty").props.children, /search and these filters/);
  page().find((node) => node.props?.["aria-label"] === "Clear search").props.onClick();
  assert.equal(cards().length, 1);
  assert.match(cards()[0].props.className, /history-item-audit/);
});

function auditHook(getAudits) {
  const source = historySource({ getAudits, resolvePrompts: true });
  const { aggregateHistoryAuditIssues } = load(auditStatsCode, {});
  let records = [];
  return { ...source,
    render() {
      const history = source.render();
      return {
        ...aggregateHistoryAuditIssues(source.userId() ?? "", records, history.auditRecords, start, end),
        loading: history.isHistoryLoading,
        error: history.auditHistoryError,
      };
    },
    prompts: (value) => { records = value; },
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
  assert.equal(app.render().loading, false, "Keep the previous snapshot visible during a storage refresh");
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

function statsPage(options) {
  const app = runtime();
  const source = historySource(options);
  const snapshots = [];
  const ChartView = () => null;
  const Stats = load(statsCode, {
    react: app.react,
    "../historyAuditStats": { aggregateHistoryAuditIssues: (_owner, records, audits, periodStart, periodEnd) => {
      snapshots.push({ records, audits, periodStart, periodEnd });
      return { counts: [], auditCount: audits.length, missingOptimizationCount: records.length };
    } },
    "../components/AuditIssueChart": ChartView,
  }).default;
  const nodes = (node) => !node || typeof node !== "object" ? [] : Array.isArray(node)
    ? node.flatMap(nodes) : [node, ...nodes(node.type?.name === "StatsPeriodMetrics" ? node.type(node.props) : node.props?.children)];
  const page = () => {
    const history = source.render();
    return nodes(app.render(() => Stats({ userId: source.userId(), history })));
  };
  return { ...source, snapshots, page, preload: source.render,
    render: () => page().find((node) => node.type === ChartView).props,
    unmount: () => { source.unmount(); app.unmount(); },
  };
}

test("Home Today stats count saved prompts and audit findings from the local day", () => {
  const TodayStats = load(todayStatsCode, {}).default;
  const start = new Date().setHours(0, 0, 0, 0);
  const saved = { ...optimization, org_prompt_input_time: new Date(start).toISOString(),
    org_prompt_tokens: 100, tokens_saved: 20, audit_issues: ["Wordiness"] };
  const history = {
    records: [saved, { ...saved, org_prompt_id: 2, org_prompt_input_time: new Date(start - 1).toISOString(), tokens_saved: 50 }],
    auditRecords: [{ ...audit("today"), createdAt: saved.org_prompt_input_time }], isHistoryLoading: false,
  };
  const html = renderToStaticMarkup(React.createElement(TodayStats, { userId: "account-a", history }));
  assert.match(html, /Today prompt count.*>1<\/strong>/);
  assert.match(html, /20\.0%/);
  assert.match(html, /20<\/strong> tokens saved/);
  assert.match(html, /<h3[^>]*>Flagged issues<\/h3>/);
  assert.match(html, /2 audited entries/);
  assert.doesNotMatch(html, /Most common:|Today ·/);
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

test("Stats opens with the shared cached totals and keeps them visible during a failed refresh", async () => {
  const cached = {
    ...optimization, org_prompt_input_time: new Date().toISOString(),
    org_prompt_tokens: 100, optimized_prompt_tokens: 95,
  };
  const app = statsPage({
    stored: { "promptHistory:v1:account-a": [cached] },
    getAudits: async (key) => ({ [key]: [audit("saved")] }),
  });
  app.preload();
  await settle();

  const chart = app.render();
  assert.equal(app.requests.length, 1, "Opening Stats reuses the workspace request");
  assert.equal(chart.loading, false);
  assert.equal(chart.auditCount, 1);
  assert.deepEqual(app.snapshots.at(-1).records, [cached]);
  const plot = () => app.page().find((node) => node.props?.className === "savings-chart-plot");
  assert.ok(plot());
  app.requests[0].reject(new Error("Offline"));
  await settle();
  assert.ok(plot(), "The cached plot is still visible after a failed refresh");
  assert.match(app.render().error, /Offline/);

  window.dispatchEvent(new Event("prompt-history-updated"));
  assert.equal(app.render().loading, false);
  app.requests[1].resolve([]);
  await settle();
  assert.equal(plot(), undefined);
  assert.equal(app.render().error, "");
  app.unmount();
});

test("Activity renders Stats and History together with the same preloaded entries", async () => {
  const current = { ...optimization, org_prompt_input_time: new Date().toISOString(), org_prompt_tokens: 100 };
  const source = historySource({ stored: { "promptHistory:v1:account-a": [current] } });
  source.render();
  await settle();

  const History = () => null;
  const Stats = () => null;
  const Activity = load(activityCode, { "./History": History, "./Stats": Stats }).default;
  const history = source.render();
  const onReoptimize = () => {};
  const activity = Activity({ userId: "account-a", history, onReoptimize });
  assert.equal(activity.type, "main");
  const [statsPanel, historyPanel] = activity.props.children;
  assert.equal(historyPanel.type, History);
  assert.equal(statsPanel.type, Stats);
  assert.equal(historyPanel.props.history, history);
  assert.equal(statsPanel.props.history, history);
  assert.equal(historyPanel.props.onReoptimize, onReoptimize);
  assert.equal(source.requests.length, 1);
  source.unmount();
});

test("the reorganized Settings switches still save the correct preferences", async () => {
  const app = runtime();
  const preferences = load(preferencesCode, {});
  const saved = [];
  const Settings = load(settingsPageCode, {
    react: app.react,
    "@clerk/chrome-extension": { useClerk: () => ({ signOut() {} }), useUser: () => ({ user: null }) },
    "../settings": { ...preferences, loadPreferences: async () => preferences.DEFAULT_PREFERENCES,
      savePreferences: async (next) => { saved.push(next); } },
    "../components/ApiKeySettings": () => null,
  }).default;
  const nodes = (node) => !node || typeof node !== "object" ? [] : Array.isArray(node)
    ? node.flatMap(nodes) : [node, ...nodes(node.type?.name === "PreferenceSwitch" ? node.type(node.props) : node.props?.children)];
  const page = () => nodes(app.render(Settings));
  const control = (label) => page().find((node) => node.type === "button" && node.props["aria-labelledby"] === label);
  page();
  await settle();
  assert.equal(control("auto-apply-label").props["aria-checked"], false);
  control("auto-apply-label").props.onClick();
  control("token-chip-label").props.onClick();
  page().find((node) => node.type === "button" && node.props.children === "strict").props.onClick();
  await settle();
  assert.deepEqual(saved.at(-1), { ...preferences.DEFAULT_PREFERENCES,
    autoApplyOptimizedPrompt: true, showTokenChip: false, validatorPassScore: preferences.STRICTNESS_SCORES.strict });
  app.unmount();
});

test("week navigation updates totals, daily chart and audit dates together and stops at the current week", async () => {
  const app = statsPage();
  app.render();
  const currentStart = new Date();
  currentStart.setHours(0, 0, 0, 0);
  currentStart.setDate(currentStart.getDate() - currentStart.getDay());
  const previousStart = new Date(currentStart);
  previousStart.setDate(previousStart.getDate() - 7);
  const previousEnd = new Date(currentStart.getTime() - 1);
  const saved = (id, date, tokens) => ({ org_prompt_id: id, org_prompt_input_time: date.toISOString(),
    org_prompt_tokens: 1000, optimized_prompt_tokens: 1000 - tokens, tokens_saved: tokens, target: "chatgpt" });
  app.requests[0].resolve([saved(1, currentStart, 50), saved(2, previousStart, 100), saved(3, previousEnd, 200)]);
  await settle();
  const textOf = (node) => node == null ? "" : typeof node !== "object" ? String(node)
    : Array.isArray(node) ? node.map(textOf).join("") : textOf(node.props?.children);
  const button = (label) => app.page().find((node) => node.type === "button" && node.props["aria-label"] === label);
  const card = (label) => app.page().find((node) => node.type === "section" && node.props["aria-label"] === label);
  const summary = () => textOf(app.page().find((node) => node.props?.className === "savings-chart-summary"));
  const overall = textOf(card("All-time token reduction across all prompts"));
  const hasPlot = () => app.page().some((node) => node.props?.className === "savings-chart-plot");
  const range = app.page().find((node) => node.props?.["aria-label"] === "Time range");
  assert.deepEqual(range.props.children.map((choice) => choice.props.children), ["Week", "Month"]);
  const charts = app.page().find((node) => node.props?.className === "activity-stats-details");
  assert.equal(charts.type, "details");
  assert.equal(charts.props.open, undefined);
  assert.equal(button("Next week").props.disabled, true);
  assert.match(summary(), /1,000 tokens → 950/);
  assert.match(textOf(card("This Week prompt count")), /1 optimized\s+0 original kept/);
  assert.match(textOf(card("Token reduction this week")), /5\.0%\s*50 tokens saved/);
  assert.equal(hasPlot(), true);
  button("Previous week").props.onClick();
  app.render();
  assert.equal(app.snapshots.at(-1).periodStart, previousStart.getTime());
  assert.equal(app.snapshots.at(-1).periodEnd, currentStart.getTime());
  assert.equal(textOf(card("Token reduction week of " + previousStart.toLocaleDateString(undefined,
    { month: "short", day: "numeric", year: "numeric" }).toLowerCase())).includes("15.0%"), true);
  assert.match(summary(), /2,000 tokens → 1,700/);
  const compactRange = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" })
    .formatRange(previousStart, previousEnd);
  assert.equal(textOf(app.page().find((node) => node.props?.className === "savings-chart-eyebrow")),
    `Saved during ${compactRange}`);
  assert.equal(textOf(card("All-time token reduction across all prompts")), overall);
  assert.equal(button("Next week").props.disabled, false);
  button("Previous week").props.onClick();
  assert.match(summary(), /0 tokens → 0/);
  assert.equal(hasPlot(), false);
  button("Next week").props.onClick();
  assert.match(summary(), /2,000 tokens → 1,700/);
  assert.equal(hasPlot(), true);
  const reset = app.page().find((node) => node.type === "button" && node.props.children === "This week");
  reset.props.onClick();
  assert.match(summary(), /1,000 tokens → 950/);
  button("Next week").props.onClick();
  app.render();
  assert.equal(app.snapshots.at(-1).periodStart, currentStart.getTime());
  assert.equal(button("Next week").props.disabled, true);
  assert.equal(app.requests.length, 1, "Browsing weeks reuses saved History without extra requests");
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

test("month navigation crosses year boundaries, follows the picker and updates chart and audit periods", async () => {
  const app = statsPage();
  app.render();
  const saved = (id, date, tokens) => ({ org_prompt_id: id, org_prompt_input_time: date.toISOString(),
    org_prompt_tokens: 1000, optimized_prompt_tokens: 1000 - tokens, tokens_saved: tokens, target: "chatgpt" });
  app.requests[0].resolve([saved(1, new Date(2020, 0, 1), 100), saved(2, new Date(2019, 11, 31, 23, 59), 200)]);
  await settle();
  const textOf = (node) => node == null ? "" : typeof node !== "object" ? String(node)
    : Array.isArray(node) ? node.map(textOf).join("") : textOf(node.props?.children);
  const button = (label) => app.page().find((node) => node.type === "button" && node.props["aria-label"] === label);
  const picker = () => app.page().find((node) => node.type === "input" && node.props.type === "month");
  const summary = () => textOf(app.page().find((node) => node.props?.className === "savings-chart-summary"));
  const rangeOption = (label) => app.page().find((node) => node.type === "button" && textOf(node) === label);
  const rangeMenuLabel = () => textOf(app.page().find((node) => node.type === "summary"));
  assert.equal(rangeMenuLabel(), "Range · Week");
  assert.equal(rangeOption("Week").props["aria-pressed"], true);
  rangeOption("Month").props.onClick();
  assert.equal(rangeOption("Month").props["aria-pressed"], true);
  assert.equal(rangeMenuLabel(), "Range · Month");
  assert.equal(button("Next month").props.disabled, true);
  picker().props.onChange({ target: { value: "2020-01" } });
  assert.match(summary(), /1,000 tokens → 900/);
  app.render();
  assert.equal(app.snapshots.at(-1).periodStart, new Date(2020, 0, 1).getTime());
  assert.equal(app.snapshots.at(-1).periodEnd, new Date(2020, 1, 1).getTime());
  button("Previous month").props.onClick();
  assert.equal(picker().props.value, "2019-12");
  assert.match(summary(), /1,000 tokens → 800/);
  app.render();
  assert.equal(app.snapshots.at(-1).periodStart, new Date(2019, 11, 1).getTime());
  assert.equal(app.snapshots.at(-1).periodEnd, new Date(2020, 0, 1).getTime());
  button("Next month").props.onClick();
  assert.equal(picker().props.value, "2020-01");
  app.page().find((node) => node.type === "button" && node.props.children === "This month").props.onClick();
  const currentMonth = picker().props.value;
  assert.equal(button("Next month").props.disabled, true);
  button("Next month").props.onClick();
  assert.equal(picker().props.value, currentMonth);
  picker().props.onChange({ target: { value: "9999-12" } });
  assert.equal(picker().props.value, currentMonth, "The picker also rejects future months");
  assert.equal(app.requests.length, 1);
  app.unmount();
});
