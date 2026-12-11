import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mock, test } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildSync } from "esbuild";

const require = createRequire(import.meta.url);

function load(entry, format = "cjs", external = ["react", "react-dom"]) {
  const { outputFiles } = buildSync({
    entryPoints: [new URL(entry, import.meta.url).pathname], bundle: true, platform: "node", format, external, write: false,
  });
  return outputFiles[0].text;
}

const helpers = await import(`data:text/javascript;base64,${Buffer.from(load("../src/clarify.ts", "esm", [])).toString("base64")}`);
const { promptSegments, answersReply, nextUnanswered, shortAnswer, blankLabel } = helpers;
const orchestrator = await import(`data:text/javascript;base64,${Buffer.from(load("../src/orchestrator.ts", "esm", [])).toString("base64")}`);
const { askedClarifications } = orchestrator;
const componentSource = load("../src/components/QuestionBlanks.tsx");

const prompt = "Make it better.";
const clarifications = [
  { question: 'What does "it" refer to? Paste it or name it.', label: "it", options: [], start: 5, end: 7 },
  { question: 'What should "better" mean here?', label: "goal", options: ["shorter", "clearer", "faster"], start: 8, end: 14 },
];

test("a question about words in the prompt sits on them; the rest follow the prompt", () => {
  assert.deepEqual(promptSegments(prompt, clarifications), [
    { text: "Make " }, { blank: 0, words: "it" }, { text: " " }, { blank: 1, words: "better" }, { text: "." },
  ]);
  const unplaced = { question: "Who is it for?", label: "for", options: [], start: null, end: null };
  assert.deepEqual(promptSegments("Write a post.", [unplaced]), [{ text: "Write a post." }, { text: " " }, { blank: 0 }]);
});

test("a place outside the prompt or overlapping an earlier blank moves that question after the prompt", () => {
  const overlapping = { ...clarifications[1], start: 6, end: 10 };
  const outside = { ...clarifications[1], start: 40, end: 45 };
  assert.deepEqual(promptSegments(prompt, [clarifications[0], overlapping, outside]), [
    { text: "Make " }, { blank: 0, words: "it" }, { text: " better." }, { text: " " }, { blank: 1 }, { text: " " }, { blank: 2 },
  ]);
});

test("answers go to the agent as one short reply, a labelled line per answer, skipping unanswered ones", () => {
  assert.equal(answersReply(clarifications, ["the intro paragraph", "  shorter "]), "It: the intro paragraph\nGoal: shorter");
  assert.equal(answersReply(clarifications, [null, "faster"]), "Goal: faster");
  // the agent's own question has no label, so the line says which question it answers
  assert.equal(answersReply([{ ...clarifications[0], label: "" }], ["the intro"]),
    'What does "it" refer to? Paste it or name it. the intro');
});

test("the next blank to open is the first unanswered one after the last answered, wrapping round", () => {
  assert.equal(nextUnanswered([], 2), 0);
  assert.equal(nextUnanswered(["a", null], 2, 0), 1);
  assert.equal(nextUnanswered([null, "b"], 2, 1), 0);
  assert.equal(nextUnanswered(["a", "b"], 2, 1), null);
});

test("long or multi-line answers are cut to one short line, and a question without a label is numbered", () => {
  assert.equal(shortAnswer("def add(a, b):\n    return a - b  # the bug"), "def add(a, b): return a - b…");
  assert.equal(blankLabel({ ...clarifications[0], label: " " }, 2), "question 3");
});

test("asked clarifications pair with the questions, and anything that doesn't read right becomes a plain blank", () => {
  const base = { needsClarification: true, questions: ["Q1?", "Q2?"], finalPrompt: prompt, wasOptimized: false };
  assert.deepEqual(askedClarifications({ ...base, clarifications: [clarifications[0]] }), [
    { question: "Q1?", label: "", options: [], start: null, end: null },
    { question: "Q2?", label: "", options: [], start: null, end: null },
  ], "A list that doesn't pair up is ignored");
  const [kept, broken] = askedClarifications({ ...base, clarifications: [
    { question: "Pick one?", label: "x", options: ["a", "b", "c", "d", "e", 3, " "], start: 4, end: 2 },
    { question: "", label: "y", options: [], start: null, end: null },
  ] });
  assert.deepEqual(kept, { question: "Pick one?", label: "x", options: ["a", "b", "c", "d"], start: null, end: null });
  assert.deepEqual(broken, { question: "Q2?", label: "", options: [], start: null, end: null });
  assert.deepEqual(askedClarifications({ ...base, needsClarification: false }), []);
});

function staticBlanks(props) {
  const compiled = { exports: {} };
  new Function("module", "exports", "require", componentSource)(compiled, compiled.exports, require);
  return renderToStaticMarkup(React.createElement(compiled.exports.default, {
    prompt, clarifications, answers: [], disabled: false, onAnswers() {}, onSend: async () => true, onSkip() {},
    onTypeInstead() {}, ...props,
  }));
}

