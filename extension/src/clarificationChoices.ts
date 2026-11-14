import { IMPROVEMENT_QUESTION, MAX_ANSWER_LENGTH } from "./clarification";
import { SIMPLIFICATION_QUESTIONS, simplificationChoices } from "./cleanupPreferences";

export type ClarificationDraft = { detail: string; choiceIds: string[]; choiceId?: never }
  | { detail: string; choiceId: string; choiceIds?: never };
export type ClarificationChoice = {
  id: string;
  label: string;
  description?: string;
  answer?: string;
  detailLabel?: string;
};

const custom: ClarificationChoice = {
  id: "custom", label: "Other — write my answer", detailLabel: "Your answer",
};

const improvementGoals: ClarificationChoice[] = [
  { id: "clearer", label: "Clearer wording", description: "Easier to understand; same meaning", answer: "Make the wording easier to understand while preserving the original meaning." },
  { id: "shorter", label: "Less repetition", description: "Keep every requirement", answer: "Remove repeated requests and redundant wording without dropping requirements." },
  { id: "formal", label: "More formal", description: "Businesslike and respectful", answer: "Use businesslike, respectful wording while preserving the original meaning." },
];

// Interpret words already in the prompt. These choices do not invent a word
// budget, audience or other requirement for the eventual LLM response.
const meaningChoices: Array<{ pattern: RegExp; choices: ClarificationChoice[] }> = [
  { pattern: /^should i write tests,? or run it and report what happens\??$/, choices: [
    { id: "write-tests", label: "Write tests", answer: "By test, I mean write tests for the provided material." },
    { id: "run-tests", label: "Run it and report results", answer: "By test, I mean run the provided material and report what happens." },
  ] },
  { pattern: /^clean it how:/, choices: [
    { id: "duplicates", label: "Remove duplicates", answer: "By clean, I mean remove duplicate entries." },
    { id: "formatting", label: "Fix formatting", answer: "By clean, I mean fix the existing formatting." },
    { id: "missing-values", label: "Remove missing values", answer: "By clean, I mean remove entries with missing values." },
  ] },
  { pattern: /^update it how:/, choices: [
    { id: "content", label: "Change the content", answer: "By update, I mean change the existing content." },
    { id: "version", label: "Upgrade the version", answer: "By update, I mean upgrade to a newer version." },
  ] },
  { pattern: /^check it for what:/, choices: [
    { id: "errors", label: "Errors", answer: "By check, I mean look for errors." },
    { id: "style", label: "Writing style", answer: "By check, I mean review the writing style." },
    { id: "behavior", label: "Whether it works", answer: "By check, I mean verify whether it works." },
  ] },
  { pattern: /^handle it how:/, choices: [
    { id: "log", label: "Catch and log it", answer: "By handle, I mean catch and log the error." },
    { id: "retry", label: "Retry", answer: "By handle, I mean retry the failed operation." },
    { id: "show-error", label: "Show an error", answer: "By handle, I mean show an error message." },
  ] },
  { pattern: /^should i review it, explain it, or fix it\??$/, choices: [
    { id: "review", label: "Review it", answer: "By look at it, I mean review it." },
    { id: "explain", label: "Explain it", answer: "By look at it, I mean explain it." },
    { id: "fix", label: "Fix it", answer: "By look at it, I mean fix it." },
  ] },
  { pattern: /^deal with it how:/, choices: [
    { id: "fix", label: "Fix it", answer: "By deal with it, I mean fix the issue." },
    { id: "remove", label: "Remove it", answer: "By deal with it, I mean remove the item causing the issue." },
    { id: "workaround", label: "Work around it", answer: "By deal with it, I mean work around the issue." },
  ] },
];

