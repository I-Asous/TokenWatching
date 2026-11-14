import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/historyAuditStats.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { aggregateHistoryAuditIssues } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);
const owner = "account-a";
const date = "2026-11-13T12:00:00Z";
const start = Date.parse("2026-11-13T00:00:00Z");
const end = Date.parse("2026-11-14T00:00:00Z");
const prompt = (id, issues, overrides = {}) => ({ org_prompt_id: id, org_prompt_txt: "Example", target: "chatgpt",
  org_prompt_input_time: date, optimized_prompt_creation_time: "2030-01-01T00:00:00Z", audit_issues: issues, ...overrides });
const audit = (id, issues, overrides = {}) => ({ id, ownerId: owner, createdAt: date, prompt: "Example", target: "chatgpt",
  result: { promptTypes: [], auditResult: { issues, severity: "Low", token_count: 10, estimatedCost: 0 } }, ...overrides });
const categories = (stats) => stats.counts.map(({ id, count }) => [id, count]);

test("uses all saved History rows, including records from before the chart existed", () => {
  const old = "2020-01-02T12:00:00Z";
  const stats = aggregateHistoryAuditIssues(owner, [prompt(1, ["Politeness padding"], { org_prompt_input_time: old }),
    prompt(2, undefined, { org_prompt_input_time: old })], [audit("old", ["Wordiness"], { createdAt: old })],
  Date.parse("2020-01-01T00:00:00Z"), Date.parse("2020-02-01T00:00:00Z"));
  assert.equal(stats.auditCount, 2);
  assert.equal(stats.optimizationAuditCount, 1);
  assert.equal(stats.auditOnlyCount, 1);
  assert.equal(stats.missingOptimizationCount, 1);
  assert.equal(stats.historyEntryCount, 3);
  assert.deepEqual(categories(stats), [["politeness", 1], ["wordiness", 1]]);
});

test("unavailable findings remain unknown while an explicit empty array counts as a clean saved audit", () => {
  const stats = aggregateHistoryAuditIssues(owner, [prompt(1, undefined), prompt(2, null), prompt(3, []),
    prompt(4, ["Repeated requests"]), prompt(5, "Wordiness"), prompt(6, [null]), prompt(7, [" "]),
    prompt(8, null, { org_prompt_input_time: "2026-11-12T23:59:59Z" })], [audit("clean", [])], start, end);
  assert.equal(stats.missingOptimizationCount, 5);
  assert.equal(stats.optimizationAuditCount, 2);
  assert.equal(stats.auditOnlyCount, 1);
  assert.equal(stats.auditCount, 3);
  assert.equal(stats.historyEntryCount, 8);
  assert.deepEqual(categories(stats), [["repetition", 1]]);
});

test("counts each category once per entry and deduplicates stable IDs within each History source", () => {
  const first = prompt(1, ["Politeness padding", "Filler words", "Wordiness"]);
  const second = audit("1", ["Repeated requests", "Repeated instructions", "Unknown check"]);
  const stats = aggregateHistoryAuditIssues(owner, [first, first, prompt(2, [])], [second, second], start, end);
  assert.equal(stats.auditCount, 3, "Prompt and audit IDs are separate namespaces");
  assert.equal(stats.optimizationAuditCount, 2);
  assert.equal(stats.auditOnlyCount, 1);
  assert.equal(stats.historyEntryCount, 3);
  assert.deepEqual(categories(stats), [["other", 1], ["politeness", 1], ["repetition", 1], ["wordiness", 1]]);
});

test("deleted entries disappear from totals when the saved History inputs refresh", () => {
  const prompts = [prompt(1, ["Wordiness"]), prompt(2, null)];
  const audits = [audit("keep", ["Repeated instructions"]), audit("delete", ["Wordiness"])];
  const before = aggregateHistoryAuditIssues(owner, prompts, audits, start, end);
  assert.equal(before.historyEntryCount, 4);
  assert.deepEqual(categories(before), [["wordiness", 2], ["repetition", 1]]);
  const after = aggregateHistoryAuditIssues(owner, [], [audits[0]], start, end);
  assert.equal(after.historyEntryCount, 1);
  assert.equal(after.missingOptimizationCount, 0);
  assert.deepEqual(categories(after), [["repetition", 1]]);
});

test("UTC bounds use History timestamps, include the start, exclude the end, and ignore invalid dates", () => {
  const stats = aggregateHistoryAuditIssues(owner, [
    prompt(1, ["Excess adverbs"], { org_prompt_input_time: new Date(start).toISOString() }),
    prompt(2, ["Wordiness"], { org_prompt_input_time: new Date(end).toISOString() }),
    prompt(3, ["Politeness"], { org_prompt_input_time: "invalid" }),
    prompt(4, null, { org_prompt_input_time: new Date(end - 1).toISOString() }),
  ], [audit("end", ["Wordiness"], { createdAt: new Date(end).toISOString() }),
    audit("start", ["Extra whitespace"], { createdAt: new Date(start).toISOString() })], start, end);
  assert.equal(stats.auditCount, 2);
  assert.equal(stats.missingOptimizationCount, 1);
  assert.deepEqual(categories(stats), [["adverbs", 1], ["whitespace", 1]]);
});

test("local calendar-day bounds honor timezone offsets and the 25-hour fall DST day", () => {
  const previousTZ = process.env.TZ;
  process.env.TZ = "America/New_York";
  try {
    const localStart = new Date(2026, 10, 1).getTime();
    const localEnd = new Date(2026, 10, 2).getTime();
    assert.equal(localEnd - localStart, 25 * 60 * 60 * 1000);
    const stats = aggregateHistoryAuditIssues(owner, [
      prompt(1, ["Wordiness"], { org_prompt_input_time: "2026-11-01T03:59:59Z" }),
      prompt(2, ["Politeness"], { org_prompt_input_time: "2026-11-01T00:00:00-04:00" }),
      prompt(3, ["Wordiness"], { org_prompt_input_time: "2026-11-01T23:59:59-05:00" }),
      prompt(4, null, { org_prompt_input_time: "2026-11-02T00:00:00-05:00" }),
    ], [audit("local", ["Repeated instructions"], { createdAt: "2026-11-01T01:30:00-05:00" })], localStart, localEnd);
    assert.equal(stats.auditCount, 3);
    assert.equal(stats.missingOptimizationCount, 0);
    assert.deepEqual(categories(stats), [["politeness", 1], ["repetition", 1], ["wordiness", 1]]);
  } finally {
    if (previousTZ === undefined) delete process.env.TZ;
    else process.env.TZ = previousTZ;
  }
});

test("accounts stay isolated while authenticated legacy API rows may omit their owner", () => {
  const prompts = [prompt(1, ["Wordiness"]), prompt(2, ["Extra whitespace"], { user_id: owner }),
    prompt(3, ["Politeness"], { user_id: "account-b" }), prompt(4, null, { user_id: "account-b" })];
  const audits = [audit("a", ["Repeated requests"]), audit("b", ["Politeness"], { ownerId: "account-b" })];
  const stats = aggregateHistoryAuditIssues(owner, prompts, audits, start, end);
  assert.equal(stats.auditCount, 3);
  assert.equal(stats.missingOptimizationCount, 0);
  assert.deepEqual(categories(stats), [["whitespace", 1], ["repetition", 1], ["wordiness", 1]]);
  assert.deepEqual(aggregateHistoryAuditIssues("", prompts, audits, start, end), {
    counts: [], auditCount: 0, optimizationAuditCount: 0, auditOnlyCount: 0, missingOptimizationCount: 0, historyEntryCount: 0,
  });
});
