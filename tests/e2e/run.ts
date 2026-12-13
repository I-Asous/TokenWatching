// End-to-end test: sends prompts through the extension's own client code to a local backend, the agents and Supabase,
// as one real test user, and checks nothing breaks. See README.md for how to run it

import { spawn, spawnSync } from "node:child_process";
import { createWriteStream, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { parseArgs } from "node:util";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
// everything below from extension/src is the code the extension ships, imported as is, not copied
import { useApi } from "../../extension/src/api";
import {
  agentMessage, askedClarifications, askedQuestions, canReply, MAX_PROMPT_LENGTH, optimizationMessage, runOrchestration,
  SAVED_WAIT_MS, userMessage, type ChatMessage, type OrchestrationRequest, type OrchestrationResponse,
} from "../../extension/src/orchestrator";
import { advancePipelineRun, finishPipelineRun, startPipelineRun, type PipelineRun } from "../../extension/src/pipelineTrace";
import { restoreRecords } from "../../extension/src/redactions";
import type { PromptActivity } from "../../extension/src/types";
import ChatReply from "../../extension/src/components/ChatReply";
import DiffText from "../../extension/src/components/DiffText";
import PipelineTrace from "../../extension/src/components/PipelineTrace";
import QuestionBlanks from "../../extension/src/components/QuestionBlanks";
import ValidationScore from "../../extension/src/components/ValidationScore";

// one prompt from the cases file; target, model, optimizeFurther, replies and path only come from tests/e2e/prompts.jsonl
type Case = {
  id: string; category: string; prompt: string; expect?: string; path?: string; target?: "chatgpt" | "claude" | null;
  model?: string; optimizeFurther?: boolean; replies?: string[];
};
// what one request did: the checks it passed, its error, its timing, and what came back
type Pass = {
  // transport: an answer came back. result: it matches the backend's schema. saved: "saved" arrived. history: the prompt
  // is in GET /prompt-w-optimized. display: it renders. deleted: only on the free pass, set once per prompt
  pass: { transport: boolean; result: boolean; saved: boolean; history: boolean; display: boolean; deleted?: boolean; redacted?: boolean };
  // false when the diff view doesn't read as the final prompt (DiffText hides added words); reported, not a check
  diffFaithful: boolean | null;
  error: string | null;
  // milliseconds spent in each stage, plus total, saved, history and delete
  latency: Record<string, number>;
  // what the backend decided: why the Optimizer was skipped (null when it ran), how many questions it asked,
  // whether it offered the paid rewrite, and whether the prompt changed
  got?: { optimizerSkipped: string | null; asked: number; canOptimizeFurther: boolean; changed: boolean };
  // the full result, kept in memory for the schema check at the end; not written to the results file
  result?: OrchestrationResponse;
};
// one prompt's free pass, plus its paid pass and chat replies when it has them
type Row = Pass & { id: string; category: string; expect?: string; path?: string; llm: Pass | null; replies: Pass[] };

// command-line flags, explained in README.md
const { values } = parseArgs({
  options: {
    limit: { type: "string" },
    concurrency: { type: "string", default: "4" },
    "llm-sample": { type: "string", default: "20" },
    cases: { type: "string", default: "evals/prompts.jsonl" },
  },
});

// the test user's long-lived Clerk token (see README); stops right away if it has expired
const token = process.env.E2E_TOKEN;
if (!token) throw new Error("Set E2E_TOKEN to a long-lived Clerk token (tests/e2e/README.md)");
// a JWT is three base64 parts separated by dots; the middle one holds its claims, including exp (expiry, in seconds)
const { exp } = JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString());
if (exp * 1000 < Date.now()) throw new Error(`E2E_TOKEN expired at ${new Date(exp * 1000).toISOString()}`);

