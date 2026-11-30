import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/pages/Chatbox.tsx", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false,
  external: ["react", "react-dom", "@clerk/chrome-extension", "../api", "../audit", "../auditHistory", "../autoApply", "../context", "../settings",
    "../components/AttachmentPicker", "../components/ChatReply", "../components/QuestionBlanks", "../components/PipelineTrace",
    "../components/DiffText", "../components/AuditFindings", "../components/RemovedPromptText", "./ValidationScore"],
});
const require = createRequire(import.meta.url);
const original = "Please, please help me plan my project. Could you please tell me the best way to do it? Please make the plan good and useful, please. I would really appreciate your help, so please do your best. Thank you so much, and please help me figure out what I should do.";
const firstResult = { finalPrompt: "Please help me plan my project and decide what I should do.", wasOptimized: true,
  promptTypes: ["prose"], needsClarification: false, questions: [],
  vagueness: { level: "vague", questions: ["What is your project about?", "What outcome do you need?"] } };
// The agent chose to ask instead of rewriting
const askedResult = { ...firstResult, finalPrompt: original, wasOptimized: false, needsClarification: true,
  questions: ["What is your project about?"], reply: "" };

// Exercise Chatbox's real handlers and async state changes without browser effects
// or authenticated requests. Child component props represent the mounted views.
function chatbox(responses, prompt = original, contextOutcome = { context: [] }, auditResult) {
  const state = [];
  const requests = [];
  const applied = [];
  const uploads = [];
  const stageCallbacks = [];
  const draftCallbacks = [];
  const audited = [];
  let cleanIntroSaves = 0;
  let cursor = 0;
  let tree;
  let historyPrompt;
  let historyEffect;
  let keyboardEffect;
  let scrollEffect;
  let scrolledTo;
  const mockReact = { ...React,
    useEffect(callback, deps) {
      if (historyPrompt && deps?.includes(historyPrompt)) historyEffect = callback;
      if (!deps) keyboardEffect = callback;
      if (typeof deps?.[0] === "boolean" && typeof deps[1] === "number") scrollEffect = callback;
    },
    useEffectEvent: (callback) => callback,
    useId: () => "clean-popup",
    useRef: (current) => ({ current }),
    useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = initial;
      return [state[index], (value) => { state[index] = typeof value === "function" ? value(state[index]) : value; }];
    },
  };
  const imports = {
    react: mockReact,
    "react-dom": { createPortal: (content) => content },
    "@clerk/chrome-extension": { useAuth: () => ({ userId: "user-test" }) },
    "../settings": { loadApiKey: async () => "example-key", loadSkipCleanIntro: async () => false,
      saveSkipCleanIntro: async () => { cleanIntroSaves += 1; } },
    "../api": { useApi: () => async () => ({}), useOrchestrator: () => async (request, onStage, onDraft) => {
      requests.push(request);
      stageCallbacks.push(onStage);
      draftCallbacks.push(onDraft);
      assert.ok(responses.length, "A prepared response is available");
      const response = responses.shift();
      if (response instanceof Error) throw response;
      return response;
    } },
    "../context": {
      addAttachments: (current, picked) => ({ files: [...current, ...picked], notices: [] }),
      contextName: (item) => item.metadata?.name ?? item.file_link,
      uploadContextFiles: async (_api, files) => { uploads.push(files); return contextOutcome; },
    },
    "../audit": { runAudit: async (_api, request) => {
      assert.ok(auditResult, "An audit response was prepared");
      audited.push(request);
      return auditResult;
    } },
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
    if (name.startsWith("../components/") || name === "./ValidationScore") {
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
  globalThis.window = new EventTarget();
  globalThis.document = {
    querySelector: () => null,
    getElementById(id) {
      const node = nodes(tree).find((element) => element.props?.id === id);
      return node ? { scrollIntoView: () => { scrolledTo = node.props.className; } } : null;
    },
  };
  function update() {
    cursor = 0;
    tree = Component({ active: true, historyPrompt, resultsActionTarget: {}, onHistoryPromptStarted: () => { historyPrompt = undefined; },
      children: React.createElement("div", { "data-today-stats": true }) });
  }
  function expandAnalysis(node) {
    if (Array.isArray(node)) return node.map(expandAnalysis);
    if (!React.isValidElement(node)) return node;
    if (["OptimizerDetails", "ValidatorDetails"].includes(node.type?.name)) return node.type(node.props);
    return React.cloneElement(node, {}, expandAnalysis(node.props.children));
  }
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
    requests, applied, uploads, audited,
    audit: () => nodes(tree).find((node) => node.type?.displayName === "AuditFindings")?.props.result,
    auditorComparison: () => nodes(tree).find((node) => node.type?.displayName === "RemovedPromptText")?.props,
    traces: () => nodes(tree).filter((node) => node.type?.displayName === "PipelineTrace").map((node) => node.props.runs),
    stage(value) { stageCallbacks.at(-1)(value); update(); },
    preview(value) { draftCallbacks.at(-1)(value); update(); },
    flush: settle,
    attach(picked) {
      nodes(tree).find((node) => node.type?.displayName === "AttachButton").props.onPick(picked);
      update();
    },
    files: () => nodes(tree).find((node) => node.type?.displayName === "AttachmentPicker")?.props.files,
    replyBox: () => nodes(tree).find((node) => node.type?.displayName === "ChatReply"),
    blanks: () => nodes(tree).find((node) => node.type?.displayName === "QuestionBlanks"),
    // what the person answers with while the agent asks: the blanks, or the free-text box
    answerBox: () => nodes(tree).find((node) => ["QuestionBlanks", "ChatReply"].includes(node.type?.displayName)),
    typeInstead() {
      nodes(tree).find((node) => node.type?.displayName === "QuestionBlanks").props.onTypeInstead();
      update();
    },
    setBlankAnswers(answers) {
      nodes(tree).find((node) => node.type?.displayName === "QuestionBlanks").props.onAnswers(answers);
      update();
    },
    replyBoxes: () => nodes(tree).filter((node) => node.type?.displayName === "ChatReply").length,
    thread: () => nodes(tree).find((node) => node.type?.name === "ChatThread")?.props.thread,
    // what the chat under the newest result shows, rendered from its real ChatThread
    threadText: () => {
      const node = nodes(tree).filter((item) => item.type?.name === "ChatThread").at(-1);
      return node ? text(node.type(node.props)) : "";
    },
    // sends a reply without waiting for the agent, so a test can hold the response back
    async reply(text) {
      const sent = nodes(tree).find((node) => ["QuestionBlanks", "ChatReply"].includes(node.type?.displayName)).props.onSend(text);
      await settle();
      return { sent };
    },
    buttons: () => nodes(tree).filter((node) => node.type === "button").map(text),
    keyDown(keys) {
      const cleanup = keyboardEffect();
      const event = Object.assign(new Event("keydown", { cancelable: true }), keys);
      window.dispatchEvent(event);
      cleanup();
      update();
      return event.defaultPrevented;
    },
    cleanControls() {
      const buttons = nodes(tree).find((node) => node.props?.className?.includes("composer-secondary")).props.children;
      const trigger = buttons[1];
      const popup = nodes(tree).find((node) => node.props?.id === trigger.props.popoverTarget);
      return { audit: buttons[0].props["aria-label"], trigger: trigger.props, popup: text(popup),
        hasRun: nodes(popup).some((node) => node.type === "button" && node.props.children === "Run Clean") };
    },
    async dismissCleanIntro() {
      nodes(tree).find((node) => node.type === "input" && node.props.type === "checkbox").props.onChange({ target: { checked: true } });
      update();
      nodes(tree).find((node) => node.type === "button" && node.props.children === "Done").props.onClick();
      await settle();
      return cleanIntroSaves;
    },
    setDraft(value) {
      nodes(tree).find((node) => node.type === "textarea").props.onChange({ target: { value } });
      update();
    },
    async reoptimize() {
      nodes(tree).find((node) => node.type === "button" && node.props.children === "Reoptimize").props.onClick();
      await settle();
    },
    async reoptimizeFromHistory(item) {
      historyPrompt = item;
      update();
      historyEffect();
      await settle();
    },
    // displayed results carry their text on data-result in either clean or diff view
    results: () => nodes(tree).filter((node) => typeof node.props?.["data-result"] === "string").map((node) => node.props["data-result"]),
    detailsText: () => text(expandAnalysis(tree)),
    followUps: () => nodes(tree).filter((node) => node.props?.className === "follow-up-prompt").map(text),
    resultOrder: () => nodes(tree).filter((node) => ["row home-audit", "row home-result"].includes(node.props?.className))
      .map((node) => node.props.className),
    resultHeaderActions: () => nodes(nodes(tree).find((node) => node.props?.className === "row home-result")?.props.children[0])
      .filter((node) => node.type === "button").map((node) => node.props["aria-label"] ?? node.props.children),
    scrollToNewestResult() {
      scrollEffect();
      update();
      return scrolledTo;
    },
    showsTodayStats: () => nodes(tree).some((node) => node.props?.["data-today-stats"]),
    homeSectionOrder: () => React.Children.toArray(tree.props.children)
      .filter((node) => node.props?.className === "prompt-editor-section" || node.props?.["data-today-stats"])
      .map((node) => node.props.className ?? "today-stats"),
    conversationLayout: () => ({
      panels: nodes(tree).filter((node) => node.type === "section"
        && ["prompt-results-section", "prompt-editor-section"].includes(node.props.className)).map((node) => node.props.className),
      draft: nodes(tree).find((node) => node.type === "textarea")?.props.value,
      turns: nodes(tree).filter((node) => node.props?.className === "chat-turn").length,
    }),
    validationScore: () => nodes(expandAnalysis(tree)).find((node) => node.type?.displayName === "ValidationScore")?.props.score,
    openDetails() {
      nodes(tree).find((node) => node.type === "button" && node.props["aria-label"] === "View details").props.onClick();
      update();
    },
    visibleResult: () => nodes(tree).some((node) => node.props?.["data-result"] === firstResult.finalPrompt),
    async send(label = "Optimize prompt") {
      nodes(tree).find((node) => node.type === "textarea" && node.props.className === "composer-textarea").props.onChange({ target: { value: prompt } });
      update();
      nodes(tree).find((node) => node.type === "button" && (node.props["aria-label"] ?? node.props.children) === label).props.onClick();
      await settle();
    },
    clean() { return this.send("Run Clean"); },
    clear(index = 0) {
      nodes(tree).filter((node) => node.type === "button" && node.props["aria-label"] === "Clear this result")[index].props.onClick();
      update();
    },
    clearAll() {
      nodes(tree).find((node) => node.type === "button" && text(node) === "Remove results").props.onClick();
      update();
    },
    async skipQuestions() {
      nodes(tree).find((node) => ["QuestionBlanks", "ChatReply"].includes(node.type?.displayName)).props.onSkip();
      await settle();
    },
  };
}

