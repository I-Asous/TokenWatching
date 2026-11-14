import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

async function module(path) {
  const { outputFiles } = buildSync({ entryPoints: [new URL(path, import.meta.url).pathname],
    bundle: true, platform: "node", format: "esm", write: false });
  return import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);
}
const { SIMPLIFICATION_QUESTIONS, simplificationQuestions } = await module("../src/simplificationQuestions.ts");
const { clarificationChoices, clarificationAnswer } = await module("../src/clarificationChoices.ts");
const { clarificationRequest, acceptsClarificationResult } = await module("../src/clarification.ts");
const base = { finalPrompt: "Write a short dog story.", wasOptimized: true, promptTypes: ["creative"] };

test("meaningful pipeline ambiguity opens safe-removal choices instead of task-completion questions", () => {
  const question = "Check it for what: errors, style, or whether it works?";
  const removalQuestions = SIMPLIFICATION_QUESTIONS.slice(0, 2);
  for (const level of ["vague", "somewhat vague"]) {
    assert.deepEqual(simplificationQuestions({ ...base, vagueness: { level, questions: [question] } }), removalQuestions);
    assert.deepEqual(simplificationQuestions({ ...base, vagueness: { level, questions: [] } }), []);
  }
  assert.deepEqual(simplificationQuestions({ ...base, needsClarification: true, questions: [question] }), removalQuestions);
  assert.deepEqual(simplificationQuestions({ ...base, needsClarification: true }), []);
  assert.deepEqual(simplificationQuestions({ ...base, vagueness: { level: "clear" } }), []);
  assert.deepEqual(simplificationQuestions(base), []);
  assert.deepEqual(simplificationQuestions({ ...base, error: "Failed", needsClarification: true }), []);
  assert.deepEqual(simplificationQuestions({ ...base, promptTypes: ["injection"], needsClarification: true }), []);
});

test("answered and skipped removal questions do not return, and no answer specifications are invented", () => {
  const question = "Which report? Paste it or name it.";
  const result = { ...base, needsClarification: true, questions: [question, question.toUpperCase(),
    'What would "good" look like when it\'s done?', 'What would "best" look like when it\'s done?',
    "How many words should the answer contain?", "Who is this for?"] };
  const prompt = "Please check the report.";
  const [removal, wording] = SIMPLIFICATION_QUESTIONS;
  assert.deepEqual(simplificationQuestions(result, prompt), [removal, wording]);
  assert.deepEqual(simplificationQuestions(result, prompt, [{ question: removal, answer: "Remove filler." }]), [wording]);
  assert.deepEqual(simplificationQuestions(result, prompt, [], [wording]), [removal]);
  assert.deepEqual(simplificationQuestions(result, prompt, [{ question: removal, answer: "Remove filler." }], [wording]), []);
  assert.deepEqual(simplificationQuestions(result, "Please check the report.", [{ question, answer: "The release-notes draft." }]), []);
  assert.deepEqual(simplificationQuestions(result, "Please check the report.", [], [question]), []);
});

test("an already-resolved ambiguity does not open removal questions", () => {
  const question = "Which programming language should I use?";
  const result = { ...base, promptTypes: ["code"], vagueness: { level: "somewhat vague", questions: [question] } };
  assert.deepEqual(simplificationQuestions(result, "Write a Python script to count lines."), []);
  assert.deepEqual(simplificationQuestions(result, "Write a script to count lines."), SIMPLIFICATION_QUESTIONS.slice(0, 2));
  assert.deepEqual(simplificationQuestions({ ...result, auditResult: { issues: [] } }, "Write a function."), [],
    "Missing task details alone do not create removal questions when the auditor found nothing to cut");
});

test("a clear dog-story request goes straight to shortening even with broad quality and brevity wording", () => {
  const prompt = "Please, please write a short story about a friendly dog going on an adventure. Please include a happy ending because I like happy endings. Use simple language. Make it a good one and do your best.";
  const questions = ["Who is the story for?", 'What would "good" look like when it\'s done?',
    'What would "best" look like when it\'s done?', "How long should it be? Give a number of words or sentences if it matters."];
  const result = { ...base, vagueness: { level: "vague", questions } };
  assert.deepEqual(simplificationQuestions(result, prompt), []);
  // The real local detector only reports this generic quality question.
  assert.deepEqual(simplificationQuestions({ ...base, vagueness: { level: "clear", questions: [
    'What would "good" look like when it\'s done?',
  ] } }, prompt), []);
});

