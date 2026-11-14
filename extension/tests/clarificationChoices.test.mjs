import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/clarificationChoices.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { clarificationChoices, clarificationAnswer, clarificationDetailLimit, clarificationDraftDetailLimit,
  selectedChoiceIds, toggleClarificationChoice } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);
const choose = (question, choiceId, detail = "", types = []) => clarificationAnswer(question, { choiceId, detail }, types);

test("no answer is invented until a user makes a valid selection", () => {
  const question = "Who is the audience?";
  assert.equal(clarificationAnswer(question, undefined), null);
  assert.equal(choose(question, "invalid"), null);
  assert.equal(choose(question, "beginners"), "The intended audience has no prior knowledge of the topic.");
  assert.equal(choose(question, "beginners", "This unused custom draft must not enter the prompt"), choose(question, "beginners"));
});

test("length questions cannot turn short into a preset word budget", () => {
  assert.equal(choose("What output format do you need?", "table"), "Format the response as a table.");
  for (const question of ["How long should the guide be, and in what format?", "How long should it be?"]) {
    assert.equal(choose(question, "short"), null);
    assert.equal(choose(question, "detail"), null);
    assert.doesNotMatch(JSON.stringify(clarificationChoices(question)), /150|400|800|3.5|5.8/);
    assert.equal(choose(question, "detail", "Keep the original request broad."), "Keep the original request broad.");
  }
});

test("language choices distinguish programming from the response's natural language", () => {
  assert.equal(choose("Which programming language should it be in?", "python"), "Use Python as the programming language.");
  assert.equal(choose("Which language?", "typescript", "", ["code"]), "Use TypeScript as the programming language.");
  assert.equal(choose("Which language should it be translated into?", "spanish", "", ["code"]), "Write the response in Spanish.");
});

test("the pipeline's improvement question offers clarity and repetition goals before tone-only choices", () => {
  const question = "Improve it toward what: shorter, clearer, more formal, faster, or something else?";
  assert.ok(clarificationChoices(question).some((choice) => choice.id === "clearer"));
  assert.ok(clarificationChoices(question).some((choice) => choice.id === "shorter"));
  assert.ok(choose(question, "clearer").includes("easier to understand"));
});

test("the combined improvement question offers concrete choices with no default answer", () => {
  const question = "What should improve most?";
  assert.deepEqual(clarificationChoices(question).map(({ id }) => id), ["clearer", "shorter", "formal", "custom"]);
  assert.equal(clarificationAnswer(question, undefined), null);
  assert.equal(choose(question, "shorter"), "Remove repeated requests and redundant wording without dropping requirements.");
});

test("explicit task alternatives can be selected without typing them again", () => {
  assert.equal(choose("What should I do with this: review it, rewrite it, shorten it, or check it for mistakes?", "review"),
    "Review the provided material and give feedback without rewriting it.");
  const question = "Do you want all of these, or only one: summarize or translate?";
  assert.equal(choose(question, "task-1"), "Only perform the task: translate.");
  assert.ok(clarificationChoices(question).some((choice) => choice.label === "Summarize"));
});

test("ambiguous instructions offer concrete interpretations instead of requiring a typed answer", () => {
  const examples = [
    ["Should I write tests, or run it and report what happens?", "write-tests", "By test, I mean write tests for the provided material."],
    ["Clean it how: remove duplicates, fix formatting, or drop missing values?", "duplicates", "By clean, I mean remove duplicate entries."],
    ["Update it how: change the content, or upgrade it to a newer version?", "version", "By update, I mean upgrade to a newer version."],
    ["Check it for what: errors, style, or whether it works?", "behavior", "By check, I mean verify whether it works."],
    ["Handle it how: catch and log it, retry, or show an error?", "retry", "By handle, I mean retry the failed operation."],
    ["Should I review it, explain it, or fix it?", "explain", "By look at it, I mean explain it."],
    ["Deal with it how: fix it, remove it, or work around it?", "workaround", "By deal with it, I mean work around the issue."],
  ];
  for (const [question, id, answer] of examples) {
    const choices = clarificationChoices(question);
    assert.ok(choices.filter((choice) => choice.answer && !choice.detailLabel).length >= 2);
    assert.equal(choose(question, id), answer);
    assert.equal(clarificationAnswer(question, undefined), null);
    assert.ok(choices.some((choice) => choice.id === "custom"));
    assert.doesNotMatch(JSON.stringify(choices), /150|word limit|word count|audience/);
  }
});

