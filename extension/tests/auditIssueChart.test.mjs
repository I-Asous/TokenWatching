import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/components/AuditIssueChart.tsx", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", external: ["react", "react-dom"], write: false,
});
const compiled = { exports: {} };
new Function("module", "exports", "require", outputFiles[0].text)(compiled, compiled.exports, createRequire(import.meta.url));
const AuditIssueChart = compiled.exports.default;

const counts = [
  { id: "politeness", label: "Politeness & filler", count: 8 },
  { id: "wordiness", label: "Wordiness", count: 4 },
  { id: "repetition", label: "Repeated instructions", count: 2 },
];
const render = (props = {}) => renderToStaticMarkup(createElement(AuditIssueChart, {
  counts: [], auditCount: 0, periodLabel: "This Week", loading: false, error: "", ...props,
}));

test("names the highest-count category and renders accessible bars in descending order", () => {
  const unsorted = [counts[2], counts[0], counts[1]];
  const html = render({ counts: unsorted, auditCount: 10 });
  assert.match(html, /Most Flagged Issues/);
  assert.match(html, /This Week/);
  assert.match(html, /Your most common source of unnecessary tokens: <strong>Politeness &amp; filler<\/strong>/);
  assert.match(html, /<ul[^>]+aria-label="History entries flagging each issue"/);
  for (const label of ["Politeness &amp; filler", "Wordiness", "Repeated instructions"]) {
    assert.ok(html.includes(label));
  }
  for (const count of [8, 4, 2]) {
    assert.match(html, new RegExp(`<strong[^>]*>${count}<span[^>]*> saved entries</span>`));
  }
  for (const width of [100, 50, 25]) assert.ok(html.includes(`width:${width}%`));
  const list = html.slice(html.indexOf("<ul"));
  assert.ok(list.indexOf("Politeness &amp; filler") < list.indexOf("Wordiness"));
  assert.ok(list.indexOf("Wordiness") < list.indexOf("Repeated instructions"));
  assert.deepEqual(unsorted, [counts[2], counts[0], counts[1]]);
  assert.equal((html.match(/<li>/g) ?? []).length, 3);
  assert.doesNotMatch(html, /saved entries with auditor findings|Each category counts once|An entry can flag multiple categories/);
});

test("distinguishes no completed audits from completed audits with no flags", () => {
  const empty = render();
  assert.match(empty, /No saved History entries for this period yet/);
  assert.doesNotMatch(empty, /No issues flagged/);
  const clean = render({ auditCount: 3 });
  assert.match(clean, /No issues flagged in these saved History entries/);
  assert.doesNotMatch(clean, /No saved History entries for this period yet|<ul/);
  for (const html of [empty, clean]) assert.doesNotMatch(html, /Your most common source of unnecessary tokens/);
});

test("loading and failed reads do not claim that audits are clean or absent", () => {
  const loading = render({ loading: true });
  assert.match(loading, /Loading audit history/);
  assert.match(loading, /aria-busy="true"/);
  assert.match(loading, /role="status"/);
  const failed = render({ error: "Could not load saved audit findings." });
  assert.match(failed, /Could not load saved audit findings/);
  assert.match(failed, /role="alert"/);
  for (const html of [loading, failed]) {
    assert.doesNotMatch(html, /No issues flagged|No saved History entries|0 saved entries|Your most common source of unnecessary tokens/);
  }
  assert.doesNotMatch(render({ auditCount: 3, error: "History unavailable." }), /No issues flagged/);
});

test("available categories remain visible during loading or partial read failures", () => {
  for (const state of [{ loading: true }, { error: "Some saved audit findings could not be loaded." }]) {
    const html = render({ counts, auditCount: 10, ...state });
    assert.match(html, /Wordiness/);
    assert.match(html, /width:50%/);
    assert.match(html, /Your most common source of unnecessary tokens: <strong>Politeness &amp; filler<\/strong>/);
    assert.doesNotMatch(html, /No issues flagged|No saved History entries/);
    if (state.error) assert.match(html, /Showing available audit data/);
  }
});

test("leaves zero-count categories out of the ranking and omits technical captions", () => {
  const html = render({
    counts: [...counts, { id: "whitespace", label: "Extra whitespace", count: 0 }], auditCount: 10,
  });
  assert.doesNotMatch(html, /Extra whitespace/);
  assert.doesNotMatch(html, /Counts use the saved audit and optimization entries in History|Each category counts once|An entry can flag multiple categories/);
});

test("replaces coverage and source breakdowns with the top-category summary", () => {
  const html = render({
    counts, auditCount: 10, optimizationAuditCount: 0, auditOnlyCount: 10,
    missingOptimizationCount: 37, historyEntryCount: 47,
  });
  assert.match(html, /Your most common source of unnecessary tokens: <strong>Politeness &amp; filler<\/strong>/);
  assert.doesNotMatch(html, /saved entries with auditor findings|Includes .*optimization entries|saved History entries have auditor findings available|do not include saved auditor flags yet/);
});

test("missing optimization flags are distinguished from clean or absent History", () => {
  const html = render({ missingOptimizationCount: 4, historyEntryCount: 4 });
  assert.match(html, /Saved optimization flags are unavailable/);
  assert.doesNotMatch(html, /No issues flagged|No saved History entries for this period|Your most common source of unnecessary tokens|saved History entries have auditor findings available|do not include saved auditor flags yet/);
  const partial = render({ auditCount: 2, missingOptimizationCount: 4, historyEntryCount: 6 });
  assert.match(partial, /No issues flagged in the available audit findings/);
  assert.doesNotMatch(partial, /No issues flagged in these saved History entries/);
});
