import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/orchestrator.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { runOrchestration, keepsPreviousResult, clarifyingQuestions, mergeAnswers, MAX_ANSWERS } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);
const { outputFiles: clarificationFiles } = buildSync({
  entryPoints: [new URL("../src/clarification.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { clarificationQuestions, mergeClarifications, clarificationRequest } = await import(
  `data:text/javascript;base64,${Buffer.from(clarificationFiles[0].text).toString("base64")}`
);
const { outputFiles: choiceFiles } = buildSync({
  entryPoints: [new URL("../src/clarificationChoices.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { clarificationAnswer } = await import(
  `data:text/javascript;base64,${Buffer.from(choiceFiles[0].text).toString("base64")}`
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

test("multiple-choice answers travel as separate fields and never change the saved prompt payload", async () => {
  for (const target of ["chatgpt", "claude"]) {
    const original = "Summarize or translate the notes.";
    const taskQuestion = "Do you want all of these, or only one: summarize or translate?";
    const first = start({ prompt: original, target });
    first.socket.open();
    first.socket.message({ stage: "done", result: { ...result, finalPrompt: original, wasOptimized: false,
      vagueness: { level: "vague", questions: [taskQuestion] },
    } });
    const questions = clarificationQuestions(await first.promise);
    const answers = mergeClarifications([], questions.map((question) => ({ question,
      answer: clarificationAnswer(question, { choiceId: "task-0", detail: "" }),
    })));
    const next = start(clarificationRequest(original, target, answers));
    next.socket.open();
    next.socket.message({ stage: "done", result: { ...result, finalPrompt: "Summarize the notes." } });
    await next.promise;
    assert.equal(next.socket.request.target, target);
    assert.equal(next.socket.request.optimizeFurther, true);
    assert.equal(next.socket.request.token, "session-token");
    assert.equal(next.socket.request.prompt, original);
    assert.deepEqual(next.socket.request.answers, answers);
    assert.equal(next.socket.request.prompt.includes("choiceId"), false);
  }
});

test("a selected interpretation reaches the pipeline without unselected alternatives or new word limits", async () => {
  const original = "Please test this code.";
  const question = "Should I write tests, or run it and report what happens?";
  const answer = clarificationAnswer(question, { choiceId: "write-tests", detail: "" });
  const answers = [{ question, answer }];
  const next = start(clarificationRequest(original, "chatgpt", answers));
  next.socket.open();
  next.socket.message({ stage: "done", result: { ...result, finalPrompt: "Write tests for this code." } });
  await next.promise;
  assert.equal(next.socket.request.prompt, original);
  assert.deepEqual(next.socket.request.answers, answers);
  // Only the chosen interpretation enters the context, not all the menu options.
  assert.doesNotMatch(next.socket.request.prompt, /run it and report|under 150|word count|word limit|choiceId/);
});

test("answers to clarifying questions are sent with the original prompt", async () => {
  const answers = [{ question: "Which math topic is it?", answer: "Algebra" }];
  const { promise, socket } = start({ prompt: "Help me with my math homework.", target: "chatgpt", answers });
  socket.open();
  assert.deepEqual(socket.request.answers, answers);
  assert.equal(socket.request.prompt, "Help me with my math homework.");
  socket.message({ stage: "done", result });
  await promise;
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

test("answered questions aren't asked again, and nothing is asked past the limit", () => {
  const withVagueness = { ...result, vagueness: vague };
  assert.deepEqual(clarifyingQuestions(withVagueness, [{ question: " which MATH topic is it? ", answer: "Algebra" }]),
    ["Who is it for?"]);
  const many = Array.from({ length: MAX_ANSWERS }, (_, index) => ({ question: `Q${index}?`, answer: "yes" }));
  assert.deepEqual(clarifyingQuestions(withVagueness, many), []);
});

test("answers are merged: blanks dropped, a newer answer replaces the older one, at most 10 sent", () => {
  const merged = mergeAnswers(
    [{ question: "Who is it for?", answer: "Kids" }, { question: "How long?", answer: "Short" }],
    [{ question: " who is it for? ", answer: " Adults " }, { question: "Which tone?", answer: "   " }]);
  assert.deepEqual(merged, [{ question: "How long?", answer: "Short" }, { question: "who is it for?", answer: "Adults" }]);
  const many = Array.from({ length: 12 }, (_, index) => ({ question: `Q${index}?`, answer: "yes" }));
  const capped = mergeAnswers([], many);
  assert.equal(capped.length, 10);
  assert.equal(capped[0].question, "Q2?");
});
