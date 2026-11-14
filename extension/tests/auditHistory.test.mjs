import assert from "node:assert/strict";
import { test } from "node:test";
import { setImmediate } from "node:timers/promises";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/auditHistory.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { loadAuditHistory, saveAuditHistory, clearAuditHistory, removeAuditHistory } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);

const result = {
  auditResult: { token_count: 25, estimatedCost: 0.000075, severity: "Medium", issues: ["Removable filler"] },
  promptTypes: ["code"],
};

function storageMock() {
  const data = {};
  globalThis.chrome = { storage: { local: {
    get: async (key) => ({ [key]: data[key] }),
    set: async (values) => Object.assign(data, values),
    remove: async (key) => { delete data[key]; },
  } } };
  return data;
}

test("completed audits retain their original prompt, target and findings after reopening History", async () => {
  storageMock();
  const saved = await saveAuditHistory("alice", { prompt: "Please write a guide.", target: "claude" }, result);
  const loaded = await loadAuditHistory("alice");
  assert.equal(loaded.length, 1);
  assert.equal(loaded[0].id, saved.id);
  assert.equal(loaded[0].prompt, "Please write a guide.");
  assert.equal(loaded[0].target, "claude");
  assert.deepEqual(loaded[0].result, result);
  assert.equal(loaded[0].ownerId, "alice");
  assert.ok(Number.isFinite(Date.parse(loaded[0].createdAt)));
});

test("audits are isolated between accounts and deleting one account preserves other data", async () => {
  const data = storageMock();
  await saveAuditHistory("alice", { prompt: "Alice's prompt", target: "chatgpt" }, result);
  const bob = await saveAuditHistory("bob", { prompt: "Bob's prompt", target: "claude" }, result);
  data["auditHistory:alice"].push(bob);
  assert.deepEqual((await loadAuditHistory("alice")).map((audit) => audit.prompt), ["Alice's prompt"]);
  await clearAuditHistory("alice");
  assert.deepEqual(await loadAuditHistory("alice"), []);
  assert.equal((await loadAuditHistory("bob")).length, 1);
});

test("failed or malformed audit results and missing accounts are never saved", async () => {
  const data = storageMock();
  await assert.rejects(saveAuditHistory("alice", { prompt: "Hello", target: "chatgpt" }, {}), /completed audits/);
  await assert.rejects(saveAuditHistory("", { prompt: "Hello", target: "chatgpt" }, result), /Sign in/);
  assert.deepEqual(data, {});
});

test("corrupted records are ignored and valid records are sorted newest first", async () => {
  const data = storageMock();
  const first = await saveAuditHistory("alice", { prompt: "First", target: "chatgpt" }, result);
  const second = await saveAuditHistory("alice", { prompt: "Second", target: "chatgpt" }, result);
  data["auditHistory:alice"] = [
    { ...first, createdAt: "2026-11-01T12:00:00Z" },
    null, { ...first, result: {} }, { ...first, createdAt: "invalid" },
    { ...second, createdAt: "2026-11-02T12:00:00Z" },
  ];
  assert.deepEqual((await loadAuditHistory("alice")).map((audit) => audit.prompt), ["Second", "First"]);
});

test("local history stays bounded to the newest 100 completed audits", async () => {
  const data = storageMock();
  const first = await saveAuditHistory("alice", { prompt: "Old", target: "chatgpt" }, result);
  data["auditHistory:alice"] = Array.from({ length: 100 }, (_, index) => ({ ...first, id: `old-${index}` }));
  const saved = await saveAuditHistory("alice", { prompt: "Newest", target: "claude" }, result);
  const loaded = await loadAuditHistory("alice");
  assert.equal(loaded.length, 100);
  assert.ok(loaded.some((audit) => audit.id === saved.id));
});

test("storage failures are reported so the caller can keep the live audit result", async () => {
  storageMock();
  chrome.storage.local.set = async () => { throw new Error("Storage full"); };
  await assert.rejects(saveAuditHistory("alice", { prompt: "Hello", target: "chatgpt" }, result), /Storage full/);
});

