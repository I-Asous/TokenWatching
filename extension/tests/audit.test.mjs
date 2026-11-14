import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/audit.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { runAudit } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);
const result = {
  auditResult: { token_count: 25, estimatedCost: 0.000075, severity: "Medium", issues: ["Removable filler"] },
  promptTypes: ["code"],
};

test("audit-only uses its dedicated endpoint and preserves the prompt and platform", async () => {
  for (const target of ["chatgpt", "claude"]) {
    const requests = [];
    const api = async (path, init) => { requests.push({ path, init }); return result; };
    const prompt = "Please write a guide. Thanks!";
    assert.deepEqual(await runAudit(api, { prompt, target }), result);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].path, "/orchestrator/audit");
    assert.equal(requests[0].init.method, "POST");
    assert.deepEqual(JSON.parse(requests[0].init.body), { prompt, target });
  }
});

test("missing or malformed findings cannot appear as a successful audit", async () => {
  for (const malformed of [null, {}, { ...result, auditResult: null },
    { ...result, auditResult: { ...result.auditResult, token_count: -1 } },
    { ...result, auditResult: { ...result.auditResult, issues: [42] } },
    { ...result, promptTypes: null }]) {
    await assert.rejects(runAudit(async () => malformed, { prompt: "Hello", target: "chatgpt" }), /audit response/);
  }
});

test("authentication or network errors are kept as errors", async () => {
  await assert.rejects(runAudit(async () => { throw new Error("Invalid or expired token"); },
    { prompt: "Hello", target: "chatgpt" }), /Invalid or expired token/);
});
