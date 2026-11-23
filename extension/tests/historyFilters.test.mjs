import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/historyFilters.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { filterHistoryEntries } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);

const all = { type: "all", from: "", to: "" };
const entry = (id, createdAt, kind = "prompt", extra = {}) => ({ id, kind, createdAt, ...extra });
const ids = (result) => result.entries.map(({ id }) => id);

function inTimeZone(timeZone, run) {
  const previous = process.env.TZ;
  process.env.TZ = timeZone;
  try { run(); }
  finally {
    if (previous === undefined) delete process.env.TZ;
    else process.env.TZ = previous;
  }
}

test("type filters separate audits from every optimization attempt, including Original Kept", () => {
  const entries = [
    entry("optimized", "2026-11-13T12:00:00Z", "prompt", { optimized_prompt_txt: "Short prompt" }),
    entry("audit", "2026-11-13T13:00:00Z", "audit"),
    entry("original-kept", "2026-11-13T14:00:00Z", "prompt", { optimized_prompt_txt: null }),
  ];
  assert.deepEqual(ids(filterHistoryEntries(entries, all)), ["optimized", "audit", "original-kept"]);
  assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, type: "audits" })), ["audit"]);
  assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, type: "optimizations" })), ["optimized", "original-kept"]);
});

test("From and To include the entire local day, including its last millisecond", () => {
  inTimeZone("America/New_York", () => {
    const entries = [
      entry("before", "2026-11-13T04:59:59.999Z"),
      entry("midnight", "2026-11-13T05:00:00.000Z"),
      entry("last-ms", "2026-11-14T04:59:59.999Z"),
      entry("next-day", "2026-11-14T05:00:00.000Z"),
    ];
    assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, from: "2026-11-13", to: "2026-11-13" })), ["midnight", "last-ms"]);
    assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, from: "2026-11-13" })), ["midnight", "last-ms", "next-day"]);
    assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, to: "2026-11-13" })), ["before", "midnight", "last-ms"]);
  });
});

test("local dates work east of UTC rather than using UTC date parsing", () => {
  inTimeZone("Asia/Tokyo", () => {
    const entries = [
      entry("before", "2026-11-12T14:59:59.999Z"),
      entry("midnight", "2026-11-12T15:00:00Z"),
      entry("last-ms", "2026-11-13T14:59:59.999Z"),
      entry("next-day", "2026-11-13T15:00:00Z"),
    ];
    assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, from: "2026-11-13", to: "2026-11-13" })), ["midnight", "last-ms"]);
  });
});

test("a 23-hour spring DST day ends at the next local midnight", () => {
  inTimeZone("America/New_York", () => {
    const entries = [
      entry("before", "2026-03-08T04:59:59.999Z"),
      entry("midnight", "2026-03-08T05:00:00Z"),
      entry("last-ms", "2026-03-09T03:59:59.999Z"),
      entry("next-day", "2026-03-09T04:00:00Z"),
    ];
    assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, from: "2026-03-08", to: "2026-03-08" })), ["midnight", "last-ms"]);
  });
});

test("a 25-hour fall DST day includes both repeated hours", () => {
  inTimeZone("America/New_York", () => {
    const entries = [
      entry("first-1am", "2026-11-01T01:30:00-04:00"),
      entry("second-1am", "2026-11-01T01:30:00-05:00"),
      entry("last-ms", "2026-11-02T04:59:59.999Z"),
      entry("next-day", "2026-11-02T05:00:00Z"),
    ];
    assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, from: "2026-11-01", to: "2026-11-01" })), ["first-1am", "second-1am", "last-ms"]);
  });
});

test("type and date filters combine without changing or reordering their source", () => {
  inTimeZone("America/New_York", () => {
    const entries = [
      entry("old-audit", "2026-11-12T12:00:00Z", "audit"),
      entry("prompt", "2026-11-13T12:00:00Z"),
      entry("audit", "2026-11-13T13:00:00Z", "audit"),
      entry("late-audit", "2026-11-14T05:00:00Z", "audit"),
    ];
    const before = structuredClone(entries);
    const result = filterHistoryEntries(entries, { type: "audits", from: "2026-11-13", to: "2026-11-13" });
    assert.deepEqual(ids(result), ["audit"]);
    assert.equal(result.entries[0], entries[2]);
    assert.deepEqual(entries, before);
    assert.equal(result.error, null);
  });
});

test("invalid record dates stay visible without date bounds and cannot match a date range", () => {
  const entries = [entry("unknown", "invalid"), entry("audit-unknown", "", "audit")];
  assert.deepEqual(ids(filterHistoryEntries(entries, all)), ["unknown", "audit-unknown"]);
  assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, type: "audits" })), ["audit-unknown"]);
  assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, from: "2026-11-13" })), []);
  assert.deepEqual(ids(filterHistoryEntries(entries, { ...all, to: "2026-11-13" })), []);
});

test("reversed dates show an error instead of swapping dates or reporting a valid empty result", () => {
  const result = filterHistoryEntries([entry("prompt", "2026-11-13T12:00:00Z")], {
    ...all, from: "2026-11-14", to: "2026-11-13",
  });
  assert.deepEqual(result.entries, []);
  assert.equal(result.error, "From date must be on or before To date.");
});

test("malformed and impossible calendar dates report which bound is invalid", () => {
  for (const value of ["2026-02-30", "2026-13-01", "2026-01-00", "11/13/2026", "invalid"]) {
    assert.equal(filterHistoryEntries([], { ...all, from: value }).error, "Enter a valid From date.");
    assert.equal(filterHistoryEntries([], { ...all, to: value }).error, "Enter a valid To date.");
  }
  assert.equal(filterHistoryEntries([], { ...all, from: "2024-02-29" }).error, null);
});

test("valid filters with no matching records have no validation error", () => {
  assert.deepEqual(filterHistoryEntries([entry("prompt", "2026-11-13T12:00:00Z")], { ...all, type: "audits" }), {
    entries: [], error: null,
  });
  assert.deepEqual(filterHistoryEntries([], all), { entries: [], error: null });
});
