import { pipelineStageLabel, type PipelineRun } from "../pipelineTrace";

const STATUS = { running: "In progress", complete: "Complete", "needs-input": "Clarification requested", failed: "Stopped" };

function elapsed(start: number, end: number): string {
  const seconds = Math.max(0, end - start) / 1000;
  return seconds < 1 ? "<1 s" : `${seconds.toFixed(1)} s`;
}

export default function PipelineTrace({ runs, live }: { runs: PipelineRun[]; live?: boolean }) {
  const latest = runs.at(-1);
  if (!latest) return null;
  const current = latest.steps.at(-1);
  const status = live && current ? pipelineStageLabel(current.stage, latest.steps.at(-2)?.stage) : STATUS[latest.status];
  return <details className="pipeline-trace">
    <summary>
      <span>Trace</span>
      <span className={`pipeline-trace-status pipeline-trace-${latest.status}`} aria-live={live ? "polite" : undefined}>{status}</span>
    </summary>
    <div className="pipeline-trace-body">
      {runs.map((run, runIndex) => <section className="pipeline-trace-run" key={runIndex} aria-label={`${run.label} ${runIndex + 1}`}>
        <div className="pipeline-trace-run-heading"><strong>{run.label}{runs.length > 1 ? ` · Run ${runIndex + 1}` : ""}</strong><span>{STATUS[run.status]}</span></div>
        <ol>
          {run.steps.map((step, index) => {
            const isLast = index === run.steps.length - 1;
            const state = !isLast ? "complete" : run.status;
            const label = state === "running" ? "In progress" : state === "failed" ? "Stopped here" : "Finished";
            const previousStage = run.steps[index - 1]?.stage;
            const resumedOptimizer = step.stage === "optimizing" && previousStage === "validating";
            return <li className={`pipeline-trace-step pipeline-trace-step-${state}`} key={index}>
              <span className="pipeline-trace-marker" aria-hidden="true">{state === "running" ? "•" : state === "failed" ? "!" : "✓"}</span>
              <div><strong>{pipelineStageLabel(step.stage, previousStage)}</strong><small>{label}{resumedOptimizer ? " · Optimizer resumed" : ""}</small></div>
              {step.endedAt !== undefined && <span className="pipeline-trace-duration">{elapsed(step.startedAt, step.endedAt)}</span>}
            </li>;
          })}
        </ol>
      </section>)}
      {!live && <p>Stages received during this session. Steps can repeat or be skipped; times reflect when updates reached the extension.</p>}
    </div>
  </details>;
}