// --limit takes evenly spaced prompts; ones Chatbox refuses to send (empty or over the limit) are left out
const cases: Case[] = readFileSync(values.cases, "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line));
// with --limit 20 out of 1000, this takes rows 0, 50, 100, ... so the sample covers every part of the file
const count = Math.min(Number(values.limit ?? cases.length), cases.length);
const selected = Array.from({ length: count }, (_, index) => cases[Math.floor(index * cases.length / count)]);
// Chatbox trims the prompt and refuses empty ones or ones over MAX_PROMPT_LENGTH, so those never reach the backend
const blockedByExtension = (row: Case) => !row.prompt.trim() || row.prompt.trim().length > MAX_PROMPT_LENGTH;
const rows = selected.filter((row) => !blockedByExtension(row));

// prompts that also get the paid pass: rows with optimizeFurther, plus --llm-sample spread across expect values
const sampleSize = Math.min(Number(values["llm-sample"]), rows.length);
const paid = new Set(rows.filter((row) => row.optimizeFurther).map((row) => row.id));
if (sampleSize > 0) {
  // each expect value gets its share of the sample (at least 1), picked evenly through its rows, so reruns pick the same ones
  for (const expect of new Set(rows.map((row) => row.expect))) {
    const group = rows.filter((row) => row.expect === expect);
    const size = Math.min(group.length, Math.max(1, Math.round(sampleSize * group.length / rows.length)));
    for (let index = 0; index < size; index++) paid.add(group[Math.floor(index * group.length / size)].id);
  }
}
// the paid pass and replies send the user's own Anthropic key, like the extension does from Settings
const apiKey = process.env.ANTHROPIC_API_KEY;
if ((paid.size || rows.some((row) => row.replies?.length)) && !apiKey) {
  throw new Error("Set ANTHROPIC_API_KEY: some prompts get the paid pass or chat replies");
}

// starts its own backend and keeps its log, to check for crashes, tracebacks and 5xx responses at the end
const base = import.meta.env.VITE_API_URL;
// results go to evals/results/e2e/e2e-<time>.jsonl, .summary.json and .backend.log
mkdirSync("evals/results/e2e", { recursive: true });
const out = `evals/results/e2e/e2e-${new Date().toISOString().slice(0, 19).replace(/:/g, "")}`;
const log = createWriteStream(`${out}.backend.log`);
const backend = spawn("uvicorn", ["main:app", "--port", new URL(base).port], {
  // run from backend/ like `uvicorn main:app` normally is; PYTHONPATH=.. lets it import agents/ from the repo root
  cwd: "backend", env: { ...process.env, PYTHONPATH: ".." },
});
backend.stdout.pipe(log);
backend.stderr.pipe(log);
// stops the backend even if the test crashes, so no stray uvicorn is left running
process.on("exit", () => backend.kill());
console.log(`backend pid ${backend.pid}, log ${out}.backend.log, token expires ${new Date(exp * 1000).toISOString()}`);

// waits until the backend answers before sending anything
for (let second = 0; !(await fetch(`${base}/`).then((response) => response.ok, () => false)); second++) {
  if (backend.exitCode !== null) throw new Error(`backend exited with ${backend.exitCode}, see ${out}.backend.log`);
  if (second > 180) throw new Error("backend did not start within 3 minutes");
  await new Promise((resolve) => setTimeout(resolve, 1000));
}

// Node's WebSocket sends no Origin, and the backend only accepts the extension's, so every socket gets it
const NativeWebSocket = globalThis.WebSocket;
globalThis.WebSocket = class extends NativeWebSocket {
  constructor(url: string | URL) {
    // Node 24's WebSocket accepts extra headers here (browsers don't); `as never` only quiets the browser typing
    super(url, { headers: { Origin: "chrome-extension://imjnnfejbooilgjlllcnkghkckcbmgdn" } } as never);
  }
};

const storage: Record<string, unknown> = {};
Object.assign(globalThis, {
  chrome: {
    storage: {
      local: {
        get: async (keys: string | string[]) =>
          Object.fromEntries([keys].flat().filter((key) => key in storage).map((key) => [key, storage[key]])),
        set: async (items: Record<string, unknown>) => { Object.assign(storage, items); },
      },
    },
  },
});

// useApi is a React hook, so it's called inside a render once to get the extension's real fetch helper
// the returned function is a plain fetch wrapper that adds the token, so it keeps working after the render ends
let api!: ReturnType<typeof useApi>;
renderToStaticMarkup(createElement(() => { api = useApi(); return null; }));

// the text a person would see in rendered markup, leaving out what DiffText marks as removed
function visible(html: string): string {
  // drops removed spans, then every tag, then turns HTML escapes back into characters and collapses spaces
  return html.replace(/<span class="del"[^>]*>.*?<\/span>/gs, "").replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, "\"").replace(/&#x27;/g, "'").replace(/&amp;/g, "&")
    .replace(/\s+/g, " ").trim();
}

// renders a result with the components Chatbox shows it with
function renderChat(prompt: string, result: OrchestrationResponse, traceRuns: PipelineRun[]): string {
  const clarifications = askedClarifications(result);
  // the same validation Chatbox shows in "why": the best passing attempt that produced the final prompt
  const validation = (result.attempts ?? [])
    .filter((attempt) => attempt.passed && attempt.optimizedPrompt === result.finalPrompt && Number.isFinite(attempt.qualityScore))
    .sort((a, b) => b.qualityScore - a.qualityScore)[0];
  return renderToStaticMarkup(createElement("div", null,
    !result.wasOptimized && createElement("p", { className: "meta" }, optimizationMessage(result)),
    // questions show as blanks to fill in; otherwise the reply box. The callbacks do nothing, nobody clicks here
    clarifications.length
      ? createElement(QuestionBlanks, {
        prompt, clarifications, answers: [], disabled: false, onAnswers: () => {}, onSend: async () => true,
        onSkip: () => {}, onTypeInstead: () => {},
      })
      : createElement(ChatReply, { disabled: false, asking: false, onSend: async () => true }),
    validation && createElement(ValidationScore, { score: validation.qualityScore, passed: validation.passed }),
    createElement(PipelineTrace, { runs: traceRuns })));
}

// renders a History row the way Activity does
function renderHistory(item: PromptActivity): string {
  // a diff when a different rewrite was saved, otherwise the original prompt, same condition as Activity.tsx
  return renderToStaticMarkup(item.optimized_prompt_txt && item.optimized_prompt_txt !== item.org_prompt_txt
    ? createElement(DiffText, { original: item.org_prompt_txt, result: item.optimized_prompt_txt })
    : createElement("p", { className: "result-prompt" }, item.org_prompt_txt));
}

// sends one request through the extension's runOrchestration and checks it: the answer arrived, "saved" came,
// the prompt is in History, and it renders. Whether the result matches the backend's schema is checked at the end
async function check(body: OrchestrationRequest, label: string): Promise<Pass> {
  const start = Date.now();
  const outcome: Pass = {
    pass: { transport: false, result: false, saved: false, history: false, display: false },
    diffFaithful: null, error: null, latency: {},
  };
  // the time before the first stage message (opening the socket, the backend starting the run) counts as "connect"
  let stage = "connect";
  let last = start;
  // the trace Chatbox shows under a result, built with the extension's own pipelineTrace helpers
  let traceRuns = [startPipelineRun(label, start)];
  // times each stage and builds the same trace Chatbox shows
  const move = (next: string) => {
    const now = Date.now();
    // a stage can come back (the Optimizer resumes after the Validator), so its time adds up
    outcome.latency[stage] = (outcome.latency[stage] ?? 0) + now - last;
    stage = next;
    last = now;
    traceRuns = advancePipelineRun(traceRuns, next, now);
  };
  // a promise that resolves when the backend's "saved" message arrives (runOrchestration calls onSaved)
  let markSaved = () => {};
  const saved = new Promise<void>((resolve) => { markSaved = resolve; });

  // runOrchestration only resolves when the extension's isResult() accepted the result. It rejects on a "failed" stage,
  // a 1008 close, a lost connection or its 180s timeout, and that error message is recorded as is
  let result: OrchestrationResponse;
  try {
    result = await runOrchestration(base, token!, body, move, new AbortController().signal, { onSaved: () => markSaved() });
  } catch (error) {
    outcome.error = (error as Error).message;
    return outcome;
  }
  move("done");
  outcome.latency.total = Date.now() - start;
  outcome.pass.transport = true;
  outcome.result = result;
  outcome.got = {
    // the backend sends optimizerSkipped, but the extension's type doesn't list it, hence the cast
    optimizerSkipped: (result as { optimizerSkipped?: string | null }).optimizerSkipped ?? null,
    asked: askedQuestions(result).length,
    canOptimizeFurther: Boolean(result.canOptimizeFurther),
    changed: result.finalPrompt !== body.prompt,
  };
  // an agent API call failed but a result still came back (the original or the free cleanup); noted, not a failed check
  if (result.error) outcome.error = `agent error: ${result.error}`;
  traceRuns = finishPipelineRun(traceRuns, result.error ? "failed" : askedQuestions(result).length ? "needs-input" : "complete");

  // the backend sends "saved" after the result, once the run's history is written
  const doneAt = Date.now();
  // waits one second longer than the extension keeps its socket open for "saved"
  let timer: ReturnType<typeof setTimeout> | undefined;
  outcome.pass.saved = await Promise.race([
    saved.then(() => true),
    new Promise<boolean>((resolve) => { timer = setTimeout(resolve, SAVED_WAIT_MS + 1000, false); }),
  ]);
  clearTimeout(timer);
  outcome.latency.saved = Date.now() - doneAt;
  if (!outcome.pass.saved) outcome.error ??= "no saved message";

  // the same request the History tab makes; this run's prompt must be in it
  const historyAt = Date.now();
  let item: PromptActivity | undefined;
  let shown: PromptActivity | undefined;
  try {
    const history: PromptActivity[] = await api("/prompt-w-optimized");
    item = history.find((entry) => entry.org_prompt_id === result.prompt_id);
    outcome.pass.history = Boolean(item);
    if (!item) outcome.error ??= `prompt ${result.prompt_id} missing from history`;
    if (item) [shown] = await restoreRecords([item]);
  } catch (error) {
    outcome.error ??= `history: ${(error as Error).message}`;
  }
  outcome.latency.history = Date.now() - historyAt;

  const privateValues = Object.values(result.redactions ?? {});
  if (item && shown && privateValues.length) {
    const stored = `${item.org_prompt_txt}\n${item.optimized_prompt_txt ?? ""}`;
    const leaked = privateValues.some((value) => stored.includes(value));
    outcome.pass.redacted = !leaked && shown.org_prompt_txt === body.prompt;
    if (leaked) outcome.error ??= "private value saved unmasked in history";
    else if (!outcome.pass.redacted) outcome.error ??= "history prompt not restored to the original";
  }

  try {
    // rendering throws if a component can't handle this result; an asked question must be visible
    const chat = visible(renderChat(body.prompt, result, traceRuns));
    const question = askedClarifications(result)[0]?.question;
    if (shown) renderHistory(shown);
    outcome.pass.display = !question || chat.includes(visible(question));
    if (!outcome.pass.display) outcome.error ??= "asked question not in rendered markup";
    // the diff view only exists when the prompt changed
    if (body.prompt !== result.finalPrompt) {
      outcome.diffFaithful = visible(renderToStaticMarkup(createElement(DiffText, { original: body.prompt, result: result.finalPrompt })))
        === visible(result.finalPrompt);
    }
  } catch (error) {
    outcome.error ??= `render: ${(error as Error).message}`;
  }
  return outcome;
}

// --concurrency prompts at a time. Each one: free pass, paid pass if picked, chat replies, then delete
const records: Row[] = new Array(rows.length);
// every request one prompt made: free pass, paid pass, replies
const allPasses = (record: Row) => [record, ...(record.llm ? [record.llm] : []), ...record.replies];
let next = 0;
let finished = 0;
// N workers share one counter; each takes the next prompt when it finishes its last, so N run at once
await Promise.all(Array.from({ length: Number(values.concurrency) }, async () => {
  while (next < rows.length) {
    const index = next++;
    const row = rows[index];
    const prompt = row.prompt.trim();
    // the request Chatbox sends when you press Enter: the free pass
    const body: OrchestrationRequest = { prompt, target: row.target === undefined ? "chatgpt" : row.target, model: row.model };
    const free = await check(body, "Free cleanup");
    const promptId = free.result?.prompt_id;
    // "Make it clearer": the same prompt again with optimizeFurther and the prompt_id of the free run, like Chatbox.tsx
    const llm = paid.has(row.id) && promptId !== undefined
      ? await check({ ...body, optimizeFurther: true, apiKey, prompt_id: promptId }, "Make it clearer")
      : null;
    // each reply is sent the way Chatbox's sendReply sends it, until canReply says the thread is full
    const replies: Pass[] = [];
    // the thread starts with the agent's side of the latest result, as Chatbox keeps it
    let latest = (llm ?? free).result;
    let thread: ChatMessage[] = latest ? [agentMessage(latest)] : [];
    for (const text of row.replies ?? []) {
      if (!latest || !canReply(thread)) break;
      thread = [...thread, userMessage(text)];
      const reply = await check({ ...body, conversation: thread, prompt_id: promptId, optimizeFurther: true, apiKey }, "Chat reply");
      replies.push(reply);
      latest = reply.result;
      if (latest) thread = [...thread, agentMessage(latest)];
    }
    // cleanup, the way the trash button does it, so the test user's history ends up empty
    free.pass.deleted = false;
    if (promptId !== undefined) {
      const deleteAt = Date.now();
      try {
        await api(`/prompts/${promptId}`, { method: "DELETE" });
        free.pass.deleted = true;
      } catch (error) {
        free.error ??= `delete: ${(error as Error).message}`;
      }
      free.latency.delete = Date.now() - deleteAt;
    }
    records[index] = { id: row.id, category: row.category, expect: row.expect, path: row.path, ...free, llm, replies };
    // one progress line per prompt: its first error, or ok
    const tags = `${llm ? " +llm" : ""}${replies.length ? ` +${replies.length} replies` : ""}`;
    console.log(`${++finished}/${rows.length} ${row.id}${tags} ${allPasses(records[index]).find((pass) => pass.error)?.error ?? "ok"}`);
  }
}));

// checks every result against the backend's OrchestrationResult (validate.py)
const passes = records.flatMap(allPasses).filter((pass) => pass.result);
// one Python process checks them all: one result per line in, one null-or-error per line out, in the same order
const schema = spawnSync("python3", ["tests/e2e/validate.py"], {
  input: passes.map((pass) => JSON.stringify(pass.result)).join("\n"), encoding: "utf8", maxBuffer: 1 << 26,
});
if (schema.status !== 0) throw new Error(`validate.py failed: ${schema.stderr}`);
schema.stdout.split("\n").filter(Boolean).forEach((line, index) => {
  const error = JSON.parse(line);
  passes[index].pass.result = error === null;
  if (error) passes[index].error ??= `schema: ${error}`;
});

// the backend must still be running at the end
// exitCode and signalCode stay null while the process is running
const alive = backend.exitCode === null && backend.signalCode === null;
backend.kill();
await new Promise((resolve) => backend.once("exit", resolve));
// waits for the log file to be fully written before reading it
await new Promise((resolve) => log.end(resolve));
const backendLog = readFileSync(`${out}.backend.log`, "utf8");

// p50, p95 and max per stage: p50 is a typical request, p95 the slowest 1 in 20
function percentiles(latencies: Record<string, number>[]) {
  return Object.fromEntries([...new Set(latencies.flatMap(Object.keys))].map((stage) => {
    const sorted = latencies.map((latency) => latency[stage]).filter((value) => value !== undefined).sort((a, b) => a - b);
    return [stage, { p50: sorted[Math.floor(sorted.length * 0.5)], p95: sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))], max: sorted.at(-1) }];
  }));
}

