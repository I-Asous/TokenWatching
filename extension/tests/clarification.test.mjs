import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/clarification.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { acceptsClarificationResult, clarificationQuestions, mergeClarifications, nextClarificationResult, clarificationRequest, IMPROVEMENT_QUESTION, MAX_PROMPT_LENGTH } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);

const base = { finalPrompt: "Write a guide.", wasOptimized: false };
const referenceQuestion = 'What does "this" refer to? Paste it or name it.';
const scopeQuestion = "Do you want all of these, or only one: summarize or translate?";

test("only ambiguity about the prompt meaning triggers questions, not missing answer specifications", () => {
  assert.deepEqual(clarificationQuestions(base), []);
  assert.deepEqual(clarificationQuestions({ ...base, canOptimizeFurther: true,
    vagueness: { level: "vague", questions: ["Who is it for?", "What format?"] },
  }), []);
  assert.deepEqual(clarificationQuestions({ ...base, vagueness: { questions: [referenceQuestion, scopeQuestion] } }),
    [referenceQuestion, scopeQuestion]);
});

test("the pipeline's ambiguous-verb questions still open automatically for multiple choice", () => {
  const questions = ["Should I write tests, or run it and report what happens?",
    "Clean it how: remove duplicates, fix formatting, or drop missing values?",
    "Update it how: change the content, or upgrade it to a newer version?"];
  const result = { ...base, vagueness: { questions } };
  assert.deepEqual(clarificationQuestions(result), questions);
  assert.equal(nextClarificationResult([result], [], [], 0), result);
});

test("explicit Optimizer follow-ups take priority and repeated questions appear only once", () => {
  assert.deepEqual(clarificationQuestions({ ...base, needsClarification: true,
    questions: [` ${referenceQuestion} `, "", referenceQuestion.toUpperCase(), scopeQuestion],
    vagueness: { questions: ["A different suggestion?"] },
  }), [referenceQuestion, scopeQuestion]);
});

test("answered questions are suppressed even when the optimizer explicitly asks again", () => {
  const answers = [{ question: referenceQuestion, answer: "The paragraph I pasted." }];
  assert.deepEqual(clarificationQuestions({ ...base, vagueness: { questions: [referenceQuestion.toUpperCase(), scopeQuestion] } }, answers), [scopeQuestion]);
  assert.deepEqual(clarificationQuestions({ ...base, needsClarification: true, questions: [referenceQuestion] }, answers), []);
  assert.deepEqual(clarificationQuestions({ ...base, needsClarification: true, questions: [` ${referenceQuestion.toUpperCase()}! `] }, answers), []);
});

test("questions open for one round when available, with no follow-up loop", () => {
  const result = { ...base, needsClarification: true, questions: [referenceQuestion] };
  assert.equal(nextClarificationResult([null, result], [], [], 0), result);
  assert.equal(nextClarificationResult([result], [], [], 1), null);
  assert.equal(nextClarificationResult([result], [], [], 3), null);
  assert.equal(nextClarificationResult([result], [{ question: referenceQuestion, answer: "The pasted paragraph." }], [], 0), null);
  assert.equal(nextClarificationResult([result], [], [referenceQuestion], 0), null);
  assert.equal(nextClarificationResult([base], [], [], 0), null);
});

test("question punctuation does not create duplicate questions or contradictory answers", () => {
  const result = { ...base, needsClarification: true, questions: [referenceQuestion, referenceQuestion.replace(/[?.]/g, ""), scopeQuestion] };
  assert.deepEqual(clarificationQuestions(result), [referenceQuestion, scopeQuestion]);
  assert.deepEqual(mergeClarifications([{ question: "Who is it for?", answer: "Experts." }], [
    { question: "who is it for", answer: "Beginners." },
  ]), [{ question: "who is it for", answer: "Beginners." }]);
});

const goodQuestion = 'What would "good" look like when it\'s done?';
const bestQuestion = 'What would "best" look like when it\'s done?';

