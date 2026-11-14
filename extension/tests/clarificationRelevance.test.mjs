import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/clarificationRelevance.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { questionNeedsAnswer } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("missing and unknown details still need a question", () => {
  assert.equal(questionNeedsAnswer("Which programming language should it be in?", "Write a function to validate emails."), true);
  assert.equal(questionNeedsAnswer("What kind of project are you planning?", "Please help me plan my project."), true);
  assert.equal(questionNeedsAnswer("Which project? Paste it or name it.", "Help with my school project."), true);
  assert.equal(questionNeedsAnswer("Which categories should I use?", "Sort my files."), true);
});

test("explicit project kinds answer kind questions without pretending to identify the entire project", () => {
  const question = "What kind of project are you planning?";
  assert.equal(questionNeedsAnswer(question, "Help me plan a school project."), false);
  assert.equal(questionNeedsAnswer(question, "Help me with my personal project."), false);
  assert.equal(questionNeedsAnswer(question, "Should this be a personal or work project?"), true);
});

test("explicit target languages suppress only language questions they actually answer", () => {
  const programming = "Which programming language should it be in?";
  assert.equal(questionNeedsAnswer(programming, "Write a Python function to validate emails."), false);
  assert.equal(questionNeedsAnswer(programming, "Write a function using TypeScript."), false);
  assert.equal(questionNeedsAnswer(programming, "Do not use Python."), true);
  assert.equal(questionNeedsAnswer(programming, "Use Python or JavaScript."), true);
  assert.equal(questionNeedsAnswer(programming, "Explain the history of Python."), true);
  const translation = "Translate into which language?";
  assert.equal(questionNeedsAnswer(translation, "Translate this text from English into French."), false);
  assert.equal(questionNeedsAnswer(translation, "Translate into French or Spanish."), true);
  assert.equal(questionNeedsAnswer(translation, "Translate the French text."), true);
});

test("quoted material, code fences and source passages are not treated as the user's instructions", () => {
  const question = "Which programming language should it be in?";
  for (const prompt of [
    'Review the request "Use Python to write code".',
    "Explain this:\n```\nUse Python to write code\n```",
    "Review this passage.\nSource: Use Python to write code.",
    "Summarize this report:\nUse Python to write code.",
    "Review this:\n> Use Python to write code.",
  ]) assert.equal(questionNeedsAnswer(question, prompt), true, prompt);
  assert.equal(questionNeedsAnswer("Translate into which language?", 'Translate "Use Python" into French.'), false);
});

test("a matching provided reference resolves a reference question, while a placeholder or another reference does not", () => {
  const question = "Which report? Paste it or name it.";
  assert.equal(questionNeedsAnswer(question, "Summarize this report:\nRevenue rose from $1m to $2m."), false);
  assert.equal(questionNeedsAnswer(question, "Summarize this report:\n[Paste report here]"), true);
  assert.equal(questionNeedsAnswer(question, "Summarize this report."), true);
  assert.equal(questionNeedsAnswer(question, "Summarize this paragraph:\nRevenue rose from $1m to $2m."), true);
  assert.equal(questionNeedsAnswer(question, 'Explain the instruction "Summarize this report: Revenue increased."'), true);
});

test("action-interpretation questions disappear only when one interpretation is explicitly supplied", () => {
  assert.equal(questionNeedsAnswer("Should I write tests, or run it and report what happens?", "Write unit tests for this function."), false);
  assert.equal(questionNeedsAnswer("Should I write tests, or run it and report what happens?", "Test this function."), true);
  assert.equal(questionNeedsAnswer("Clean it how: remove duplicates, fix formatting, or drop missing values?", "Clean the data by removing duplicates."), false);
  assert.equal(questionNeedsAnswer("Clean it how: remove duplicates, fix formatting, or drop missing values?", "Remove duplicate entries from this data."), false);
  assert.equal(questionNeedsAnswer("Should I review it, explain it, or fix it?", "Review this function."), false);
  assert.equal(questionNeedsAnswer("Should I review it, explain it, or fix it?", "Review or fix this function."), true);
});

test("one known field does not resolve a compound question", () => {
  assert.equal(questionNeedsAnswer("Which programming language and framework should I use?", "Write a Python script."), true);
  assert.equal(questionNeedsAnswer("What kind of project, and what should it achieve?", "Plan my school project."), true);
  assert.equal(questionNeedsAnswer("What type of project and deadline do you have?", "Plan a personal project."), true);
});

test("actions for another target do not resolve a question about an uncertain item", () => {
  const question = "Should I review it, explain it, or fix it?";
  assert.equal(questionNeedsAnswer(question, "Review the report. Look at this function."), true);
  assert.equal(questionNeedsAnswer(question, "Review the report and look at this function."), true);
  assert.equal(questionNeedsAnswer("Check it for what: errors, style, or whether it works?", "Check this function. Check the report for errors."), true);
  assert.equal(questionNeedsAnswer("Should I write tests, or run it and report what happens?", "Our team usually writes tests. Test this function."), true);
});