test("Chatbox asks only the agent's own questions, in the chat, and waits to paste while it asks", async () => {
  const app = chatbox([askedResult]);
  await app.send();
  assert.equal(app.requests[0].optimizeFurther, true);
  assert.ok(app.blanks(), "The questions are answered in blanks");
  assert.equal(app.replyBoxes(), 0, "The free-text box waits behind \"type a reply instead\"");
  assert.deepEqual(app.thread(), [{ role: "assistant", content: "", questions: askedResult.questions, prompt: "" }]);
  assert.equal(app.applied.length, 0, "Automatic paste waits while the agent is asking");
  assert.ok(!app.buttons().includes("Make it clearer"));
});

test("Clean runs only the free cleanup: no AI pass and no API key needed", async () => {
  const result = { ...firstResult, vagueness: { level: "clear", questions: [] }, canOptimizeFurther: true };
  const app = chatbox([result]);
  const clean = app.cleanControls();
  assert.equal(clean.audit, "Audit only");
  assert.equal(clean.trigger.onClick, undefined, "Opening the explanation does not submit the prompt");
  assert.equal(clean.hasRun, false);
  assert.match(clean.popup, /built-in rules.*without an Anthropic API key/);
  app.setDraft(original);
  assert.equal(app.cleanControls().hasRun, true);
  await app.clean();
  assert.deepEqual(app.requests[0], { prompt: original, target: "chatgpt", context: [], optimizeFurther: false });
  assert.deepEqual(app.results(), [result.finalPrompt]);
  assert.equal(app.traces()[0][0].label, "Cleanup");
  assert.deepEqual(app.applied, [result]);
});

