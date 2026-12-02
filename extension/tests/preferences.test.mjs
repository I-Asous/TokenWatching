import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/settings.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { DEFAULT_PREFERENCES, normalizePreferences, loadPreferences, savePreferences, STRICTNESS_SCORES, strictnessFor,
  loadSkipCleanIntro, saveSkipCleanIntro } =
  await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("existing preferences migrate with auto-fill off and retain validator and attempt settings", () => {
  assert.deepEqual(normalizePreferences({ validatorPassScore: 8, maxOptimizationAttempts: 3 }), {
    validatorPassScore: 8, maxOptimizationAttempts: 3, autoApplyOptimizedPrompt: false, showTokenChip: true,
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

test("strictness words map to validator scores, and older saved scores show under the nearest word", () => {
  assert.deepEqual(STRICTNESS_SCORES, { auto: null, lenient: 5, standard: 6, strict: 8 });
  for (const [word, score] of Object.entries(STRICTNESS_SCORES)) assert.equal(strictnessFor(score), word);
  assert.deepEqual([1, 5, 6, 7, 8, 10].map(strictnessFor), ["lenient", "lenient", "standard", "standard", "strict", "strict"]);
});
