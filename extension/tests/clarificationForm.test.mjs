import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/components/ClarificationForm.tsx", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", external: ["react", "react-dom"], write: false,
});
const require = createRequire(import.meta.url);
function componentWithReact(react) {
  const compiled = { exports: {} };
  new Function("module", "exports", "require", outputFiles[0].text)(compiled, compiled.exports,
    (name) => name === "react" ? react : require(name));
  return compiled.exports.default;
}
const ClarificationForm = componentWithReact(React);
const questions = ["Who is the audience?", "What output format do you need?"];
function render(drafts = {}, disabled = false) {
  return renderToStaticMarkup(React.createElement(ClarificationForm, {
    questions, promptTypes: [], drafts, onDraftChange() {}, onSubmit() {}, disabled,
  }));
}

test("only the first question is shown, with labeled choices and no preselected answer", () => {
  const html = render();
  assert.match(html, /Question 1 of 2/);
  assert.ok(html.includes(questions[0]));
  assert.ok(!html.includes(questions[1]));
  const checkboxes = [...html.matchAll(/<input\b([^>]*)type="checkbox"([^>]*)>/g)];
  assert.equal(checkboxes.length, 4);
  const groups = new Set();
  for (const match of checkboxes) {
    const attributes = `${match[1]} ${match[2]}`;
    assert.doesNotMatch(attributes, /checked=/);
    assert.ok(html.includes(`for="${attributes.match(/id="([^"]+)"/)[1]}"`));
    groups.add(attributes.match(/name="([^"]+)"/)[1]);
  }
  assert.equal(groups.size, 1);
  assert.doesNotMatch(html, /<textarea/);
  assert.match(html, />Skip<\/button>/);
  assert.match(html, /disabled=""[^>]*>Back<\/button>/);
});

test("busy forms disable the controls while retaining custom answer drafts", () => {
  const html = render({ [questions[0]]: { choiceId: "custom", detail: "New Python students" } }, true);
  assert.match(html, /<fieldset\b[^>]*disabled=""/);
  assert.ok(html.includes("New Python students"));
  const field = html.match(/<textarea\b([^>]*)>/)[1];
  assert.match(field, /maxLength="2000"/i);
  assert.ok(html.includes(`for="${field.match(/id="([^"]+)"/)[1]}"`));
  // Optional fields cannot prevent Skip or Back through browser form validation.
  assert.doesNotMatch(field, /required=/);
});

// A small hook harness exercises the real component's event handlers and controlled
// drafts without a browser. DOM focus and animation are left to browser rendering.
function wizard(questionList = questions) {
  const state = [];
  let cursor = 0;
  let tree;
  const submissions = [];
  const props = {
    questions: questionList, promptTypes: [], drafts: {}, disabled: false,
    onDraftChange(question, draft) { props.drafts = { ...props.drafts, [question]: draft }; },
    onSubmit(answers, skipped) { submissions.push({ answers, skipped }); },
  };
  const Component = componentWithReact({
    ...React,
    useId: () => "wizard",
    useRef: (current) => ({ current }),
    useEffect() {},
    useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = initial;
      return [state[index], (value) => { state[index] = typeof value === "function" ? value(state[index]) : value; }];
    },
  });
  function update() { cursor = 0; tree = Component(props); }
  function nodes(node) {
    if (!node || typeof node !== "object") return [];
    if (Array.isArray(node)) return node.flatMap((child) => nodes(child));
    return [node, ...nodes(node.props?.children)];
  }
  function text(node) {
    if (typeof node === "string" || typeof node === "number") return String(node);
    if (Array.isArray(node)) return node.map(text).join("");
    return node ? text(node.props?.children) : "";
  }
  function button(label) { return nodes(tree).find((node) => node.type === "button" && text(node) === label); }
  update();
  return {
    submissions,
    text: () => text(tree),
    nodes: () => nodes(tree),
    click(label) {
      const node = button(label);
      assert.ok(node, `Button ${label} exists`);
      assert.ok(!node.props.disabled, `Button ${label} is enabled`);
      if (node.props.type === "submit") tree.props.onSubmit({ preventDefault() {} });
      else node.props.onClick();
      update();
    },
    choose(id) {
      const node = nodes(tree).find((item) => item.type === "input" && item.props.value === id);
      assert.ok(node, `Choice ${id} exists on this slide`);
      node.props.onChange();
      update();
    },
    type(value) {
      const field = nodes(tree).find((item) => item.type === "textarea");
      assert.ok(field);
      field.props.onChange({ target: { value } });
      update();
    },
    nextDisabled: () => button("Next")?.props.disabled,
  };
}

test("Next advances after selections are finished, and Back retains them", () => {
  const form = wizard();
  form.choose("beginners");
  assert.match(form.text(), /Question 1 of 2/);
  form.click("Next");
  assert.match(form.text(), /Question 2 of 2/);
  assert.ok(!form.text().includes(questions[0]));
  form.click("Back");
  assert.match(form.text(), /Question 1 of 2/);
  assert.ok(form.nodes().find((node) => node.type === "input" && node.props.value === "beginners").props.checked);
  form.click("Next");
  form.choose("bullets");
  form.click("Next");
  assert.match(form.text(), /Review your choices/);
  assert.equal(form.submissions.length, 0, "Selecting the last choice does not start a network request");
  form.click("Send choices");
  assert.deepEqual(form.submissions, [{ answers: [
    { question: questions[0], answer: "The intended audience has no prior knowledge of the topic." },
    { question: questions[1], answer: "Format the response as bullet points." },
  ], skipped: [] }]);
});

