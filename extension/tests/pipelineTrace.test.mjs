import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/pipelineTrace.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { startPipelineRun, advancePipelineRun, finishPipelineRun, pipelineStageLabel } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("records observed stage transitions and repeated optimizer/validator passes without mutating prior snapshots", () => {
  const first = [startPipelineRun("Optimization", 100)];
  let runs = advancePipelineRun(first, "auditing", 200);
  assert.equal(first[0].steps[0].endedAt, undefined);
  assert.equal(advancePipelineRun(runs, "auditing", 250), runs);
  for (const [index, stage] of ["optimizing", "validating", "optimizing", "validating"].entries()) {
    runs = advancePipelineRun(runs, stage, 300 + index * 100);
  }
  runs = finishPipelineRun(runs, "complete", 800);
  assert.deepEqual(runs[0].steps.map((step) => step.stage),
    ["preparing", "auditing", "optimizing", "validating", "optimizing", "validating"]);
  assert.ok(runs[0].steps.every((step) => step.endedAt >= step.startedAt));
  assert.equal(runs[0].status, "complete");
  assert.deepEqual(runs[0].steps.map((step, index) => pipelineStageLabel(step.stage, runs[0].steps[index - 1]?.stage)),
    ["Preparing request", "Auditor", "Optimizer", "Validator", "Reviewing validation", "Validator"]);
  assert.equal(advancePipelineRun(runs, "auditing", 900), runs, "Late updates cannot reopen completed runs");
});

test("early completion and failures never invent unobserved optimizer or validator stages", () => {
  const runs = advancePipelineRun([startPipelineRun("Optimization", 10)], "auditing", 20);
  for (const status of ["complete", "failed", "needs-input"]) {
    const finished = finishPipelineRun(runs, status, 30);
    assert.deepEqual(finished[0].steps.map((step) => step.stage), ["preparing", "auditing"]);
    assert.equal(finished[0].status, status);
    assert.equal(finished[0].steps.at(-1).endedAt, 30);
  }
});

test("clarification reruns retain the earlier run and end independently", () => {
  const previous = finishPipelineRun([startPipelineRun("Optimization", 10)], "needs-input", 20);
  const runs = finishPipelineRun(advancePipelineRun([
    ...previous, startPipelineRun("Clarification rerun", 30),
  ], "optimizing", 40), "failed", 50);
  assert.equal(runs[0], previous[0]);
  assert.equal(runs[0].status, "needs-input");
  assert.equal(runs[1].status, "failed");
  assert.deepEqual(previous[0].steps.map((step) => step.stage), ["preparing"]);
});