test("the paused state shows the prompt with yellow blanks, the count, and the first question open", () => {
  const html = staticBlanks();
  assert.match(html, /Paused · 2 blanks to fill/);
  assert.match(html, /0 \/ 2 filled/);
  assert.match(html, /class="blank"[^>]*>it ▾/);
  assert.match(html, /class="blank"[^>]*>better ▾/);
  assert.match(html, /What does &quot;it&quot; refer to\?/, "The first unanswered question is open");
  assert.match(html, /<textarea/, "A question with no options takes a typed answer");
  assert.match(html, /disabled="">Continue/, "Continue waits for every answer");
});

test("an answered blank shows its answer and folds into an answer row with change", () => {
  const html = staticBlanks({ answers: ["the intro", null] });
  assert.match(html, /class="blank blank-done"[^>]*>the intro ▾/);
  assert.match(html, /class="answer-row"/);
  assert.match(html, />Change</);
  assert.match(html, /1 \/ 2 filled/);
  assert.match(html, /What should &quot;better&quot; mean here\?/, "The next unanswered question is open");
  assert.match(html, /aria-pressed="false"[^>]*><span class="pill-key" aria-hidden="true">1<\/span>shorter/);
});

// Drives the component's real handlers with hooks kept between renders, without a DOM
function blanks(props = {}) {
  const state = [];
  const refs = [];
  let cursor = 0;
  let refCursor = 0;
  let answers = props.answers ?? [];
  const sent = [];
  const answerUpdates = [];
  const listeners = new Set();
  const mockReact = { ...React,
    useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = typeof initial === "function" ? initial() : initial;
      return [state[index], (value) => { state[index] = typeof value === "function" ? value(state[index]) : value; render(); }];
    },
    useRef(initial) {
      const index = refCursor++;
      if (!(index in refs)) refs[index] = { current: initial };
      return refs[index];
    },
    useEffect() {},
  };
  globalThis.window = { matchMedia: () => ({ matches: false }), addEventListener: (_, fn) => listeners.add(fn),
    removeEventListener: (_, fn) => listeners.delete(fn) };
  const compiled = { exports: {} };
  new Function("module", "exports", "require", componentSource)(compiled, compiled.exports,
    (name) => name === "react" ? mockReact : require(name));
  let tree;
  function render() {
    cursor = 0;
    refCursor = 0;
    tree = compiled.exports.default({ prompt, clarifications, disabled: false, answers,
      onAnswers: (next) => { answers = next; answerUpdates.push(next); render(); },
      onSend: async (text) => { sent.push(text); return true; }, onSkip() {}, onTypeInstead() {}, ...props, answers });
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
  render();
  const find = (predicate) => nodes(tree).find(predicate);
  return {
    sent, answerUpdates, answers: () => answers,
    pill: (label) => find((node) => node.props?.className === "pill pill-o answer-pill" && text(node).endsWith(label)),
    typed(value) {
      find((node) => ["input", "textarea"].includes(node.type)).props.onChange({ target: { value } });
      find((node) => node.type === "form").props.onSubmit({ preventDefault() {} });
    },
    button: (label) => find((node) => node.type === "button" && text(node).trim().startsWith(label)),
    blank: (words) => find((node) => node.type === "button" && node.props.className?.startsWith("blank") && text(node).startsWith(words)),
    openQuestion: () => find((node) => node.props?.className === "blank-pop")?.props["aria-label"],
    text: () => text(tree),
  };
}

test("a tapped option shows a check, then folds into an answer and the next blank opens", () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const app = blanks({ answers: ["the intro", null] });
    app.pill("clearer").props.onClick();
    assert.equal(app.pill("clearer").props["aria-pressed"], true);
    assert.match(app.text(), /✓clearer/);
    assert.deepEqual(app.answerUpdates, [], "The answer folds in after the check has shown");
    mock.timers.tick(250);
    assert.deepEqual(app.answers(), ["the intro", "clearer"]);
    assert.equal(app.openQuestion(), undefined, "Nothing is left to open");
    assert.equal(app.button("Continue").props.disabled, false);
  } finally {
    mock.timers.reset();
  }
});

test("typed answers, change and continue send every answer as one reply", async () => {
  const app = blanks();
  app.typed("  the intro paragraph ");
  assert.deepEqual(app.answers(), ["the intro paragraph", null]);
  assert.equal(app.openQuestion(), 'What should "better" mean here?');
  app.typed("punchier");
  assert.equal(app.button("Continue").props.disabled, false);
  app.button("Change").props.onClick();
  assert.equal(app.openQuestion(), 'What does "it" refer to? Paste it or name it.', "Change reopens that question");
  app.typed("the summary");
  await app.button("Continue").props.onClick();
  assert.deepEqual(app.sent, ["It: the summary\nGoal: punchier"]);
});

test("with Reduce Motion an option folds in at once, and tapping an open blank closes it", () => {
  const app = blanks({ answers: ["the intro", null] });
  globalThis.window.matchMedia = () => ({ matches: true });
  app.pill("faster").props.onClick();
  assert.deepEqual(app.answers(), ["the intro", "faster"]);
  app.blank("faster").props.onClick();
  assert.equal(app.openQuestion(), 'What should "better" mean here?');
  app.blank("faster").props.onClick();
  assert.equal(app.openQuestion(), undefined);
});
