import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/orchestrator.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { runOrchestration, keepsPreviousResult, clarifyingQuestions, askedQuestions, agentMessage, userMessage, canReply,
  MAX_CONVERSATION_MESSAGES } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);
// Implements the shared backend's authenticated first message and stage/result events.
class Socket {
  static instances = [];
  constructor(url) { this.url = String(url); Socket.instances.push(this); }
  send(data) { this.request = JSON.parse(data); }
  close() { this.closed = true; }
  open() { this.onopen?.(); }
  message(data) { this.onmessage?.({ data: JSON.stringify(data) }); }
}
globalThis.WebSocket = Socket;

const result = {
  originalPrompt: "Please write a story. Thanks!", finalPrompt: "Write a story.",
  wasOptimized: true, auditResult: { issues: ["Politeness padding"], severity: "Medium", token_count: 10 },
  attempts: [], tokensSaved: 5, percentSaved: 50, changes: ["Removed filler"],
  promptTypes: ["creative"], error: null, canOptimizeFurther: true,
  needsClarification: false, questions: [],
};

function start(body = { prompt: result.originalPrompt, target: "chatgpt" }) {
  const controller = new AbortController();
  const stages = [];
  const promise = runOrchestration("https://example.test/api/", "session-token", body,
    (stage) => stages.push(stage), controller.signal);
  return { promise, controller, stages, socket: Socket.instances.at(-1) };
}

test("free cleanup authenticates, streams progress, returns details and closes", async () => {
  const { promise, socket, stages } = start();
  assert.equal(socket.url, "wss://example.test/api/orchestrator/ws");
  socket.open();
  assert.deepEqual(socket.request, { prompt: result.originalPrompt, target: "chatgpt", token: "session-token" });
  socket.message({ stage: "auditing" });
  socket.message({ stage: "done", result });
  assert.deepEqual(await promise, result);
  assert.deepEqual(stages, ["auditing"]);
  assert.equal(socket.closed, true);
  assert.equal(socket.onclose, null);
});

test("attached files are sent with the run", async () => {
  const context = [{ type: "file", file_link: "user/a.pdf", metadata: { name: "spec.pdf", size: 3, mime: "application/pdf" } }];
  const { promise, socket } = start({ prompt: "Summarize this", target: "claude", context });
  socket.open();
  assert.deepEqual(socket.request.context, context);
  socket.message({ stage: "done", result });
  await promise;
});

test("optional rewrite requests the full pass and retains validation details", async () => {
  const { promise, socket, stages } = start({ prompt: result.originalPrompt, target: "chatgpt", optimizeFurther: true });
  socket.open();
  assert.equal(socket.request.optimizeFurther, true);
  const fullResult = { ...result, canOptimizeFurther: false, attempts: [{
    originalPrompt: result.originalPrompt, optimizedPrompt: result.finalPrompt,
    passed: true, qualityScore: 8, reasoning: "Intent preserved", reactTrace: "Nothing lost.",
  }] };
  for (const stage of ["auditing", "optimizing", "validating"]) socket.message({ stage });
  socket.message({ stage: "done", result: fullResult });
  assert.deepEqual((await promise).attempts, fullResult.attempts);
  assert.deepEqual(stages, ["auditing", "optimizing", "validating"]);
});

function startWithEvents(events) {
  const controller = new AbortController();
  const stages = [];
  const promise = runOrchestration("https://example.test/api/", "session-token",
    { prompt: result.originalPrompt, target: "chatgpt", optimizeFurther: true },
    (stage) => stages.push(stage), controller.signal, events);
  return { promise, stages, socket: Socket.instances.at(-1) };
}

test("the free result arrives as a draft before the final result, and isn't a stage", async () => {
  const drafts = [];
  const { promise, socket, stages } = startWithEvents({ onDraft: (draft) => drafts.push(draft) });
  socket.open();
  socket.message({ stage: "auditing" });
  socket.message({ stage: "draft", result: { ...result, finalPrompt: "Write a story, free." } });
  socket.message({ stage: "draft", result: { finalPrompt: 7 } });
  socket.message({ stage: "optimizing" });
  socket.message({ stage: "done", result });
  assert.deepEqual(await promise, result);
  assert.deepEqual(drafts.map((draft) => draft.finalPrompt), ["Write a story, free."]);
  assert.deepEqual(stages, ["auditing", "optimizing"]);
});

test("with onSaved, the socket stays open after the result until the history is saved", async () => {
  let saved = 0;
  const { promise, socket } = startWithEvents({ onSaved: () => { saved += 1; } });
  socket.open();
  socket.message({ stage: "done", result });
  assert.deepEqual(await promise, result);
  assert.equal(socket.closed, undefined);
  assert.equal(saved, 0);
  socket.message({ stage: "saved" });
  assert.equal(saved, 1);
  assert.equal(socket.closed, true);
  assert.equal(socket.onmessage, null);
});

test("a socket that closes after the result without saving resolves anyway and cleans up", async () => {
  let saved = 0;
  const { promise, socket } = startWithEvents({ onSaved: () => { saved += 1; } });
  socket.open();
  socket.message({ stage: "done", result });
  socket.onclose({ code: 1006 });
  assert.deepEqual(await promise, result);
  assert.equal(saved, 0);
  assert.equal(socket.closed, true);
});

test("failed stage rejects without accepting a partial result", async () => {
  const { promise, socket } = start();
  socket.message({ stage: "failed" });
  await assert.rejects(promise, /Optimization failed/);
  assert.equal(socket.closed, true);
});