test("the Clean popup can be dismissed permanently before entering a prompt", async () => {
  const app = chatbox([firstResult]);
  assert.match(app.cleanControls().popup, /Don’t show this again/);
  assert.equal(await app.dismissCleanIntro(), 1);
  assert.equal(app.cleanControls().trigger.popoverTarget, undefined);
  assert.equal(app.requests.length, 0);
  await app.send("Clean prompt");
  assert.equal(app.requests[0].optimizeFurther, false);
});

test("the free vagueness questions aren't asked when the agent chose to rewrite", async () => {
  const app = chatbox([{ ...firstResult }]);
  await app.send();
  assert.equal(app.replyBox().props.asking, false, "The box is still there to push back");
  assert.equal(app.visibleResult(), true);
  assert.deepEqual(app.applied, [firstResult]);
});

test("a reply reruns the original prompt with the chat as guidance, never pasted into the prompt", async () => {
  const final = { ...firstResult, finalPrompt: "Plan the community garden project and assign planting tasks to volunteers.",
    vagueness: { level: "clear", questions: [] }, reply: "Got it, a community garden." };
  const app = chatbox([{ ...askedResult, prompt_id: 41 }, final]);
  await app.send();
  await app.reply("  A community garden project. ");
  assert.equal(app.requests.length, 2);
  assert.equal(app.requests[1].prompt, original);
  assert.equal(app.requests[1].optimizeFurther, true);
  assert.equal(app.requests[1].prompt_id, 41, "The chat reuses the saved prompt instead of creating a duplicate");
  assert.deepEqual(app.requests[1].conversation, [
    { role: "assistant", content: "", questions: askedResult.questions, prompt: "" },
    { role: "user", content: "A community garden project." },
  ]);
  assert.deepEqual(app.results(), [final.finalPrompt]);
  assert.equal(app.thread().at(-1).content, "Got it, a community garden.");
  assert.equal(app.replyBox().props.asking, false);
  assert.deepEqual(app.applied, [final]);
  app.openDetails();
  assert.match(app.detailsText(), /community garden project/);
});

