import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/settings.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { DEFAULT_PREFERENCES, normalizePreferences, loadPreferences, savePreferences,
  loadSkipCleanIntro, saveSkipCleanIntro } =
  await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("older validator settings do not change the supported preferences", () => {
  assert.deepEqual(normalizePreferences({ validatorPassScore: 8, maxOptimizationAttempts: 3 }), {
    autoApplyOptimizedPrompt: false, showTokenChip: true,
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
  const preferences = normalizePreferences({ autoApplyOptimizedPrompt: true });
  await savePreferences(preferences);
  assert.deepEqual(await loadPreferences(), preferences);
  assert.equal(stored.unrelatedPreference, true);
  delete globalThis.chrome;
});

test("the token chip is on unless it was explicitly turned off", () => {
  assert.equal(DEFAULT_PREFERENCES.showTokenChip, true);
  assert.equal(normalizePreferences({}).showTokenChip, true);
  assert.equal(normalizePreferences({ showTokenChip: "false" }).showTokenChip, true);
  assert.equal(normalizePreferences({ showTokenChip: false }).showTokenChip, false);
});

test("the Clean popup opt-out persists alongside the other preferences", async () => {
  const stored = {};
  globalThis.chrome = { storage: { local: {
    get: async () => stored, set: async (value) => { Object.assign(stored, structuredClone(value)); },
  } } };
  try {
    assert.equal(await loadSkipCleanIntro(), false);
    await saveSkipCleanIntro();
    await savePreferences({ ...DEFAULT_PREFERENCES, showTokenChip: false });
    assert.equal(await loadSkipCleanIntro(), true);
    assert.equal((await loadPreferences()).showTokenChip, false);
  } finally {
    delete globalThis.chrome;
  }
});