// share of requests that passed each check, from 0 to 1
function rates(list: Pass[]) {
  return Object.fromEntries(Object.keys(list[0]?.pass ?? {}).map((key) =>
    [key, list.filter((pass) => pass.pass[key as keyof Pass["pass"]]).length / list.length]));
}

const llms = records.flatMap((record) => record.llm ? [record.llm] : []);
const replies = records.flatMap((record) => record.replies);
// prompt ids grouped by error message, so the same failure shows up once with every prompt it hit
const failures: Record<string, string[]> = {};
for (const record of records) {
  for (const pass of allPasses(record)) {
    if (pass.error) (failures[pass.error.slice(0, 200)] ??= []).push(record.id);
  }
}
// whether each labeled prompt took the path it was written for; reported only, never fails the run
const pathChecks: Record<string, (record: Row) => boolean> = {
  // free: the free cleanup finished it and didn't offer "Make it clearer"
  free: (record) => record.got?.canOptimizeFurther === false,
  // ai: the Optimizer was called in the paid pass or any reply (optimizerSkipped is null when it ran)
  ai: (record) => [record.llm, ...record.replies].some((pass) => pass?.got && pass.got.optimizerSkipped === null),
  // kept: the paid pass gave the prompt back unchanged
  kept: (record) => record.llm?.got?.changed === false,
  // ask: the paid pass asked clarifying questions
  ask: (record) => (record.llm?.got?.asked ?? 0) > 0,
  // blocked: the Optimizer was skipped by one of the two safety rules
  blocked: (record) => ["type", "notEnglish"].includes(record.llm?.got?.optimizerSkipped ?? ""),
};
// for each path label used in the cases file: how many rows, how many did it, and which didn't
const paths = Object.fromEntries(Object.entries(pathChecks).flatMap(([path, matches]) => {
  const group = records.filter((record) => record.path === path);
  return group.length
    ? [[path, { rows: group.length, matched: group.filter(matches).length, missed: group.filter((record) => !matches(record)).map((record) => record.id) }]]
    : [];
}));
// uvicorn writes access lines like `"GET / HTTP/1.1" 500`, so a 5xx shows up as `" 5xx `
const backendSummary = {
  pid: backend.pid,
  alive,
  tracebacks: backendLog.split("Traceback").length - 1,
  serverErrors: backendLog.split("\n").filter((line) => /" 5\d\d /.test(line)).length,
};
// the run passes only if every check passed for every request and the backend stayed clean
const allPassed = records.flatMap(allPasses).every((pass) => !Object.values(pass.pass).includes(false));
const summary = {
  prompts: records.length,
  llmSample: llms.length,
  replies: replies.length,
  // rows whose replies stopped early only because the thread hit the 20-message cap, not because one failed
  repliesCutByThreadCap: rows.flatMap((row, index) => (row.replies?.length ?? 0) > records[index].replies.length && records[index].replies.every((pass) => pass.result) ? [row.id] : []),
  blockedByExtension: selected.filter(blockedByExtension).map((row) => row.id),
  concurrency: Number(values.concurrency),
  pass: allPassed && backendSummary.alive && !backendSummary.tracebacks && !backendSummary.serverErrors,
  passRate: { free: rates(records), llm: rates(llms), replies: rates(replies) },
  paths,
  backend: backendSummary,
  errors: failures,
  diffHidesText: {
    free: records.filter((record) => record.diffFaithful === false).map((record) => record.id),
    llm: records.filter((record) => record.llm?.diffFaithful === false).map((record) => record.id),
  },
  latencyMs: {
    free: percentiles(records.map((record) => record.latency)),
    llm: percentiles(llms.map((pass) => pass.latency)),
    replies: percentiles(replies.map((pass) => pass.latency)),
  },
};

// the results file keeps the checks, errors, timing and got for each request, but not the full results
const withoutResult = ({ result, ...pass }: Pass) => pass;
writeFileSync(`${out}.jsonl`, records.map(({ result, llm, replies, ...record }) =>
  JSON.stringify({ ...record, llm: llm && withoutResult(llm), replies: replies.map(withoutResult) })).join("\n") + "\n");
writeFileSync(`${out}.summary.json`, JSON.stringify(summary, null, 2) + "\n");
console.log(JSON.stringify({ ...summary, latencyMs: undefined }, null, 2));
console.log(`wrote ${out}.jsonl and ${out}.summary.json`);
// exit code 1 when the run failed, so a script or CI can tell
process.exit(summary.pass ? 0 : 1);