test("meaning questions submit only the selected interpretations after Next", () => {
  const taskQuestions = ["Should I write tests, or run it and report what happens?",
    "Update it how: change the content, or upgrade it to a newer version?"];
  const form = wizard(taskQuestions);
  form.choose("write-tests");
  form.click("Next");
  assert.match(form.text(), /Question 2 of 2/);
  form.click("Back");
  assert.ok(form.nodes().find((node) => node.type === "input" && node.props.value === "write-tests").props.checked);
  form.click("Next");
  form.choose("version");
  form.click("Next");
  form.click("Send choices");
  assert.deepEqual(form.submissions, [{ answers: [
    { question: taskQuestions[0], answer: "By test, I mean write tests for the provided material." },
    { question: taskQuestions[1], answer: "By update, I mean upgrade to a newer version." },
  ], skipped: [] }]);
});

test("custom answers advance only after typing and pressing Next", () => {
  const form = wizard();
  form.choose("custom");
  assert.match(form.text(), /Question 1 of 2/);
  assert.equal(form.nextDisabled(), true);
  form.type("New Python students");
  assert.equal(form.nextDisabled(), false);
  form.click("Next");
  form.click("Back");
  assert.equal(form.nodes().find((node) => node.type === "textarea").props.value, "New Python students");
  form.click("Next");
  form.click("Skip");
  form.click("Send choices");
  assert.deepEqual(form.submissions[0], {
    answers: [{ question: questions[0], answer: "New Python students" }], skipped: [questions[1]],
  });
});

test("skipping an answered question excludes it while Back allows changing that decision", () => {
  const form = wizard();
  form.choose("beginners");
  form.click("Next");
  form.click("Back");
  form.click("Skip");
  form.choose("table");
  form.click("Next");
  assert.match(form.text(), /1 answered · 1 skipped/);
  form.click("Send choices");
  assert.deepEqual(form.submissions[0], {
    answers: [{ question: questions[1], answer: "Format the response as a table." }], skipped: [questions[0]],
  });
});

test("every question may be skipped and finishing submits no invented answers", () => {
  const form = wizard();
  form.click("Skip");
  form.click("Skip");
  assert.match(form.text(), /0 answered · 2 skipped/);
  form.click("Keep current result");
  assert.deepEqual(form.submissions, [{ answers: [], skipped: questions }]);
});

test("revisiting a skipped question preserves the draft and answering removes its skipped status", () => {
  const form = wizard();
  form.choose("custom");
  form.type("Students");
  form.click("Skip");
  form.click("Back");
  assert.equal(form.nodes().find((node) => node.type === "textarea").props.value, "Students");
  form.click("Next");
  form.choose("table");
  form.click("Next");
  assert.match(form.text(), /2 answered · 0 skipped/);
});

test("multiple cleanup selections survive Back and review without duplicate or contradictory instructions", () => {
  const questions = ["What can we remove?", "How much can we change the wording?", "Is this background information necessary?"];
  const form = wizard(questions);
  assert.equal(form.nextDisabled(), true);
  form.choose("repetition");
  form.choose("filler");
  assert.match(form.text(), /Question 1 of 3/);
  for (const id of ["repetition", "filler"]) {
    assert.ok(form.nodes().find((node) => node.type === "input" && node.props.value === id).props.checked);
  }
  form.click("Next");
  form.choose("small-cuts");
  form.choose("custom");
  assert.equal(form.nextDisabled(), true, "A selected custom answer needs its actual detail");
  form.type("Keep the delivery date.");
  form.choose("concise-rewrite");
  assert.equal(form.nodes().find((node) => node.type === "input" && node.props.value === "small-cuts").props.checked, false);
  assert.ok(form.nodes().find((node) => node.type === "input" && node.props.value === "custom").props.checked);
  form.click("Next");
  form.choose("essential-context");
  form.choose("unnecessary-detail");
  form.click("Next");
  assert.match(form.text(), /3 answered · 0 skipped/);
  form.click("Back");
  for (const id of ["essential-context", "unnecessary-detail"]) {
    assert.ok(form.nodes().find((node) => node.type === "input" && node.props.value === id).props.checked);
  }
  form.click("Next");
  form.click("Send choices");
  assert.deepEqual(form.submissions[0], { answers: [
    { question: questions[0], answer: "Remove repetition and polite filler; preserve requirements." },
    { question: questions[1], answer: "Rewrite concisely; preserve meaning and requirements. Keep the delivery date." },
    { question: questions[2], answer: "Keep essential background and requirements. Remove background unrelated to the request; preserve requirements." },
  ], skipped: [] });
});

test("deselecting all choices requires another selection or Skip, and skipped choices are not submitted", () => {
  const form = wizard(["What can we remove?"]);
  form.choose("repetition");
  form.choose("filler");
  form.choose("repetition");
  form.choose("filler");
  assert.equal(form.nextDisabled(), true);
  form.click("Skip");
  form.click("Keep current result");
  assert.deepEqual(form.submissions, [{ answers: [], skipped: ["What can we remove?"] }]);
});