test("reference and error questions require the actual missing material", () => {
  for (const question of ["Which report? Paste it or name it.", "What goes wrong? Paste the error, or say what happens and what you expected."]) {
    const choices = clarificationChoices(question);
    assert.ok(choices.every((choice) => choice.detailLabel));
    for (const choice of choices) assert.equal(choose(question, choice.id), null);
    assert.equal(choose(question, choices[0].id, "The actual code or error goes here."), "The actual code or error goes here.");
  }
});

test("compound audience/goal questions require both parts instead of accepting just an audience", () => {
  const question = "Who is this for, and what should it achieve?";
  assert.equal(choose(question, "beginners"), null);
  assert.equal(choose(question, "beginners", "Help them build their first web page."),
    "The intended audience has no prior knowledge of the topic. Help them build their first web page.");
});

test("specific categories, scope and numeric ranges need the user's details", () => {
  assert.equal(choose("Which categories should I sort them into?", "named"), null);
  assert.equal(choose("What exactly should 'everything' cover?", "specific"), null);
  assert.equal(choose("How much is 'a few'? Give a number if it matters.", "range"), null);
  assert.equal(choose("How much is 'a few'? Give a number if it matters.", "range", "3 to 5 examples"), "3 to 5 examples");
  assert.equal(choose("Do you want all of these, or only one: compare, explain?", "all"), "Perform all the tasks explicitly listed in my original prompt.");
});

test("custom answers stay available and cannot be submitted blank or above the limit", () => {
  assert.ok(clarificationChoices("A very specific question?").some((choice) => choice.id === "custom"));
  assert.equal(choose("A very specific question?", "custom", "  A concrete answer.  "), "A concrete answer.");
  assert.equal(choose("A very specific question?", "custom", " \n "), null);
  assert.equal(choose("A very specific question?", "custom", "a".repeat(2001)), null);
});

test("required extra details respect the total answer limit, including the selected choice", () => {
  const question = "Who is this for and what should it achieve?";
  const choice = clarificationChoices(question).find((option) => option.id === "beginners");
  const limit = clarificationDetailLimit(choice);
  assert.equal(choose(question, "beginners", "a".repeat(limit)).length, 2000);
  assert.equal(choose(question, "beginners", "a".repeat(limit + 1)), null);
});

test("multiple safe cuts become one brief answer and legacy Both drafts retain their selections", () => {
  const question = "What can we remove?";
  const expected = "Remove repetition and polite filler; preserve requirements.";
  assert.equal(clarificationAnswer(question, { choiceIds: ["filler", "repetition", "filler"], detail: "" }), expected);
  assert.equal(choose(question, "both"), expected);
  assert.deepEqual(selectedChoiceIds({ choiceId: "both", detail: "" }), ["repetition", "filler"]);
  assert.ok(!clarificationChoices(question).some(({ id }) => id === "both"), "The checkbox form no longer needs a redundant Both option");
  assert.equal(clarificationAnswer(question, { choiceIds: ["filler", "invalid"], detail: "" }), null);
});

test("selecting a different wording approach replaces only its conflicting counterpart", () => {
  const question = "How much can we change the wording?";
  const first = { choiceIds: ["small-cuts", "custom"], detail: "Keep the deadline." };
  const next = toggleClarificationChoice(question, first, "concise-rewrite");
  assert.deepEqual(next, { choiceIds: ["custom", "concise-rewrite"], detail: "Keep the deadline." });
  assert.deepEqual(first.choiceIds, ["small-cuts", "custom"], "The prior draft is not mutated");
  assert.equal(clarificationAnswer(question, { choiceIds: ["small-cuts", "concise-rewrite"], detail: "" }), null);
  assert.deepEqual(toggleClarificationChoice(question, next, "custom").choiceIds, ["concise-rewrite"]);
});

test("combined preset and custom answers share one total limit and do not repeat custom details", () => {
  const question = "Is this background information necessary?";
  const draft = { choiceIds: ["essential-context", "unnecessary-detail", "custom"], detail: "" };
  assert.equal(clarificationAnswer(question, draft), null);
  const limit = clarificationDraftDetailLimit(question, draft);
  assert.equal(clarificationAnswer(question, { ...draft, detail: "a".repeat(limit) }).length, 2000);
  assert.equal(clarificationAnswer(question, { ...draft, detail: "a".repeat(limit + 1) }), null);
  const answer = clarificationAnswer(question, { ...draft, detail: "Keep the deadline." });
  assert.equal(answer.split("Keep the deadline.").length - 1, 1);
  assert.match(answer, /Keep essential background/);
  assert.match(answer, /Remove background unrelated/);
});
