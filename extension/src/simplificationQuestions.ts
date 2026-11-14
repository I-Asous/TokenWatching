import type { OrchestrationResponse } from "./orchestrator";
import { clarificationQuestions, type ClarifyingAnswer } from "./clarification";
import { SIMPLIFICATION_QUESTIONS } from "./cleanupPreferences";

export { SIMPLIFICATION_QUESTIONS, simplificationChoices } from "./cleanupPreferences";

const questionKey = (question: string) => question.normalize("NFKC").toLowerCase()
  .replace(/[^\p{L}\p{N}]+/gu, " ").trim();

function requestText(prompt: string): string {
  return prompt.split(/\b(?:this|the following|provided)\s+(?:source|text|content|code|report|document|passage|excerpt)\s*:|\n\s*(?:(?:source|text|content|code|report|document|passage|excerpt)\s*:|>)/i)[0]!
    .replace(/```[\s\S]*?(?:```|$)|`[^`\n]*`|"[^"\n]*"|“[^”\n]*”|(?<!\w)'[^'\n]*'(?!\w)/g, " ");
}

function hasUnspecifiedTarget(prompt: string): boolean {
  const request = requestText(prompt);
  // A bare pointer in the actual request can be vague even when the pipeline's
  // only findings concern broad words such as "good" or "best".
  return /\b(?:help(?:\s+(?:me|us))?(?:\s+to)?(?:\s+(?:plan|improve|fix))?|plan|improve|fix|simplify|shorten|edit)\s+(?:with\s+)?(?:(?:my|our|this|the)\s+(?:project|task)|this|it)\s*(?=[.!?;,]|$)/i.test(request)
    && !/\b(?:project|task)\s+(?:(?:is|will be)\s+)?(?:about|called|named|involving)\s+\S+/i.test(request);
}

function hasBackground(prompt: string): boolean {
  const request = requestText(prompt);
  // A reason for a requirement ("a happy ending because I like it") is not
  // enough to label it removable background. Look for explicit context or history.
  return /\b(?:for context|background(?: information)?|here(?:'s| is) (?:some )?context)\s*[:,-]/i.test(request)
    || /\b(?:i|we)\s+(?:(?:have|had|have been|had been)\s+(?:working|studying|trying)|spent\s+(?:the\s+)?(?:last|past)|(?:recently|previously)\s+(?:worked|studied|tried|started))\b/i.test(request);
}

export function simplificationQuestions(
  result: OrchestrationResponse,
  prompt = result.originalPrompt ?? "",
  answers: ClarifyingAnswer[] = [],
  skipped: string[] = [],
): string[] {
  if (result.error || result.promptTypes?.includes("injection")) return [];
  if (Array.isArray(result.auditResult?.issues) && result.auditResult.issues.length === 0) return [];
  // Findings and clear unresolved pointers decide whether to ask about safe cuts.
  if (!clarificationQuestions(result, answers, skipped, prompt).length && !hasUnspecifiedTarget(prompt)) return [];
  const handled = new Set([...answers.map(({ question }) => question), ...skipped].map(questionKey));
  return SIMPLIFICATION_QUESTIONS.filter((question, index) =>
    !handled.has(questionKey(question)) && (index !== 2 || hasBackground(prompt)));
}