test("pushback after a result keeps the current result when nothing better passed", async () => {
  const kept = { ...firstResult, finalPrompt: original, wasOptimized: false,
    reply: "I couldn't work that in without changing what your prompt asks." };
  const app = chatbox([{ ...firstResult, vagueness: { level: "clear", questions: [] } }, kept]);
  await app.send();
  await app.reply("Make it about my garden.");
  assert.deepEqual(app.results(), [firstResult.finalPrompt]);
  assert.equal(app.thread().at(-1).content, kept.reply);
  assert.equal(app.applied.length, 1, "Nothing new is pasted");
});

test("a reply that fails leaves the thread as it was and gives the draft back", async () => {
  const app = chatbox([askedResult, new Error("Network unavailable")]);
  await app.send();
  const { sent } = await app.reply("A community garden.");
  assert.equal(await sent, false);
  assert.equal(app.thread().length, 1);
  assert.ok(app.blanks(), "The blanks are back to answer again");
  assert.match(app.detailsText(), /Network unavailable/);
});

test("only the newest prompt takes chat replies", async () => {
  const clear = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([clear, { ...clear, finalPrompt: "Another concise prompt." }]);
  await app.send();
  await app.send();
  assert.equal(app.replyBoxes(), 1);
  assert.deepEqual(app.followUps(), [
    "Token WatchingYour optimized prompt is ready.",
    "Token WatchingYour optimized prompt is ready.",
  ]);
});

test("a fresh prompt moves on from unanswered follow-up questions", async () => {
  let resolve;
  const next = new Promise((done) => { resolve = done; });
  const reply = "I cut politeness and repeats.";
  const app = chatbox([{ ...askedResult, reply }, next]);
  await app.send();
  assert.ok(app.blanks());
  assert.match(app.threadText(), /I cut politeness and repeats/);
  await app.send();
  assert.equal(app.blanks(), undefined);
  assert.equal(app.replyBoxes(), 0);
  assert.equal(app.requests[1].conversation, undefined);
  resolve(firstResult);
  await app.flush();
  assert.equal(app.followUps().length, 2);
  assert.equal(app.replyBoxes(), 1);
});