export function clarificationChoices(question: string, promptTypes: string[] = []): ClarificationChoice[] {
  const text = question.toLowerCase().replace(/\s+/g, " ").trim();
  const audience = /\baudience\b|\bwho\b.*\bfor\b/.test(text);
  const goal = /achieve|goal|outcome|objective/.test(text);
  let options: ClarificationChoice[];
  const interpretation = meaningChoices.find(({ pattern }) => pattern.test(text));
  const cleanup = simplificationChoices(question);

  if (cleanup) {
    options = cleanup;
  } else if (interpretation) {
    options = interpretation.choices;
  } else if (/what should (?:i|the model) do|review it.*rewrite it.*shorten it/.test(text)) {
    options = [
      { id: "review", label: "Review", description: "Give feedback without rewriting", answer: "Review the provided material and give feedback without rewriting it." },
      { id: "rewrite", label: "Rewrite", description: "Preserve meaning and requirements", answer: "Rewrite the provided material while preserving its meaning and requirements." },
      { id: "shorten", label: "Shorten", description: "Keep all requirements", answer: "Shorten the provided material without removing any requirements." },
      { id: "correct", label: "Check for mistakes", answer: "Check the provided material for mistakes and explain any corrections." },
    ];
  } else if (/what goes wrong|what happens|error|expected.*(?:behavior|behaviour|output)/.test(text)) {
    options = [
      { id: "error", label: "An error message", detailLabel: "Paste the error and explain what you expected instead" },
      { id: "output", label: "Unexpected output", detailLabel: "Describe the actual and expected output" },
      { id: "nothing", label: "Nothing happens", detailLabel: "Describe the steps you took and what should happen" },
    ];
  } else if (/paste|refer to|which (?:file|document|report|text|code)|what to fix/.test(text)) {
    options = [
      { id: "paste", label: "Paste the relevant content", detailLabel: "Paste the code, text, or other material" },
      { id: "identify", label: "Name or describe it", detailLabel: "Identify the exact item and provide the relevant details" },
    ];
  } else if (audience && /\bemail\b|\bmessage\b|\bletter\b/.test(text)) {
    options = [
      { id: "manager", label: "My manager", answer: "The recipient is my manager." },
      { id: "colleague", label: "A colleague", answer: "The recipient is a colleague." },
      { id: "customer", label: "A customer", answer: "The recipient is a customer." },
    ];
  } else if (audience) {
    options = [
      { id: "beginners", label: "Beginners", description: "No prior knowledge of the topic", answer: "The intended audience has no prior knowledge of the topic." },
      { id: "familiar", label: "Some experience", description: "Familiar with the basics", answer: "The intended audience already knows the basics of the topic." },
      { id: "experts", label: "Experts", description: "Advanced knowledge of the topic", answer: "The intended audience has advanced knowledge of the topic." },
    ];
  } else if (text === IMPROVEMENT_QUESTION.toLowerCase() || /improve.*toward/.test(text)) {
    options = improvementGoals;
  } else if (/how long|\blength\b|\bwords\b|\bsentences\b/.test(text)) {
    // Never convert a broad request such as "short" into an invented word limit.
    // Known output-length questions are filtered before showing the form.
    options = [{ id: "detail", label: "Explain what I meant", detailLabel: "Clarify only the wording or limit you intended; leave it broad if no exact limit is needed" }];
  } else if (/\bformat\b|\bstructure\b|\blayout\b/.test(text)) {
    options = [
      { id: "bullets", label: "Bullet points", answer: "Format the response as bullet points." },
      { id: "steps", label: "Numbered steps", answer: "Format the response as numbered steps." },
      { id: "paragraphs", label: "Paragraphs", answer: "Format the response as paragraphs." },
      { id: "table", label: "A table", answer: "Format the response as a table." },
    ];
  } else if (/programming language/.test(text) || (/\blanguage\b/.test(text) && promptTypes.includes("code") && !/translat/.test(text))) {
    options = [
      { id: "python", label: "Python", answer: "Use Python as the programming language." },
      { id: "javascript", label: "JavaScript", answer: "Use JavaScript as the programming language." },
      { id: "typescript", label: "TypeScript", answer: "Use TypeScript as the programming language." },
    ];
  } else if (/\blanguage\b|translat.*into/.test(text)) {
    options = [
      { id: "english", label: "English", answer: "Write the response in English." },
      { id: "spanish", label: "Spanish", answer: "Write the response in Spanish." },
      { id: "french", label: "French", answer: "Write the response in French." },
    ];
  } else if (/judged on|\bcriteria\b|\bprice\b.*\bspeed\b/.test(text)) {
    options = [
      { id: "cost", label: "Lowest cost", answer: "Use the lowest cost as the main comparison criterion." },
      { id: "speed", label: "Best performance", answer: "Use speed and performance as the main comparison criterion." },
      { id: "ease", label: "Easiest to use", answer: "Use ease of use as the main comparison criterion." },
    ];
  } else if (/\btone\b|\bvoice\b|professional|friendly|formal/.test(text)) {
    options = [
      { id: "professional", label: "Professional", description: "Businesslike and respectful", answer: "Use businesslike, respectful wording." },
      { id: "friendly", label: "Friendly", description: "Warm and conversational", answer: "Use warm, conversational wording." },
      { id: "direct", label: "Direct", description: "Straightforward and concise", answer: "Use straightforward, concise wording." },
    ];
  } else if (/\bcategories\b|sort.*into/.test(text)) {
    options = [
      { id: "topics", label: "By topic", answer: "Group the items by topic, using category names based on their content." },
      { id: "named", label: "Categories I specify", detailLabel: "List the exact category names to use" },
    ];
  } else if (/how many/.test(text)) {
    options = [
      { id: "one", label: "1", answer: "Use exactly 1 for the quantity being clarified." },
      { id: "three", label: "3", answer: "Use exactly 3 for the quantity being clarified." },
      { id: "five", label: "5", answer: "Use exactly 5 for the quantity being clarified." },
    ];
  } else if (/how much|give a number|exact amount/.test(text)) {
    options = [
      { id: "exact", label: "An exact amount", detailLabel: "Enter the amount and its unit" },
      { id: "range", label: "A range", detailLabel: "Enter the minimum, maximum, and unit" },
      { id: "unlimited", label: "No fixed amount", answer: "There is no fixed numerical amount or limit for this part of the request." },
    ];
  } else if (/all of these|only one|what exactly.*cover|what else.*include/.test(text)) {
    const taskList = question.match(/only one:\s*(.+?)\s*\?$/i)?.[1];
    const tasks = taskList?.split(/,\s*|\s+(?:or|and)\s+/i).map((task) => task.trim()).filter(Boolean) ?? [];
    options = [
      { id: "all", label: "All listed tasks", answer: "Perform all the tasks explicitly listed in my original prompt." },
      { id: "specific", label: "Only specific items", detailLabel: "List exactly which items or tasks to include" },
    ];
    if (tasks.length >= 2 && tasks.length <= 4 && tasks.every((task) => task.length <= 80)) {
      options = [options[0]!, ...tasks.map((task, index) => ({
        id: `task-${index}`, label: task.charAt(0).toUpperCase() + task.slice(1), answer: `Only perform the task: ${task}.`,
      }))];
    }
    // An open-ended reference such as "and so on" cannot be resolved by saying "all".
    if (!/all of these|only one/.test(text)) options = [{ id: "specific", label: "Only specific items", detailLabel: "List exactly which items or tasks to include" }];
  } else if (/improve.*toward|clearer|shorter|look like.*done|\bbetter\b/.test(text)) {
    options = improvementGoals;
  } else if (goal) {
    options = [
      { id: "understand", label: "Understand the topic", answer: "The goal is to help me understand the topic." },
      { id: "draft", label: "Get a usable draft", answer: "The goal is to produce a draft I can use directly." },
      { id: "decide", label: "Make a decision", answer: "The goal is to help me choose between options." },
    ];
  } else {
    options = [{ id: "detail", label: "Provide the requested detail", detailLabel: "Give a specific answer to the question above" }];
  }

  if (audience && goal) {
    options = options.map((option) => ({ ...option, detailLabel: "What should the response achieve for this audience?" }));
  }
  return [...options, custom];
}