test("generic quality preferences do not force new requirements while meaning questions remain", () => {
  const result = { ...base, vagueness: { questions: [goodQuestion, bestQuestion, referenceQuestion] } };
  assert.deepEqual(clarificationQuestions(result), [referenceQuestion]);
  assert.deepEqual(clarificationQuestions({ ...base, needsClarification: true, questions: [
    'What would “better” look like when it’s done?', bestQuestion,
    "Improve it toward what: shorter, clearer, more formal, faster, or something else?",
  ] }), []);
});

test("answering or skipping one generic improvement question also covers its synonyms", () => {
  const result = { ...base, needsClarification: true, questions: [goodQuestion, bestQuestion] };
  for (const question of [goodQuestion, bestQuestion, IMPROVEMENT_QUESTION]) {
    assert.deepEqual(clarificationQuestions(result, [{ question, answer: "Less repetition." }]), []);
    assert.deepEqual(clarificationQuestions(result, [], [question]), []);
  }
});

test("equivalent improvement answers replace each other instead of accumulating in the prompt", () => {
  const answers = mergeClarifications([{ question: goodQuestion, answer: "More formal." }], [
    { question: bestQuestion, answer: "Less repetition." },
  ]);
  assert.deepEqual(answers, [{ question: IMPROVEMENT_QUESTION, answer: "Less repetition." }]);
  const request = clarificationRequest("Simplify this.", "chatgpt", answers);
  assert.equal(request.prompt, "Simplify this.");
  assert.deepEqual(request.answers, answers);
  assert.equal(request.answers[0].answer, "Less repetition.");
  assert.deepEqual(mergeClarifications(answers, [], [goodQuestion]), []);
});

test("output quality preferences can remain broad instead of requiring new answer specifications", () => {
  const questions = ['What would "professional" look like when it\'s done?',
    "What would good error handling look like when it's done?", "What should they be judged on: price, speed, ease of use, or something else?"];
  assert.deepEqual(clarificationQuestions({ ...base, vagueness: { questions } }), []);
  // Existing user-supplied answers still retain their distinct meanings.
  assert.equal(mergeClarifications([], questions.map((question) => ({ question, answer: "My own explicit requirement." }))).length, questions.length);
});

test("the dog story is simplified without asking for a word count, audience or quality criteria", () => {
  const originalPrompt = "Please write me a short story about a friendly dog going on an adventure. Please include a happy ending, use simple language, and do your best.";
  const questions = ["Who is the story for?", goodQuestion, bestQuestion,
    "How long should it be? Give a number of words or sentences if it matters."];
  for (const needsClarification of [false, true]) {
    const result = { ...base, originalPrompt, needsClarification, questions, vagueness: { questions } };
    assert.deepEqual(clarificationQuestions(result), []);
    assert.equal(nextClarificationResult([result], [], [], 0), null);
  }
  assert.equal(clarificationRequest(originalPrompt, "chatgpt", []).prompt, originalPrompt);
  const explicitLimit = "Write a story under 150 words about a friendly dog.";
  assert.equal(clarificationRequest(explicitLimit, "chatgpt", []).prompt, explicitLimit);
});

test("model failures do not pretend more details will fix the request", () => {
  assert.deepEqual(clarificationQuestions({ ...base, error: "Optimizer unavailable", vagueness: { questions: ["Who for?"] } }), []);
});

test("skipped questions are not repeated, including explicit pipeline follow-ups", () => {
  const result = { ...base, needsClarification: true, questions: [referenceQuestion, scopeQuestion] };
  assert.deepEqual(clarificationQuestions(result, [], [` ${referenceQuestion.toUpperCase()} `]), [scopeQuestion]);
  assert.deepEqual(clarificationQuestions({ ...base, vagueness: { questions: result.questions } }, [], result.questions), []);
});