test("clear pipeline results do not get client-generated questions despite a polite prompt with background", async () => {
  const result = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([result], `${original} Background: I have been working on this project for months.`);
  await app.send();
  assert.equal(app.replyBox().props.asking, false);
  assert.deepEqual(app.applied, [result]);
});

test("users may skip the agent's questions without running optimization again", async () => {
  const app = chatbox([askedResult]);
  await app.send();
  await app.skipQuestions();
  assert.equal(app.replyBox().props.asking, false);
  assert.equal(app.requests.length, 1);
});

test("details show only metadata and the highest passed validation for the returned result", async () => {
  const finalPrompt = firstResult.finalPrompt;
  const otherPrompt = "A different rewrite that was not selected.";
  const result = { ...firstResult, vagueness: { level: "clear", questions: [] },
    auditResult: { token_count: 80, severity: "Low", issues: ["Repeated request"] },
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
  assert.equal(app.auditorComparison(), undefined);
  app.openDetails();
  assert.deepEqual(app.auditorComparison(), { original, result: finalPrompt });
  assert.equal(app.validationScore(), 8);
  assert.match(app.detailsText(), /Selected result/);
  assert.match(app.detailsText(), /40 tokens saved/);
  assert.match(app.detailsText(), /Original80 tokens→Optimized40 tokens/);
  assert.match(app.detailsText(), /Selected wording change/);
  assert.match(app.detailsText(), /Selected requirement/);
  assert.match(app.detailsText(), /Selected validation/);
  assert.doesNotMatch(app.detailsText(), /Selected trace|Repeated request|Unrelated|Rejected score|Lower selected score|Invalid score|Candidate \d/);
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

test("Audit only keeps its findings separate and does not start an optimization", async () => {
  const result = { auditResult: { token_count: 18, severity: "Low", issues: ["Repeated request"] }, promptTypes: [] };
  const app = chatbox([], original, { context: [] }, result);
  await app.send("Audit only");
  assert.deepEqual(app.requests, []);
  assert.deepEqual(app.audited, [{ prompt: original, target: "chatgpt" }]);
  assert.equal(app.audit(), result);
  assert.equal(app.conversationLayout().draft, "");
  assert.ok(app.detailsText().includes(`Your prompt${original}Audit findings`));
});

test("Audit clears the composer while it runs and restores the draft after failure if the box is empty", async () => {
  let reject;
  const pending = new Promise((_, fail) => { reject = fail; });
  const app = chatbox([], original, { context: [] }, pending);
  await app.send("Audit only");
  assert.equal(app.conversationLayout().draft, "");
  reject(new Error("Audit unavailable"));
  await app.flush();
  assert.equal(app.conversationLayout().draft, original);
  assert.match(app.detailsText(), /Audit unavailable/);
});

test("Audit and optimization display in submission order and reveal the newest result", async () => {
  const audit = { auditResult: { token_count: 18, severity: "Low", issues: [] }, promptTypes: [] };
  const app = chatbox([firstResult], original, { context: [] }, audit);
  await app.send("Audit only");
  assert.equal(app.scrollToNewestResult(), "row home-audit");
  await app.send();
  assert.deepEqual(app.resultOrder(), ["row home-audit", "row home-result"]);
  assert.equal(app.scrollToNewestResult(), "row home-result");
  assert.deepEqual(app.results(), [firstResult.finalPrompt]);
  await app.send("Audit only");
  assert.deepEqual(app.resultOrder(), ["row home-result", "row home-audit"]);
});


test("attachments are uploaded once and retained when replying in the chat", async () => {
  const context = [{ type: "file", file_link: "user-test/spec.pdf", metadata: { name: "spec.pdf" } }];
  const file = { name: "spec.pdf", size: 42, lastModified: 1 };
  const app = chatbox([askedResult, { ...firstResult, finalPrompt: "Plan my project.", vagueness: { level: "clear", questions: [] } }], original, { context });
  app.attach([file]);
  await app.send();
  assert.deepEqual(app.requests[0].context, context);
  assert.deepEqual(app.files(), []);
  await app.reply("The community garden project.");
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
  assert.equal(app.conversationLayout().draft, original);
  assert.match(app.detailsText(), /Some files couldn't be attached/);
});

test("the agent's questions are answered in the chat and may add the user's missing facts", async () => {
  const question = "Which project?";
  const result = { ...firstResult, finalPrompt: original, wasOptimized: false, needsClarification: true, questions: [question] };
  const final = { ...firstResult, needsClarification: false, finalPrompt: "Plan the community garden project.", vagueness: { level: "clear", questions: [] } };
  const context = [{ type: "file", file_link: "user-test/spec.pdf", metadata: { name: "spec.pdf" } }];
  const app = chatbox([result, final], original, { context });
  app.attach([{ name: "spec.pdf", size: 42, lastModified: 1 }]);
  await app.send();
  assert.deepEqual(app.thread()[0].questions, [question]);
  await app.reply("The community garden project.");
  assert.deepEqual(app.requests[1].conversation.at(-1), { role: "user", content: "The community garden project." });
  assert.deepEqual(app.requests[1].context, context);
  assert.equal(app.requests[1].prompt, original);
  assert.deepEqual(app.results(), [final.finalPrompt]);
  assert.equal(app.replyBox().props.asking, false);
  assert.deepEqual(app.applied, [final]);
});

test("successive prompts keep earlier turns above the cleared next-prompt composer", async () => {
  const response = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([response, { ...response, finalPrompt: "Another concise prompt." }]);
  assert.deepEqual(app.conversationLayout().panels, ["prompt-editor-section"]);
  await app.send();
  assert.deepEqual(app.conversationLayout(), {
    panels: ["prompt-results-section", "prompt-editor-section"], draft: "", turns: 1,
  });
  await app.send();
  assert.deepEqual(app.conversationLayout(), {
    panels: ["prompt-results-section", "prompt-editor-section"], draft: "", turns: 2,
  });
  assert.equal(app.requests.length, 2);
});

test("Home shows Today stats only when the composer and conversation are empty", async () => {
  const app = chatbox([firstResult]);
  assert.equal(app.showsTodayStats(), true);
  assert.deepEqual(app.homeSectionOrder(), ["prompt-editor-section", "today-stats"]);
  app.setDraft("A draft prompt");
  assert.equal(app.showsTodayStats(), false);
  app.setDraft("");
  assert.equal(app.showsTodayStats(), true);
  await app.send();
  assert.equal(app.showsTodayStats(), false);
  app.clear();
  assert.equal(app.showsTodayStats(), true);
});

test("Reoptimize submits the displayed result as a new turn and retains uploaded context and the next draft", async () => {
  const first = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const second = { ...first, finalPrompt: "Plan my project and next steps." };
  const context = [{ type: "file", file_link: "user-test/spec.pdf", metadata: { name: "spec.pdf" } }];
  const app = chatbox([first, second], original, { context });
  app.attach([{ name: "spec.pdf", size: 42, lastModified: 1 }]);
  await app.send();
  app.setDraft("My next, unrelated prompt.");
  const nextFile = { name: "next.pdf", size: 12, lastModified: 2 };
  app.attach([nextFile]);
  await app.reoptimize();
  assert.deepEqual(app.requests[1], { prompt: first.finalPrompt, target: "chatgpt", context, optimizeFurther: true });
  assert.deepEqual(app.results(), [first.finalPrompt, second.finalPrompt]);
  assert.equal(app.conversationLayout().turns, 2);
  assert.equal(app.conversationLayout().draft, "My next, unrelated prompt.");
  assert.deepEqual(app.files(), [nextFile]);
  assert.equal(app.uploads.length, 1, "Saved context is reused without uploading the next draft's files");
});

test("a failed Reoptimize run keeps the earlier result and the next draft", async () => {
  const first = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([first, new Error("Network unavailable")]);
  await app.send();
  app.setDraft("A draft I am still writing.");
  await app.reoptimize();
  assert.equal(app.conversationLayout().turns, 2);
  assert.equal(app.conversationLayout().draft, "A draft I am still writing.");
  assert.deepEqual(app.results(), [first.finalPrompt]);
  assert.match(app.detailsText(), /Network unavailable/);
});

test("a History reoptimization runs the saved original in Home and keeps the separate draft and files", async () => {
  const app = chatbox([firstResult]);
  const nextFile = { name: "next.pdf", size: 12, lastModified: 2 };
  app.setDraft("The draft I was writing.");
  app.attach([nextFile]);
  await app.reoptimizeFromHistory({
    org_prompt_txt: "The original saved prompt.", optimized_prompt_txt: "An older rewrite.",
    target: "claude",
  });
  assert.deepEqual(app.requests, [{
    prompt: "The original saved prompt.", target: "claude", context: [], optimizeFurther: true,
  }]);
  assert.deepEqual(app.results(), [firstResult.finalPrompt]);
  assert.match(app.detailsText(), /The original saved prompt\./);
  assert.equal(app.conversationLayout().draft, "The draft I was writing.");
  assert.deepEqual(app.files(), [nextFile]);
  assert.equal(app.uploads.length, 0);
});

test("live pipeline events appear in the trace before the response finishes and remain in prompt details", async () => {
  let resolve;
  const pending = new Promise((done) => { resolve = done; });
  const result = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([pending]);
  await app.send();
  assert.equal(app.conversationLayout().draft, "");
  assert.equal(app.detailsText().split(original).length - 1, 1);
  app.preview({ ...result, finalPrompt: original });
  assert.deepEqual(app.results(), []);
  app.preview({ ...result, finalPrompt: "A distinct cleanup preview." });
  assert.deepEqual(app.results(), []);
  app.setDraft("The next prompt.");
  assert.equal(app.traces()[0][0].status, "running");
  for (const stage of ["auditing", "optimizing", "validating", "optimizing", "validating"]) app.stage(stage);
  assert.deepEqual(app.traces()[0][0].steps.map((step) => step.stage),
    ["preparing", "auditing", "optimizing", "validating", "optimizing", "validating"]);
  assert.equal(app.traces()[0][0].status, "running");
  resolve(result);
  await app.flush();
  assert.deepEqual(app.results(), [result.finalPrompt]);
  assert.equal(app.conversationLayout().draft, "The next prompt.");
  assert.equal(app.traces()[0][0].status, "complete");
  app.openDetails();
  assert.equal(app.traces()[0][0].status, "complete");
});

test("an unchanged optimization displays the original once and explains that it was kept", async () => {
  const app = chatbox([{ finalPrompt: original, wasOptimized: false }]);
  await app.send();
  assert.deepEqual(app.results(), []);
  assert.equal(app.detailsText().split(original).length - 1, 1);
  assert.match(app.detailsText(), /Original prompt kept/);
});

test("result shortcuts work on the finished run and ignore modified or repeated keystrokes", async () => {
  const app = chatbox([firstResult]);
  await app.send();
  assert.deepEqual(app.buttons().filter((label) => /^(Copy|Reoptimize|▸ View details)$/.test(label)),
    ["Copy", "Reoptimize", "▸ View details"]);
  assert.deepEqual(app.resultHeaderActions(), ["Copy", "Reoptimize", "Clear this result"]);
  assert.equal(app.keyDown({ key: "w", ctrlKey: true }), false);
  assert.equal(app.keyDown({ key: "w" }), true);
  assert.ok(app.auditorComparison());
  assert.equal(app.keyDown({ key: "w", repeat: true }), false);
  assert.ok(app.auditorComparison());
  assert.equal(app.keyDown({ key: "d" }), true);
  assert.equal(app.keyDown({ key: "x" }), true);
  assert.equal(app.conversationLayout().turns, 0);
});

test("chat and reoptimization runs keep separate traces, and failures retain the earlier completed run", async () => {
  const result = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([askedResult, result, new Error("Connection lost")]);
  await app.send();
  assert.equal(app.traces()[0][0].status, "needs-input");
  await app.reply("A community garden.");
  assert.deepEqual(app.traces()[0].map((run) => run.status), ["needs-input", "complete"]);
  assert.equal(app.traces()[0][1].label, "Chat reply");
  await app.reoptimize();
  assert.deepEqual(app.traces()[0].map((run) => run.status), ["needs-input", "complete"]);
  assert.equal(app.traces()[1][0].status, "failed");
  assert.equal(app.traces()[1][0].label, "Reoptimization");
});

test("the trace continues updating when prompt details are open during a chat reply", async () => {
  let resolve;
  const pending = new Promise((done) => { resolve = done; });
  const final = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([askedResult, pending]);
  await app.send();
  await app.reply("A community garden.");
  app.openDetails();
  app.stage("auditing");
  assert.equal(app.traces()[0].at(-1).steps.at(-1).stage, "auditing");
  assert.equal(app.traces()[0].at(-1).status, "running");
  resolve(final);
  await app.flush();
  assert.equal(app.traces()[0].at(-1).status, "complete");
});

test("a finished result can be cleared so the next prompt starts clean, one at a time or all together", async () => {
  const response = { ...firstResult, vagueness: { level: "clear", questions: [] } };
  const app = chatbox([response, { ...response, finalPrompt: "Another concise prompt." }, { ...response, finalPrompt: "A third." },
    { ...response, finalPrompt: "A fourth." }]);
  await app.send();
  assert.ok(app.buttons().includes("Remove results"));
  app.setDraft("My next prompt.");
  app.clear();
  assert.deepEqual(app.conversationLayout(), { panels: ["prompt-editor-section"], draft: "My next prompt.", turns: 0 });
  assert.equal(app.replyBoxes(), 0, "Nothing is left to reply to");
  await app.send();
  await app.send();
  assert.deepEqual(app.results(), ["Another concise prompt.", "A third."]);
  app.clear(1);
  assert.deepEqual(app.results(), ["Another concise prompt."], "Clearing one leaves the others");
  await app.send();
  app.clearAll();
  assert.deepEqual(app.conversationLayout().panels, ["prompt-editor-section"]);
  assert.ok(!app.buttons().includes("Remove results"));
  assert.equal(app.requests.length, 4, "Clearing never reruns anything: one request per send");
});


test("asked questions become blanks from the backend's layout, and an older backend gets plain blanks", async () => {
  const clarifications = [{ question: "What is your project about?", label: "project", options: ["a garden", "an app"], start: 25, end: 32 }];
  const app = chatbox([{ ...askedResult, clarifications }]);
  await app.send();
  assert.equal(app.blanks().props.prompt, original);
  assert.deepEqual(app.blanks().props.clarifications, clarifications);
  assert.deepEqual(app.thread()[0].questions, askedResult.questions, "The thread still records what was asked");

  const older = chatbox([askedResult]);
  await older.send();
  assert.deepEqual(older.blanks().props.clarifications,
    [{ question: "What is your project about?", label: "", options: [], start: null, end: null }]);
});

test("answers given in the blanks are sent as one chat reply, and kept when the reply fails", async () => {
  const final = { ...firstResult, finalPrompt: "Plan the community garden project.", vagueness: { level: "clear", questions: [] } };
  const app = chatbox([askedResult, new Error("Network unavailable"), final]);
  await app.send();
  app.setBlankAnswers(["a community garden"]);
  const { sent } = await app.reply("What is your project about? a community garden");
  assert.equal(await sent, false);
  assert.deepEqual(app.blanks().props.answers, ["a community garden"], "A failed reply keeps the answers");
  await app.reply("What is your project about? a community garden");
  assert.deepEqual(app.requests[2].conversation.at(-1), { role: "user", content: "What is your project about? a community garden" });
  assert.equal(app.blanks(), undefined);
  assert.equal(app.replyBox().props.asking, false);
});

test("the person can answer in their own words instead of the blanks", async () => {
  const app = chatbox([askedResult]);
  await app.send();
  app.typeInstead();
  assert.equal(app.blanks(), undefined);
  assert.equal(app.replyBox().props.asking, true);
});


test("answered questions aren't listed again in the chat: the answer lines say what each was", async () => {
  const final = { ...firstResult, finalPrompt: "Plan the community garden project.", reply: "I added the garden.",
    vagueness: { level: "clear", questions: [] } };
  const app = chatbox([askedResult, final]);
  await app.send();
  await app.reply("Project: a community garden");
  const shown = app.threadText();
  assert.doesNotMatch(shown, /What is your project about\?/);
  assert.match(shown, /Project: a community garden/);
  assert.match(shown, /I added the garden\./);
  assert.deepEqual(app.thread()[0].questions, askedResult.questions, "The thread sent to the agent keeps them");
});
