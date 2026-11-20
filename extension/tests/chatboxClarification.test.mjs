import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/pages/Chatbox.tsx", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false,
  external: ["react", "@clerk/chrome-extension", "../api", "../audit", "../auditHistory", "../autoApply", "../context", "../components/*"],
});
const require = createRequire(import.meta.url);
const { outputFiles: choiceFiles } = buildSync({
  entryPoints: [new URL("../src/clarificationChoices.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false,
});
const choiceModule = { exports: {} };
new Function("module", "exports", "require", choiceFiles[0].text)(choiceModule, choiceModule.exports, require);
const { clarificationAnswer } = choiceModule.exports;
const original = "Please, please help me plan my project. Could you please tell me the best way to do it? Please make the plan good and useful, please. I would really appreciate your help, so please do your best. Thank you so much, and please help me figure out what I should do.";
const removalQuestions = ["What can we remove?", "How much can we change the wording?"];
const backgroundQuestion = "Is this background information necessary?";
const firstResult = { finalPrompt: "Please help me plan my project and decide what I should do.", wasOptimized: true,
  promptTypes: ["prose"], needsClarification: false, questions: [],
  vagueness: { level: "vague", questions: ['What would "best" look like when it\'s done?', 'What would "good" look like when it\'s done?'] } };

// Exercise Chatbox's real handlers and async state changes without browser effects
// or authenticated requests. Child component props represent the mounted views.
function chatbox(responses, prompt = original, contextOutcome = { context: [] }) {
  const state = [];
  const requests = [];
  const applied = [];
  const uploads = [];
  let cursor = 0;
  let tree;
  const mockReact = { ...React, useEffect() {}, useRef: (current) => ({ current }),
    useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = initial;
      return [state[index], (value) => { state[index] = typeof value === "function" ? value(state[index]) : value; }];
    },
  };
  const imports = {
    react: mockReact,
    "@clerk/chrome-extension": { useAuth: () => ({ userId: "user-test" }) },
    "../api": { useApi: () => async () => ({}), useOrchestrator: () => async (request) => {
      requests.push(request);
      assert.ok(responses.length, "A prepared response is available");
      return responses.shift();
    } },
    "../context": {
      addAttachments: (current, picked) => ({ files: [...current, ...picked], notices: [] }),
      contextName: (item) => item.metadata?.name ?? item.file_link,
      uploadContextFiles: async (_api, files) => { uploads.push(files); return contextOutcome; },
    },
    "../audit": { runAudit: async () => { throw new Error("Unexpected audit request"); } },
    "../auditHistory": { saveAuditHistory: async () => {} },
    "../autoApply": { prepareAutoApply: async () => null, autoApplyResult: async (source, result) => {
      applied.push(result);
      return { source, message: null };
    } },
  };
  const children = new Map();
  const compiled = { exports: {} };
  new Function("module", "exports", "require", outputFiles[0].text)(compiled, compiled.exports, (name) => {
    if (imports[name]) return imports[name];
    if (name.startsWith("../components/")) {
      if (!children.has(name)) {
        const View = () => null;
        View.displayName = name.split("/").at(-1);
        if (name.endsWith("/AttachmentPicker")) {
          View.AttachButton = () => null;
          View.AttachButton.displayName = "AttachButton";
        }
        children.set(name, View);
      }
      return children.get(name);
    }
    return require(name);
  });
  const Component = compiled.exports.default;
  globalThis.window = { dispatchEvent() {} };
  function update() { cursor = 0; tree = Component(); }
  function nodes(node) {
    if (!node || typeof node !== "object") return [];
    if (Array.isArray(node)) return node.flatMap(nodes);
    return [node, ...nodes(node.props?.children)];
  }
  function text(node) {
    if (typeof node === "string" || typeof node === "number") return String(node);
    if (Array.isArray(node)) return node.map(text).join("");
    return node ? text(node.props?.children) : "";
  }
  async function settle() { await new Promise((resolve) => setImmediate(resolve)); update(); }
  update();
  return {
    requests, applied, uploads,
    attach(picked) {
      nodes(tree).find((node) => node.type?.displayName === "AttachButton").props.onPick(picked);
      update();
    },
    files: () => nodes(tree).find((node) => node.type?.displayName === "AttachmentPicker")?.props.files,
    nativeForm: () => nodes(tree).find((node) => node.type?.displayName === "ClarifyingQuestions"),
    async answerNative(answers) {
      nodes(tree).find((node) => node.type?.displayName === "ClarifyingQuestions").props.onSubmit(answers);
      await settle();
    },
    buttons: () => nodes(tree).filter((node) => node.type === "button").map(text),
    detailsText: () => text(tree),
    validationScore: () => nodes(tree).find((node) => node.type?.displayName === "ValidationScore")?.props.score,
    openDetails() {
      nodes(tree).find((node) => node.type === "button" && text(node) === "View details").props.onClick();
      update();
    },
    form: () => nodes(tree).find((node) => node.type?.displayName === "ClarificationForm"),
    visibleResult: () => nodes(tree).some((node) => node.type === "p" && node.props.children === firstResult.finalPrompt),
    async send() {
      nodes(tree).find((node) => node.type === "textarea" && node.props.className === "composer-textarea").props.onChange({ target: { value: prompt } });
      update();
      nodes(tree).find((node) => node.type === "button" && node.props["aria-label"] === "Optimize prompt").props.onClick();
      await settle();
    },
    async skipAll() {
      nodes(tree).find((node) => node.type === "button" && text(node) === "Skip all questions").props.onClick();
      await settle();
    },
    async answer(answers, skipped = []) {
      const form = nodes(tree).find((node) => node.type?.displayName === "ClarificationForm");
      form.props.onSubmit(answers, skipped);
      await settle();
    },
  };
}

test("a vague request asks which cuts are safe instead of asking the user to design the AI answer", async () => {
  const app = chatbox([{ ...firstResult }]);
  await app.send();
  assert.equal(app.requests.length, 1);
  assert.equal(app.requests[0].optimizeFurther, true, "Optimize requests the optimizer and validator pass directly");
  assert.deepEqual(app.form().props.questions, removalQuestions);
  assert.deepEqual(app.form().props.promptTypes, ["prose"]);
  assert.equal(app.visibleResult(), true);
  assert.equal(app.applied.length, 0, "Automatic paste waits until questions are finished or skipped");
  assert.ok(!app.buttons().includes("Make it clearer"), "Missing details are handled by questions, not a standalone rewrite button");
});

test("a complete dog-story request goes straight to shortening despite generic quality and length signals", async () => {
  const prompt = "Please write a short story about a friendly dog going on an adventure. Include a happy ending and use simple language. Please make it a good one and do your best.";
  const clear = { ...firstResult, finalPrompt: "Write a short adventure story about a friendly dog with a happy ending, using simple language.",
    canOptimizeFurther: true, vagueness: { level: "vague", questions: [
      'What would "good" look like when it\'s done?',
      'What would "best" look like when it\'s done?',
      "How long should it be? Give a number of words or sentences if it matters.",
      "Who is the story for?",
    ] } };
  const app = chatbox([clear], prompt);
  await app.send();
  assert.equal(app.form(), undefined);
  assert.ok(app.detailsText().includes(clear.finalPrompt));
  assert.deepEqual(app.applied, [clear]);
  assert.equal(app.requests.length, 1);
  assert.equal(app.requests[0].prompt, prompt, "A complete request reaches the pipeline without new requirements");
  assert.ok(!app.buttons().includes("Make it clearer"), "A backend rewrite suggestion does not add another rerun control");
});

test("skipping all questions reveals and applies the existing cleanup without another pipeline run", async () => {
  const app = chatbox([{ ...firstResult }]);
  await app.send();
  await app.skipAll();
  assert.equal(app.form(), undefined);
  assert.equal(app.visibleResult(), true);
  assert.equal(app.requests.length, 1);
  assert.deepEqual(app.applied, [firstResult]);
});

test("multiple removal choices travel separately and never become saved prompt content", async () => {
  const app = chatbox([{ ...firstResult }, { ...firstResult, finalPrompt: "Plan my project and identify next steps.", answersApplied: true }]);
  await app.send();
  const questions = app.form().props.questions;
  const answers = [
    { question: questions[0], answer: clarificationAnswer(questions[0], { choiceIds: ["repetition", "filler"], detail: "" }) },
    { question: questions[1], answer: clarificationAnswer(questions[1], { choiceId: "concise-rewrite", detail: "" }) },
  ];
  assert.ok(answers.every(({ answer }) => typeof answer === "string" && answer.length > 0));
  await app.answer(answers);
  assert.equal(app.requests.length, 2);
  assert.equal(app.requests[1].optimizeFurther, true);
  assert.equal(app.requests[1].prompt, original);
  assert.deepEqual(app.requests[1].answers, answers);
  assert.doesNotMatch(app.requests[1].prompt, /Cleanup preferences:|Remove repetition|Rewrite concisely/);
  assert.equal(app.form(), undefined);
  assert.equal(app.applied.length, 1);
  app.openDetails();
  assert.ok(app.detailsText().includes("Plan my project and identify next steps."));
});

test("the current backend's missing answer confirmation is never presented as applied preferences", async () => {
  const app = chatbox([{ ...firstResult }, { ...firstResult, finalPrompt: "Plan my project and identify next steps." }]);
  await app.send();
  const question = app.form().props.questions[0];
  const answer = clarificationAnswer(question, { choiceIds: ["filler", "repetition"], detail: "" });
  await app.answer([{ question, answer }]);
  assert.equal(app.requests[1].prompt, original);
  assert.deepEqual(app.requests[1].answers, [{ question, answer }]);
  assert.doesNotMatch(app.detailsText(), /Applying cleanup choices still needs backend support|Your choices were sent separately|server has not confirmed applying/);
  assert.doesNotMatch(app.detailsText(), /Optimized with your selected answers/);
});

test("an echoed cleanup footer is rejected without replacing or auto-pasting the prior result", async () => {
  const app = chatbox([{ ...firstResult }, { ...firstResult,
    finalPrompt: "Plan my project. Cleanup Preferences: remove polite filler.", answersApplied: true }]);
  await app.send();
  const question = app.form().props.questions[0];
  await app.answer([{ question, answer: clarificationAnswer(question, { choiceIds: ["filler"], detail: "" }) }]);
  assert.equal(app.requests[1].prompt, original);
  assert.equal(app.visibleResult(), true);
  assert.equal(app.applied.length, 0);
  assert.match(app.detailsText(), /No shorter rewrite was accepted/);
});

test("the background-removal question appears only when the request actually contains background", async () => {
  const prompt = `${original}\n\nBackground: I have been working on this project for months and tried several approaches.`;
  const app = chatbox([{ ...firstResult }], prompt);
  await app.send();
  assert.deepEqual(app.form().props.questions, [...removalQuestions, backgroundQuestion]);
  await app.skipAll();
  assert.equal(app.requests.length, 1, "Skipping three removal questions does not run the pipeline again");
  assert.equal(app.form(), undefined);
  assert.deepEqual(app.applied, [firstResult]);
});

test("a vague score alone does not open removal questions for a request with a concrete subject", async () => {
  const result = { ...firstResult, vagueness: { level: "vague", questions: [] } };
  const app = chatbox([result], "Please help me plan my project about building a solar-powered car.");
  await app.send();
  assert.equal(app.form(), undefined);
  assert.equal(app.requests.length, 1);
  assert.deepEqual(app.applied, [result]);
});

test("questions about a programming language already specified in the submitted prompt stay hidden", async () => {
  const question = "Which programming language should I use?";
  const result = { ...firstResult, originalPrompt: "Write a script.", promptTypes: ["code"],
    vagueness: { level: "somewhat vague", questions: [question] } };
  const app = chatbox([result], "Please write a Python script to count the lines in a file.");
  await app.send();
  assert.equal(app.form(), undefined, "The submitted prompt, rather than a stale response echo, supplies the language");
  assert.equal(app.requests.length, 1);
  assert.deepEqual(app.applied, [result]);
});

test("details show only metadata and the highest passed validation for the returned result", async () => {
  const finalPrompt = firstResult.finalPrompt;
  const otherPrompt = "A different rewrite that was not selected.";
  const result = { ...firstResult, vagueness: { level: "clear", questions: [] },
    optimizerAttempts: [
      { optimizedPrompt: otherPrompt, originalTokens: 80, optimizedTokens: 10, tokensSaved: 70, percentSaved: 87.5,
        changes: ["Unrelated candidate change"], preservedConstraints: ["Unrelated requirement"] },
      { optimizedPrompt: finalPrompt, originalTokens: 80, optimizedTokens: 40, tokensSaved: 40, percentSaved: 50,
        changes: ["Selected wording change"], preservedConstraints: ["Selected requirement"] },
    ],
    attempts: [
      { optimizedPrompt: otherPrompt, passed: true, qualityScore: 10, reasoning: "Unrelated score" },
      { optimizedPrompt: finalPrompt, passed: false, qualityScore: 10, reasoning: "Rejected score" },
      { optimizedPrompt: finalPrompt, passed: true, qualityScore: 7, reasoning: "Lower selected score" },
      { optimizedPrompt: finalPrompt, passed: true, qualityScore: 8, reasoning: "Selected validation", reactTrace: "Selected trace" },
      { optimizedPrompt: finalPrompt, passed: true, qualityScore: Number.NaN, reasoning: "Invalid score" },
    ],
  };
  const app = chatbox([result]);
  await app.send();
  app.openDetails();
  assert.equal(app.validationScore(), 8);
  assert.match(app.detailsText(), /Selected result/);
  assert.match(app.detailsText(), /Selected wording change/);
  assert.match(app.detailsText(), /Selected requirement/);
  assert.match(app.detailsText(), /Selected validation/);
  assert.match(app.detailsText(), /Selected trace/);
  assert.doesNotMatch(app.detailsText(), /Unrelated|Rejected score|Lower selected score|Invalid score|Candidate \d/);
  assert.ok(!app.detailsText().includes(otherPrompt));
  assert.equal(result.finalPrompt, finalPrompt);
  assert.equal(result.attempts.length, 5, "Display filtering does not mutate the pipeline response");
});

test("a validation for another prompt does not validate a kept result, and errors remain visible", async () => {
  const result = { ...firstResult, wasOptimized: false, error: "Validation unavailable.",
    vagueness: { level: "clear", questions: [] }, attempts: [
      { optimizedPrompt: "Another candidate.", passed: true, qualityScore: 10, reasoning: "Different text passed" },
    ],
  };
  const app = chatbox([result]);
  await app.send();
  app.openDetails();
  assert.equal(app.validationScore(), undefined);
  assert.doesNotMatch(app.detailsText(), /Different text passed/);
  assert.match(app.detailsText(), /Validation unavailable/);
  assert.match(app.detailsText(), /Original prompt kept/);
});


test("attachments are uploaded once and retained in cleanup follow-up requests", async () => {
  const context = [{ type: "file", file_link: "user-test/spec.pdf", metadata: { name: "spec.pdf" } }];
  const file = { name: "spec.pdf", size: 42, lastModified: 1 };
  const app = chatbox([firstResult, { ...firstResult, finalPrompt: "Plan my project." }], original, { context });
  app.attach([file]);
  await app.send();
  assert.deepEqual(app.requests[0].context, context);
  assert.deepEqual(app.files(), []);
  const question = app.form().props.questions[0];
  await app.answer([{ question, answer: "Remove filler; preserve requirements." }]);
  assert.deepEqual(app.requests[1].context, context);
  assert.equal(app.uploads.length, 1);
});

test("rejected attachments keep the draft and files without starting orchestration", async () => {
  const file = { name: "spec.pdf", size: 42, lastModified: 1 };
  const app = chatbox([], original, { rejected: [{ index: 0, error: "Upload refused" }] });
  app.attach([file]);
  await app.send();
  assert.equal(app.requests.length, 0);
  assert.deepEqual(app.files(), [file]);
  assert.match(app.detailsText(), /Some files couldn't be attached/);
});

test("explicit pipeline questions use native answers and may add the user's missing facts", async () => {
  const question = "Which project?";
  const result = { ...firstResult, finalPrompt: "Plan my project.", needsClarification: true, questions: [question] };
  const final = { ...firstResult, needsClarification: false, finalPrompt: "Plan the community garden project." };
  const context = [{ type: "file", file_link: "user-test/spec.pdf", metadata: { name: "spec.pdf" } }];
  const app = chatbox([result, final], original, { context });
  app.attach([{ name: "spec.pdf", size: 42, lastModified: 1 }]);
  await app.send();
  assert.equal(app.form(), undefined, "Task-fact questions aren't replaced with cleanup questions");
  assert.deepEqual(app.nativeForm().props.questions, [question]);
  const answers = [{ question, answer: "The community garden project." }];
  await app.answerNative(answers);
  assert.deepEqual(app.requests[1].answers, answers);
  assert.deepEqual(app.requests[1].context, context);
  assert.equal(app.requests[1].prompt, original);
  assert.ok(app.detailsText().includes(final.finalPrompt), "Native facts aren't discarded by the cleanup no-growth guard");
  assert.equal(app.nativeForm(), undefined);
  assert.deepEqual(app.applied, [final]);
});
