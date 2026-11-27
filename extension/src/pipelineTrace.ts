export type PipelineRunStatus = "running" | "complete" | "needs-input" | "failed";
export type PipelineStep = { stage: string; startedAt: number; endedAt?: number };
export type PipelineRun = { label: string; status: PipelineRunStatus; steps: PipelineStep[] };

const STAGES: Record<string, string> = {
  preparing: "Preparing request",
  uploading: "Uploading attachments",
  "audit-request": "Requesting audit",
  auditing: "Auditor",
  optimizing: "Optimizer",
  validating: "Validator",
};

export function pipelineStageLabel(stage: string, previousStage?: string): string {
  if (stage === "optimizing" && previousStage === "validating") return "Reviewing validation";
  return STAGES[stage] ?? "Processing";
}

export function startPipelineRun(label: string, now = Date.now()): PipelineRun {
  return { label, status: "running", steps: [{ stage: "preparing", startedAt: now }] };
}

export function advancePipelineRun(runs: PipelineRun[], stage: string, now = Date.now()): PipelineRun[] {
  const last = runs.at(-1);
  if (!last || last.status !== "running" || last.steps.at(-1)?.stage === stage) return runs;
  return [...runs.slice(0, -1), { ...last, steps: [
    ...last.steps.map((step, index) => index === last.steps.length - 1 ? { ...step, endedAt: now } : step),
    { stage, startedAt: now },
  ] }];
}

export function finishPipelineRun(runs: PipelineRun[], status: Exclude<PipelineRunStatus, "running">,
  now = Date.now()): PipelineRun[] {
  const last = runs.at(-1);
  if (!last || last.status !== "running") return runs;
  return [...runs.slice(0, -1), { ...last, status, steps: last.steps.map((step, index) =>
    index === last.steps.length - 1 ? { ...step, endedAt: now } : step) }];
}