test("a vague overpolite project request asks what can be cut without inventing project details", () => {
  const prompt = "Please, please help me plan my project. Please tell me the best way to do it, please. I would really appreciate your help, so please do your best.";
  const result = { ...base, vagueness: { level: "vague", questions: [
    'What would "good" look like when it\'s done?', 'What would "best" look like when it\'s done?',
  ] } };
  assert.deepEqual(simplificationQuestions(result, prompt), SIMPLIFICATION_QUESTIONS.slice(0, 2));
  assert.doesNotMatch(simplificationQuestions(result, prompt).join(" "), /language|school|work project|translate|words|audience/);
});

test("background is considered only when context or history is actually present", () => {
  // The local detector can return no questions for a bare project request.
  const result = { ...base, vagueness: { level: "clear", questions: [] } };
  for (const prompt of [
    "Please help me plan my project. For context: I have been working on it with a small team for months.",
    "Background information: Our team is replacing an old process. Please help me plan my project.",
    "I have been working on this project for months. Please help me plan my project.",
  ]) assert.deepEqual(simplificationQuestions(result, prompt), SIMPLIFICATION_QUESTIONS, prompt);
  assert.deepEqual(simplificationQuestions(result,
    'Please help me plan my project. The example says "For context: a team did this before."'), SIMPLIFICATION_QUESTIONS.slice(0, 2));
  assert.deepEqual(simplificationQuestions(result, "Please help me plan my project.", [], [SIMPLIFICATION_QUESTIONS[2]]),
    SIMPLIFICATION_QUESTIONS.slice(0, 2));
});

test("the local bare-target fallback excludes supplied subjects, source text, errors and clean audits", () => {
  const result = { ...base, vagueness: { level: "clear", questions: [] } };
  assert.deepEqual(simplificationQuestions(result, "Please help me plan my project."), SIMPLIFICATION_QUESTIONS.slice(0, 2));
  for (const prompt of [
    "Plan my project about a solar-powered car.",
    "Plan my project. The project is about a solar-powered car.",
    'Explain the request "Help me plan my project."',
    "Summarize this report: Help me plan my project.",
    "Review this example.\nSource: Help me plan my project.",
  ]) assert.deepEqual(simplificationQuestions(result, prompt), [], prompt);
  for (const invalid of [
    { ...result, error: "Optimizer unavailable" },
    { ...result, promptTypes: ["injection"] },
    { ...result, auditResult: { issues: [] } },
  ]) assert.deepEqual(simplificationQuestions(invalid, "Please help me plan my project."), []);
});

test("cleanup choices have no defaults and never invent output details or word budgets", () => {
  const first = clarificationChoices(SIMPLIFICATION_QUESTIONS[0]);
  const second = clarificationChoices(SIMPLIFICATION_QUESTIONS[1]);
  const third = clarificationChoices(SIMPLIFICATION_QUESTIONS[2]);
  assert.deepEqual(first.map(({ id }) => id), ["repetition", "filler", "custom"]);
  assert.deepEqual(second.map(({ id }) => id), ["small-cuts", "concise-rewrite", "custom"]);
  assert.equal(SIMPLIFICATION_QUESTIONS[2], "Is this background information necessary?");
  assert.deepEqual(third.map(({ label }) => label), ["Keep essential context", "Shorten optional examples", "Remove unnecessary detail", "Other — write my answer"]);
  for (const question of SIMPLIFICATION_QUESTIONS) {
    assert.equal(clarificationAnswer(question, undefined), null);
    for (const choice of clarificationChoices(question).filter((choice) => choice.id !== "custom")) {
      const answer = clarificationAnswer(question, { choiceId: choice.id, detail: "" });
      assert.ok(answer);
      assert.doesNotMatch(answer, /\d|word count|word limit|school|assignment|audience/);
      assert.match(answer, /meaning|requirements?/);
    }
  }
});

test("preferences are separate metadata and cannot be copied into the accepted result", () => {
  const question = SIMPLIFICATION_QUESTIONS[1];
  const answer = clarificationAnswer(question, { choiceId: "concise-rewrite", detail: "" });
  const answers = [{ question, answer }];
  const request = clarificationRequest("Write a short dog story.", "chatgpt", answers);
  assert.equal(request.prompt, "Write a short dog story.");
  assert.deepEqual(request.answers, answers);
  const current = "x".repeat(400);
  assert.equal(acceptsClarificationResult(current, { ...base, finalPrompt: answer }, answers), false);
  assert.equal(acceptsClarificationResult(current, { ...base, finalPrompt: "Story. Cleanup preferences: remove filler." }, answers), false);
  assert.equal(acceptsClarificationResult(current, base, answers), true);
  assert.equal(acceptsClarificationResult("Short story.", { ...base, finalPrompt: request.prompt }, answers), false);
  assert.equal(clarificationRequest(current, "chatgpt", []).prompt, current);
});
