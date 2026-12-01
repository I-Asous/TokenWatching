import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/modelDetect.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { modelFromLabel, modelName, readSelectedModel } =
  await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

function button(text, { hidden = false, ariaLabel = null } = {}) {
  return { textContent: text, getAttribute: (name) => name === "aria-label" ? ariaLabel : null,
    closest: () => hidden ? {} : null };
}
function page(elements) {
  return { querySelectorAll: (selector) => elements[selector] ?? [] };
}

test("Claude picker labels become model ids", () => {
  assert.equal(modelFromLabel("Opus 5.5", "claude"), "claude-opus-5-5");
  assert.equal(modelFromLabel("Claude Sonnet 5", "claude"), "claude-sonnet-5");
  assert.equal(modelFromLabel("Haiku 4.5 ⌄", "claude"), "claude-haiku-4-5");
  assert.equal(modelFromLabel("Fable 5.2", "claude"), "claude-fable-5-2");
  assert.equal(modelFromLabel("Choose a model", "claude"), null);
});

test("ChatGPT picker labels become model ids, and Auto says nothing", () => {
  assert.equal(modelFromLabel("ChatGPT 5.1 Thinking", "chatgpt"), "gpt-5.1");
  assert.equal(modelFromLabel("GPT-4o mini", "chatgpt"), "gpt-4o-mini");
  assert.equal(modelFromLabel("GPT-5", "chatgpt"), "gpt-5");
  assert.equal(modelFromLabel("ChatGPT Auto", "chatgpt"), null);
  // a Claude name on ChatGPT's page isn't read as a model
  assert.equal(modelFromLabel("Opus 5.5", "chatgpt"), null);
});

test("the picker is read from the first selector whose label names a model, skipping hidden ones", () => {
  const doc = page({
    '[data-testid="model-selector-dropdown"]': [button("Sonnet 5.5", { hidden: true }), button("Opus 5.5")],
    'button[aria-haspopup="menu"]': [button("Haiku 4.5")],
  });
  assert.equal(readSelectedModel(doc, "claude"), "claude-opus-5-5");
  assert.equal(readSelectedModel(page({ 'button[aria-label*="model" i]': [button("", { ariaLabel: "Model: GPT-5" })] }),
    "chatgpt"), "gpt-5");
  // nothing reads as a model: null, and the run counts and prices by site alone
  assert.equal(readSelectedModel(page({ 'button[aria-haspopup="menu"]': [button("Share")] }), "claude"), null);
});

test("model ids get short display names", () => {
  assert.equal(modelName("claude-opus-5-5"), "Opus 5.5");
  assert.equal(modelName("claude-sonnet-5"), "Sonnet 5");
  assert.equal(modelName("gpt-4o-mini"), "GPT-4o mini");
  assert.equal(modelName("gpt-5.1"), "GPT-5.1");
});