test("selective removal deletes only chosen audits and preserves unselected and other account data", async () => {
  const data = storageMock();
  const first = await saveAuditHistory("alice", { prompt: "Remove this", target: "chatgpt" }, result);
  const keep = await saveAuditHistory("alice", { prompt: "Keep this", target: "claude" }, result);
  const last = await saveAuditHistory("alice", { prompt: "Remove this too", target: "chatgpt" }, result);
  const bob = await saveAuditHistory("bob", { prompt: "Bob's audit", target: "claude" }, result);
  data["auditHistory:alice"].push(bob, { id: "unrecognized-record" });

  const removed = await removeAuditHistory("alice", [first.id, last.id, first.id, bob.id]);
  assert.deepEqual(new Set(removed), new Set([first.id, last.id]));
  assert.deepEqual((await loadAuditHistory("alice")).map((audit) => audit.id), [keep.id]);
  assert.equal((await loadAuditHistory("bob"))[0].id, bob.id);
  assert.ok(data["auditHistory:alice"].some((audit) => audit.ownerId === "bob"));
  assert.ok(data["auditHistory:alice"].some((audit) => audit.id === "unrecognized-record"));
});

test("empty selections and unknown audit ids never write or clear history", async () => {
  storageMock();
  const saved = await saveAuditHistory("alice", { prompt: "Keep this", target: "chatgpt" }, result);
  let writes = 0;
  chrome.storage.local.set = async () => { writes += 1; };

  assert.deepEqual(await removeAuditHistory("alice", []), []);
  assert.deepEqual(await removeAuditHistory("alice", ["unknown"]), []);
  assert.deepEqual(await removeAuditHistory("other-account", [saved.id]), []);
  assert.equal(writes, 0);
  assert.equal((await loadAuditHistory("alice"))[0].id, saved.id);
});

test("selective removal reports storage failure without claiming or losing a deletion", async () => {
  storageMock();
  const saved = await saveAuditHistory("alice", { prompt: "Keep on failure", target: "chatgpt" }, result);
  chrome.storage.local.set = async () => { throw new Error("Storage unavailable"); };

  await assert.rejects(removeAuditHistory("alice", [saved.id]), /Storage unavailable/);
  assert.equal((await loadAuditHistory("alice"))[0].id, saved.id);
});

test("an overlapping audit save and selected removal preserve new and unselected audits", async () => {
  const data = storageMock();
  const selected = await saveAuditHistory("alice", { prompt: "Delete this", target: "chatgpt" }, result);
  const keep = await saveAuditHistory("alice", { prompt: "Keep this", target: "claude" }, result);
  let releaseRead;
  let readStarted;
  const readGate = new Promise((resolve) => { releaseRead = resolve; });
  const firstRead = new Promise((resolve) => { readStarted = resolve; });
  let holdFirstRead = true;
  chrome.storage.local.get = async (key) => {
    const snapshot = structuredClone({ [key]: data[key] });
    if (holdFirstRead) {
      holdFirstRead = false;
      readStarted();
      await readGate;
    }
    return snapshot;
  };

  const saving = saveAuditHistory("alice", { prompt: "New audit still completing", target: "chatgpt" }, result);
  await firstRead;
  const removing = removeAuditHistory("alice", [selected.id]);
  await setImmediate();
  releaseRead();
  const [added, removed] = await Promise.all([saving, removing]);

  assert.deepEqual(removed, [selected.id]);
  assert.deepEqual(new Set((await loadAuditHistory("alice")).map((audit) => audit.id)), new Set([keep.id, added.id]));
});

test("a failed queued write does not prevent the next save", async () => {
  storageMock();
  const set = chrome.storage.local.set;
  let writes = 0;
  chrome.storage.local.set = async (values) => {
    writes += 1;
    if (writes === 1) throw new Error("Temporary storage failure");
    return set(values);
  };
  const failed = saveAuditHistory("alice", { prompt: "Failed audit", target: "chatgpt" }, result);
  const successful = saveAuditHistory("alice", { prompt: "Next audit", target: "claude" }, result);

  await assert.rejects(failed, /Temporary storage failure/);
  const saved = await successful;
  assert.deepEqual((await loadAuditHistory("alice")).map((audit) => audit.id), [saved.id]);
});
