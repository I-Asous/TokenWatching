import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

async function module(path) {
  const { outputFiles } = buildSync({ entryPoints: [new URL(path, import.meta.url).pathname],
    bundle: true, platform: "node", format: "esm", write: false });
  return import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);
}
const { loadApiKey, saveApiKey, removeApiKey } = await module("../src/settings.ts");

// Fake extension storage that keeps values in memory
function fakeStorage() {
  let stored = {};
  globalThis.chrome = { storage: { local: {
    get: async (key) => (key in stored ? { [key]: stored[key] } : {}),
    set: async (values) => { stored = { ...stored, ...values }; },
    remove: async (key) => { delete stored[key]; },
  } } };
}

// A saved key loads back unchanged
test("api key round-trips through extension storage", async () => {
  fakeStorage();
  assert.equal(await loadApiKey(), "");
  await saveApiKey("sk-ant-test-key");
  assert.equal(await loadApiKey(), "sk-ant-test-key");
});

// Removing the key leaves nothing behind
test("removing the api key clears it", async () => {
  fakeStorage();
  await saveApiKey("sk-ant-test-key");
  await removeApiKey();
  assert.equal(await loadApiKey(), "");
});
