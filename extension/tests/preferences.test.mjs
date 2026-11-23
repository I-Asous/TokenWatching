import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/settings.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { DEFAULT_PREFERENCES, normalizePreferences, loadPreferences, savePreferences } =
  await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("existing preferences migrate with auto-fill off and retain validator and attempt settings", () => {
  assert.deepEqual(normalizePreferences({ validatorPassScore: 8, maxOptimizationAttempts: 3 }), {
    validatorPassScore: 8, maxOptimizationAttempts: 3, autoApplyOptimizedPrompt: false,
  });
  assert.deepEqual(normalizePreferences({ validatorPassScore: -1, maxOptimizationAttempts: 99 }), DEFAULT_PREFERENCES);
});

test("auto-fill requires an explicit boolean opt-in", () => {
  assert.equal(normalizePreferences({ autoApplyOptimizedPrompt: "true" }).autoApplyOptimizedPrompt, false);
  assert.equal(normalizePreferences({ autoApplyOptimizedPrompt: true }).autoApplyOptimizedPrompt, true);
});

test("preferences round-trip without overwriting unrelated extension storage", async () => {
  const stored = { unrelatedPreference: true };
  globalThis.chrome = { storage: { local: {
    get: async () => stored, set: async (value) => { Object.assign(stored, structuredClone(value)); },
  } } };
  const preferences = normalizePreferences({ autoApplyOptimizedPrompt: true, validatorPassScore: 7, maxOptimizationAttempts: 3 });
  await savePreferences(preferences);
  assert.deepEqual(await loadPreferences(), preferences);
  assert.equal(stored.unrelatedPreference, true);
  delete globalThis.chrome;
});