export function clarificationDetailLimit(choice: ClarificationChoice): number {
  return MAX_ANSWER_LENGTH - (choice.answer ? choice.answer.length + 1 : 0);
}

export function selectedChoiceIds(draft: ClarificationDraft | undefined): string[] {
  const ids = draft?.choiceIds ?? (draft?.choiceId ? [draft.choiceId] : []);
  // Convert the previous single-choice "Both" draft into the two actual selections.
  return [...new Set(ids.flatMap((id) => id === "both" ? ["repetition", "filler"] : [id]))];
}

function incompatibleWordingChoices(question: string, ids: string[]): boolean {
  return question === SIMPLIFICATION_QUESTIONS[1]
    && ids.includes("small-cuts") && ids.includes("concise-rewrite");
}

export function toggleClarificationChoice(
  question: string, draft: ClarificationDraft | undefined, id: string, promptTypes: string[] = [],
): ClarificationDraft {
  const choices = clarificationChoices(question, promptTypes);
  const current = selectedChoiceIds(draft).filter((value) => choices.some((choice) => choice.id === value));
  let next = current;
  if (choices.some((choice) => choice.id === id)) {
    next = current.includes(id) ? current.filter((value) => value !== id) : [...current, id];
    // These approaches grant different rewriting permission; selecting one replaces the other.
    if (incompatibleWordingChoices(question, next)) {
      next = next.filter((value) => value === id || !["small-cuts", "concise-rewrite"].includes(value));
    }
  }
  return { choiceIds: next, detail: draft?.detail ?? "" };
}

function presetAnswer(question: string, selected: ClarificationChoice[]): string {
  let answers = selected.flatMap((choice) => choice.answer ? [choice.answer] : []);
  if (question === SIMPLIFICATION_QUESTIONS[0]
    && selected.some(({ id }) => id === "repetition") && selected.some(({ id }) => id === "filler")) {
    answers = ["Remove repetition and polite filler; preserve requirements."];
  }
  return [...new Set(answers)].join(" ");
}

export function clarificationDraftDetailLimit(
  question: string, draft: ClarificationDraft | undefined, promptTypes: string[] = [],
): number {
  const ids = selectedChoiceIds(draft);
  const selected = clarificationChoices(question, promptTypes).filter(({ id }) => ids.includes(id));
  const preset = presetAnswer(question, selected);
  return Math.max(0, MAX_ANSWER_LENGTH - (preset ? preset.length + 1 : 0));
}

export function clarificationAnswer(question: string, draft: ClarificationDraft | undefined, promptTypes: string[] = []): string | null {
  if (!draft) return null;
  const ids = selectedChoiceIds(draft);
  const selected = clarificationChoices(question, promptTypes).filter(({ id }) => ids.includes(id));
  if (!ids.length || selected.length !== ids.length || incompatibleWordingChoices(question, ids)) return null;
  const detail = draft.detail.trim();
  const needsDetail = selected.some((choice) => choice.detailLabel);
  const answer = [presetAnswer(question, selected), needsDetail ? detail : ""].filter(Boolean).join(" ");
  if ((needsDetail && !detail) || !answer || answer.length > MAX_ANSWER_LENGTH) return null;
  return answer;
}
