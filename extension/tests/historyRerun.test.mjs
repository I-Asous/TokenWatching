import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/historyRerun.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { rerunHistoryPrompt } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("History reruns request the full pass using the original prompt and its platform", async () => {
  for (const target of ["chatgpt", "claude"]) {
    const requests = [];
    const item = { org_prompt_txt: "Please explain these requirements. Thanks!", target };
    await rerunHistoryPrompt(item, async (request) => { requests.push(request); return { finalPrompt: "A result", wasOptimized: true }; }, () => {});
    assert.deepEqual(requests, [{ prompt: item.org_prompt_txt, target, optimizeFurther: true }]);
  }
});

test("old records without a platform retain the existing ChatGPT fallback", async () => {
  await rerunHistoryPrompt({ org_prompt_txt: "Hello", target: "" }, async (request) => {
    assert.equal(request.target, "chatgpt");
    assert.equal(request.optimizeFurther, true);
    return { finalPrompt: "Hello", wasOptimized: false };
  }, () => {});
});

test("reruns preserve streamed progress and actual audit findings in the result", async () => {
  const stages = [];
  const result = { finalPrompt: "A shorter prompt", wasOptimized: true,
    auditResult: { token_count: 250, severity: "Medium", issues: ["Repeated request"] } };
  const returned = await rerunHistoryPrompt({ org_prompt_txt: "A longer prompt", target: "claude" }, async (_request, onStage) => {
    for (const stage of ["auditing", "optimizing", "validating"]) onStage(stage);
    return result;
  }, (stage) => stages.push(stage));
  assert.deepEqual(stages, ["auditing", "optimizing", "validating"]);
  assert.deepEqual(returned, result);
});

test("failed reruns surface errors instead of creating a successful result", async () => {
  await assert.rejects(rerunHistoryPrompt({ org_prompt_txt: "Hello", target: "chatgpt" }, async () => {
    throw new Error("Optimization failed");
  }, () => {}), /Optimization failed/);
});