test("authentication rejection tells the user to sign in", async () => {
  const { promise, socket } = start();
  socket.onclose({ code: 1008 });
  await assert.rejects(promise, /Sign in again/);
});

test("connection errors and premature disconnects reject and clean up", async () => {
  for (const event of ["onerror", "onclose"]) {
    const { promise, socket } = start();
    socket[event]({ code: 1006 });
    await assert.rejects(promise, /backend/);
    assert.equal(socket.closed, true);
  }
});

test("malformed messages and incomplete results reject", async () => {
  for (const data of ["not json", "null", JSON.stringify({ stage: "done", result: {} })]) {
    const { promise, socket } = start();
    socket.onmessage({ data });
    await assert.rejects(promise, /Could not read/);
    assert.equal(socket.closed, true);
  }
});

test("leaving a screen cancels the socket", async () => {
  const { promise, socket, controller } = start();
  controller.abort();
  await assert.rejects(promise, /cancelled/);
  assert.equal(socket.closed, true);
});

test("cancellation while obtaining a token never opens a socket", async () => {
  const before = Socket.instances.length;
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(runOrchestration("http://localhost:8000", "token",
    { prompt: "Hello", target: "chatgpt" }, () => {}, controller.signal), /cancelled/);
  assert.equal(Socket.instances.length, before);
});

test("only an accepted optional rewrite can replace the previous result", () => {
  assert.equal(keepsPreviousResult({ ...result, wasOptimized: false }), true);
  assert.equal(keepsPreviousResult({ ...result, error: "Validator unavailable" }), true);
  assert.equal(keepsPreviousResult(result), false);
  // the backend's fallback to the free cleanup the person already has isn't a new rewrite
  assert.equal(keepsPreviousResult(result, result.finalPrompt), true);
  assert.equal(keepsPreviousResult(result, "an earlier cleanup"), false);
});

test("Claude targets are preserved for cleanup and optional rewrites", async () => {
  for (const optimizeFurther of [false, true]) {
    const { promise, socket } = start({ prompt: result.originalPrompt, target: "claude", optimizeFurther });
    socket.open();
    assert.equal(socket.request.target, "claude");
    assert.equal(socket.request.optimizeFurther, optimizeFurther);
    socket.message({ stage: "done", result });
    await promise;
  }
});

test("the chat travels separately from the original prompt", async () => {
  for (const target of ["chatgpt", "claude"]) {
    const original = "Summarize or translate the notes.";
    const first = start({ prompt: original, target, optimizeFurther: true });
    first.socket.open();
    first.socket.message({ stage: "done", result: { ...result, finalPrompt: original, wasOptimized: false,
      needsClarification: true, questions: ["Summarize, translate, or both?"], reply: "" } });
    const conversation = [agentMessage(await first.promise), userMessage("  Just summarize them. ")];
    const next = start({ prompt: original, target, optimizeFurther: true, conversation });
    next.socket.open();
    next.socket.message({ stage: "done", result: { ...result, finalPrompt: "Summarize the notes.", reply: "Done." } });
    const reply = await next.promise;
    assert.equal(next.socket.request.target, target);
    assert.equal(next.socket.request.token, "session-token");
    assert.equal(next.socket.request.prompt, original);
    assert.deepEqual(next.socket.request.conversation, [
      { role: "assistant", content: "", questions: ["Summarize, translate, or both?"], prompt: "" },
      { role: "user", content: "Just summarize them." },
    ]);
    assert.equal(reply.reply, "Done.");
  }
});

test("the agent's message carries its reply, its questions and the rewrite it showed", () => {
  assert.deepEqual(agentMessage({ ...result, reply: " Trimmed it. " }),
    { role: "assistant", content: "Trimmed it.", questions: [], prompt: "Write a story." });
  assert.deepEqual(agentMessage({ ...result, wasOptimized: false, needsClarification: true, questions: ["Who for?"] }),
    { role: "assistant", content: "", questions: ["Who for?"], prompt: "" });
  assert.equal(agentMessage({ ...result, error: "Optimizer call failed" }).prompt, "");
});

test("the reply box closes before a thread outgrows a request", () => {
  const thread = (length) => Array.from({ length }, () => userMessage("ok"));
  assert.equal(canReply(thread(MAX_CONVERSATION_MESSAGES - 2)), true);
  assert.equal(canReply(thread(MAX_CONVERSATION_MESSAGES - 1)), false);
});

const vague = { level: "vague", score: 4, questions: ["Which math topic is it?", "Who is it for?"] };

test("the free questions are asked only for a vague prompt", () => {
  assert.deepEqual(clarifyingQuestions({ ...result, vagueness: vague }), vague.questions);
  assert.deepEqual(clarifyingQuestions({ ...result, vagueness: { ...vague, level: "somewhat vague" } }), vague.questions);
  assert.deepEqual(clarifyingQuestions({ ...result, vagueness: { ...vague, level: "clear" } }), []);
  assert.deepEqual(clarifyingQuestions(result), []);
});

test("the AI rewrite's own questions win over the free ones", () => {
  const asked = { ...result, vagueness: vague, needsClarification: true, questions: ["What's the deadline?"] };
  assert.deepEqual(clarifyingQuestions(asked), ["What's the deadline?"]);
});

test("only the agent's own questions are asked in the chat", () => {
  assert.deepEqual(askedQuestions({ ...result, vagueness: vague }), []);
  assert.deepEqual(askedQuestions({ ...result, needsClarification: true, questions: ["Which tone?", " "] }), ["Which tone?"]);
});
