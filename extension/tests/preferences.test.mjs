import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

async function module(path) {
  const { outputFiles } = buildSync({ entryPoints: [new URL(path, import.meta.url).pathname],
    bundle: true, platform: "node", format: "esm", write: false });
  return import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);
}
const { normalizePreferences, loadPreferences, savePreferences } = await module("../src/settings.ts");
const { inputTokenCost, inputTokenRate, formatUsd } = await module("../src/pricing.ts");

test("existing preferences migrate with auto-fill off and prices unset", () => {
  const value = normalizePreferences({ validatorPassScore: 8, maxOptimizationAttempts: 3 });
  assert.equal(value.validatorPassScore, 8);
  assert.equal(value.maxOptimizationAttempts, 3);
  assert.equal(value.autoApplyOptimizedPrompt, false);
  assert.deepEqual(value.inputTokenPrices, { chatgpt: null, claude: null });
});

test("auto-fill requires an explicit boolean opt-in and invalid prices stay unset", () => {
  const value = normalizePreferences({ autoApplyOptimizedPrompt: "true", inputTokenPrices: { chatgpt: -1, claude: Infinity } });
  assert.equal(value.autoApplyOptimizedPrompt, false);
  assert.deepEqual(value.inputTokenPrices, { chatgpt: null, claude: null });
  assert.equal(normalizePreferences({ autoApplyOptimizedPrompt: true }).autoApplyOptimizedPrompt, true);
});

test("custom rates remain separate and support both free models and small decimals", () => {
  const value = normalizePreferences({ inputTokenPrices: { chatgpt: 0, claude: 0.00025 } });
  assert.equal(inputTokenRate(value.inputTokenPrices, "chatgpt"), 0);
  assert.equal(inputTokenRate(value.inputTokenPrices, "claude"), 0.00025);
  assert.equal(inputTokenRate(value.inputTokenPrices, "other"), null);
});

test("preferences round-trip through extension storage", async () => {
  let stored = {};
  globalThis.chrome = { storage: { local: {
    get: async () => stored, set: async (value) => { stored = structuredClone(value); },
  } } };
  const preferences = normalizePreferences({ autoApplyOptimizedPrompt: true, inputTokenPrices: { chatgpt: 0.005, claude: 0.003 } });
  await savePreferences(preferences);
  assert.deepEqual(await loadPreferences(), preferences);
});

test("costs use price per 1,000 tokens and never treat missing prices as free", () => {
  assert.equal(inputTokenCost(1000, 0.003), 0.003);
  assert.equal(inputTokenCost(500, 0.003), 0.0015);
  assert.equal(inputTokenCost(500, 0), 0);
  for (const tokens of [null, undefined, -1, Infinity]) assert.equal(inputTokenCost(tokens, 0.003), null);
  assert.equal(inputTokenCost(500, null), null);
  assert.equal(inputTokenCost(500, NaN), null);
  assert.equal(formatUsd(0.0000001), "<$0.000001");
});
