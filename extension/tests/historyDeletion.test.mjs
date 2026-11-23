import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/historyDeletion.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { deleteSelectedHistory } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);

test("deletes only selected prompts and audits through their existing storage paths", async () => {
  const history = [
    { kind: "prompt", id: "prompt-1", promptId: 1 },
    { kind: "prompt", id: "prompt-2", promptId: 2 },
    { kind: "audit", id: "audit-a", auditId: "a" },
    { kind: "audit", id: "audit-b", auditId: "b" },
  ];
  const selected = [history[0], history[2]];
  const before = structuredClone(selected);
  const requests = [];
  const removedAudits = [];
  const result = await deleteSelectedHistory(selected,
    async (path, init) => { requests.push({ path, init }); },
    async (ids) => { removedAudits.push([...ids]); return ids; });

  assert.deepEqual(requests, [{ path: "/prompts/1", init: { method: "DELETE" } }]);
  assert.deepEqual(removedAudits, [["a"]]);
  assert.deepEqual(result, { deletedIds: ["prompt-1", "audit-a"], failedIds: [] });
  assert.deepEqual(selected, before);
});

test("one prompt failure keeps that selection while independent selected deletions succeed", async () => {
  const requests = [];
  const result = await deleteSelectedHistory([
    { kind: "prompt", id: "prompt-1", promptId: 1 },
    { kind: "prompt", id: "prompt-2", promptId: 2 },
    { kind: "audit", id: "audit-a", auditId: "a" },
  ], async (path) => {
    requests.push(path);
    if (path === "/prompts/1") throw new Error("Permission denied");
  }, async (ids) => ids);

  assert.deepEqual(requests, ["/prompts/1", "/prompts/2"]);
  assert.deepEqual(result, { deletedIds: ["prompt-2", "audit-a"], failedIds: ["prompt-1"] });
});

test("local audit storage failure does not undo a successful prompt deletion", async () => {
  const result = await deleteSelectedHistory([
    { kind: "audit", id: "audit-a", auditId: "a" },
    { kind: "prompt", id: "prompt-1", promptId: 1 },
  ], async () => {}, async () => { throw new Error("Storage unavailable"); });

  assert.deepEqual(result, { deletedIds: ["prompt-1"], failedIds: ["audit-a"] });
});

test("duplicate selections delete each database prompt and local audit only once", async () => {
  const requests = [];
  const auditRequests = [];
  const result = await deleteSelectedHistory([
    { kind: "prompt", id: "prompt-1", promptId: 1 },
    { kind: "prompt", id: "prompt-1", promptId: 1 },
    { kind: "prompt", id: "another-view-of-1", promptId: 1 },
    { kind: "audit", id: "audit-a", auditId: "a" },
    { kind: "audit", id: "audit-a", auditId: "a" },
    { kind: "audit", id: "audit-b", auditId: "b" },
  ], async (path) => { requests.push(path); }, async (ids) => { auditRequests.push([...ids]); return ids; });

  assert.deepEqual(requests, ["/prompts/1"]);
  assert.deepEqual(auditRequests, [["a", "b"]]);
  assert.deepEqual(result, {
    deletedIds: ["prompt-1", "another-view-of-1", "audit-a", "audit-b"], failedIds: [],
  });
});

test("an audit already absent from storage is removed from the selected UI entries", async () => {
  const result = await deleteSelectedHistory([{ kind: "audit", id: "audit-a", auditId: "a" }],
    async () => { assert.fail("No prompt should be deleted"); }, async () => []);
  assert.deepEqual(result, { deletedIds: ["audit-a"], failedIds: [] });
});

test("empty selection makes no API or local storage calls", async () => {
  const result = await deleteSelectedHistory([], async () => { assert.fail("Unexpected API request"); },
    async () => { assert.fail("Unexpected local deletion"); });
  assert.deepEqual(result, { deletedIds: [], failedIds: [] });
});

test("failed deduplicated prompt deletion preserves every corresponding selected UI entry", async () => {
  const result = await deleteSelectedHistory([
    { kind: "prompt", id: "prompt-1", promptId: 1 },
    { kind: "prompt", id: "another-view-of-1", promptId: 1 },
  ], async () => { throw new Error("Network failure"); }, async () => []);
  assert.deepEqual(result, { deletedIds: [], failedIds: ["prompt-1", "another-view-of-1"] });
});