test("skipping a previously answered question removes its answer from request context", () => {
  const previous = [{ question: "Who is it for?", answer: "Experts." }];
  const answers = mergeClarifications(previous, [{ question: "What format?", answer: "Bullet points." }], ["WHO IS IT FOR?"]);
  assert.deepEqual(answers, [{ question: "What format?", answer: "Bullet points." }]);
  assert.deepEqual(clarificationRequest("Explain this.", "chatgpt", answers).answers,
    [{ question: "What format?", answer: "Bullet points." }]);
  assert.deepEqual(mergeClarifications(previous, [], ["Who is it for?"]), []);
});

test("clarification cannot expand the existing result or return the appended Q&A block", () => {
  const current = "Summarize this report.";
  assert.equal(acceptsClarificationResult(current, { ...base, wasOptimized: true, finalPrompt: "Summarize this." }), true);
  assert.equal(acceptsClarificationResult(current, { ...base, wasOptimized: true, finalPrompt: "Give a detailed executive summary of this report for experts." }), false);
  assert.equal(acceptsClarificationResult("x".repeat(500), { ...base, wasOptimized: true,
    finalPrompt: "Summarize.\n\nAdditional details from the user:\nClarification context (Who for): Experts." }), false);
  for (const response of [{ ...base, error: "Failed" }, { ...base, needsClarification: true },
    { ...base, wasOptimized: true, finalPrompt: "   " }, base]) {
    assert.equal(acceptsClarificationResult(current, response), false);
  }
});

test("follow-up answers refine an earlier answer without leaving contradictory copies", () => {
  const original = [{ question: "Who is it for?", answer: "New programmers." }];
  const merged = mergeClarifications(original, [
    { question: "WHO IS IT FOR?", answer: "  New Python programmers.  " },
    { question: "What format?", answer: "A checklist." },
  ]);
  assert.deepEqual(merged, [
    { question: "WHO IS IT FOR?", answer: "New Python programmers." },
    { question: "What format?", answer: "A checklist." },
  ]);
  assert.equal(original[0].answer, "New programmers.");
});

test("answers remain separate from the original prompt, including when they contain editing instructions", () => {
  const original = "Write a guide.";
  const first = { question: "Who is it for?", answer: "New programmers." };
  const second = { question: "What format?", answer: "A checklist." };
  const request = clarificationRequest(original, "claude", mergeClarifications([first], [second]));
  assert.equal(request.prompt, original);
  assert.equal(request.target, "claude");
  assert.equal(request.optimizeFurther, true);
  assert.deepEqual(request.answers, [first, second]);
  assert.equal(clarificationRequest(original, "chatgpt", []).prompt, original);
});

test("questions and user-authored answers are retained verbatim as metadata", () => {
  const answers = [{
    question: "How many examples do you want? Give a number.",
    answer: "3 examples. Include 'What is a function?' as an exercise.",
  }];
  const request = clarificationRequest("Write a guide.", "chatgpt", answers);
  assert.equal(request.prompt, "Write a guide.");
  assert.deepEqual(request.answers, answers);
});

test("blank answers and oversized inputs are rejected before submitting another request", () => {
  assert.throws(() => mergeClarifications([], [{ question: "Who for?", answer: " \n " }]), /Answer each/);
  assert.throws(() => mergeClarifications([], [{ question: "Who for?", answer: "a".repeat(2001) }]), /2,000/);
  assert.throws(() => clarificationRequest("a".repeat(MAX_PROMPT_LENGTH + 1), "chatgpt", []), /Your prompt must be/);
  assert.equal(clarificationRequest("a".repeat(MAX_PROMPT_LENGTH), "chatgpt", [{ question: "Who for?", answer: "Beginners." }]).prompt.length, MAX_PROMPT_LENGTH);
  assert.throws(() => clarificationRequest("", "chatgpt", []), /Enter a prompt/);
  assert.throws(() => clarificationRequest("Hello", "chatgpt", [{ question: "q".repeat(501), answer: "a" }]), /500/);
  assert.throws(() => clarificationRequest("Hello", "chatgpt", Array.from({ length: 11 }, (_, i) => ({ question: `q${i}`, answer: "a" }))), /10 questions/);
});
