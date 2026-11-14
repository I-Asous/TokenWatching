import type { OrchestrationRequest, OrchestrationResponse } from "./orchestrator";
import { SIMPLIFICATION_QUESTIONS } from "./cleanupPreferences";
import { questionNeedsAnswer } from "./clarificationRelevance";

export type ClarifyingAnswer = { question: string; answer: string };
export const MAX_PROMPT_LENGTH = 20_000;
export const MAX_ANSWER_LENGTH = 2_000;
export const MAX_CLARIFICATION_ROUNDS = 1;
export const IMPROVEMENT_QUESTION = "What should improve most?";

function questionText(question: string): string {
  const text = question.normalize("NFKC").replace(/[“”]/g, '"').replace(/[‘’]/g, "'").replace(/\s+/g, " ").trim();
  // These generated questions ask for the same overall improvement preference.
  // Keep questions about specific criteria (speed, cost, etc.) separate.
  if (/^what would ["']?(?:good|best|better|great|nice|excellent|perfect)["']? look like when (?:it's|it is) done[?!.]*$/i.test(text)
    || /^improve it toward what: shorter, clearer, more formal, faster, or something else[?!.]*$/i.test(text)) {
    return IMPROVEMENT_QUESTION;
  }
  return question.trim();
}

const questionKey = (question: string) => questionText(question).normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();

function asksForAnswerSpecification(question: string): boolean {
  const text = questionKey(question);
  // Simplification can preserve these preferences as written. Asking the user
  // to fill them in would design the LLM's answer rather than clarify the prompt.
  return text === questionKey(IMPROVEMENT_QUESTION)
    || /^(?:how long|how many (?:words|sentences|paragraphs)|how much is)\b/.test(text)
    || /\b(?:audience|output format|response format)\b/.test(text)
    || /^who\b.*\bfor$/.test(text)
    || /^(?:what|which) format\b/.test(text)
    || /^what would .+ look like when it(?: s| is) done$/.test(text)
    || /^what should they be judged on\b/.test(text);
}

export function clarificationQuestions(
  result: OrchestrationResponse,
  answers: ClarifyingAnswer[] = [],
  skipped: string[] = [],
  prompt = result.originalPrompt ?? "",
): string[] {
  if (result.error) return [];
  const questions = result.needsClarification && result.questions?.length
    ? result.questions : result.vagueness?.questions;
  if (!Array.isArray(questions)) return [];
  const answered = new Set(answers.map(({ question }) => questionKey(question)));
  const ignored = new Set(skipped.map(questionKey));
  const seen = new Set<string>();
  return questions.flatMap((question) => {
    if (typeof question !== "string" || !question.trim()) return [];
    const label = questionText(question);
    if (asksForAnswerSpecification(label) || !questionNeedsAnswer(label, prompt)) return [];
    const key = questionKey(label);
    if (seen.has(key) || ignored.has(key) || answered.has(key)) return [];
    seen.add(key);
    return [label];
  });
}

export function nextClarificationResult(
  results: Array<OrchestrationResponse | null>, answers: ClarifyingAnswer[], skipped: string[], rounds: number,
): OrchestrationResponse | null {
  if (rounds >= MAX_CLARIFICATION_ROUNDS) return null;
  return results.find((result) => result && clarificationQuestions(result, answers, skipped).length > 0) ?? null;
}

// Reject old context wrappers if a server returns them as prompt content.
export function acceptsClarificationResult(currentPrompt: string, result: OrchestrationResponse, answers: ClarifyingAnswer[] = []): boolean {
  return !result.error && !result.needsClarification && result.wasOptimized
    && Boolean(result.finalPrompt.trim())
    && result.finalPrompt.trim().length <= currentPrompt.trim().length
    && !/Clarification context\s*\(|Cleanup preferences\s*:|Additional details from the user\s*:/i.test(result.finalPrompt)
    && !answers.some(({ question, answer }) => SIMPLIFICATION_QUESTIONS.some((item) => item === question)
      && result.finalPrompt.includes(answer) && !currentPrompt.includes(answer));
}

export function mergeClarifications(previous: ClarifyingAnswer[], updates: ClarifyingAnswer[], skipped: string[] = []): ClarifyingAnswer[] {
  const ignored = new Set(skipped.map(questionKey));
  const answers = new Map(previous.filter(({ question }) => !ignored.has(questionKey(question)))
    .map(({ question, answer }) => [questionKey(question), { question: questionText(question), answer }]));
  for (const update of updates) {
    const question = questionText(update.question);
    const answer = update.answer.trim();
    if (ignored.has(questionKey(question))) continue;
    if (!question || !answer) throw new Error("Answer each clarification question before continuing.");
    if (answer.length > MAX_ANSWER_LENGTH) throw new Error(`Each answer must be ${MAX_ANSWER_LENGTH.toLocaleString()} characters or fewer.`);
    answers.set(questionKey(question), { question, answer });
  }
  return [...answers.values()];
}

export function clarificationRequest(prompt: string, target: string, answers: ClarifyingAnswer[]): OrchestrationRequest {
  if (!prompt.trim()) throw new Error("Enter a prompt first.");
  if (prompt.length > MAX_PROMPT_LENGTH) {
    throw new Error(`Your prompt must be ${MAX_PROMPT_LENGTH.toLocaleString()} characters or fewer.`);
  }
  const checked = mergeClarifications([], answers);
  if (checked.length > 10) throw new Error("Answer no more than 10 questions at a time.");
  if (checked.some(({ question }) => question.length > 500)) throw new Error("Each question must be 500 characters or fewer.");
  // Preferences are metadata, never extra instructions appended to saved prompt text.
  return { prompt, target, optimizeFurther: true, answers: checked };
}
