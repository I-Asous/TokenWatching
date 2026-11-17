import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/orchestrator.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { runOrchestration, keepsPreviousResult } = await import(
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
