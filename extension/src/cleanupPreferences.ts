import type { ClarificationChoice } from "./clarificationChoices";

// Choices about safely shortening the existing request, without specifying
// additional work for the eventual LLM response.
export const SIMPLIFICATION_QUESTIONS = [
  "What can we remove?",
  "How much can we change the wording?",
  "Is this background information necessary?",
] as const;

const choices: Record<string, ClarificationChoice[]> = {
  [SIMPLIFICATION_QUESTIONS[0]]: [
    { id: "repetition", label: "Repeated requests", answer: "Remove repeated requests; preserve requirements." },
    { id: "filler", label: "Politeness and filler", answer: "Remove politeness and filler; preserve requirements." },
  ],
  [SIMPLIFICATION_QUESTIONS[1]]: [
    { id: "small-cuts", label: "Make small cuts", answer: "Only delete redundant wording; preserve meaning." },
    { id: "concise-rewrite", label: "Rewrite sentences more concisely", description: "Keep the same meaning", answer: "Rewrite concisely; preserve meaning and requirements." },
  ],
  [SIMPLIFICATION_QUESTIONS[2]]: [
    { id: "essential-context", label: "Keep essential context", answer: "Keep essential background and requirements." },
    { id: "optional-example", label: "Shorten optional examples", answer: "Shorten optional examples; preserve meaning and requirements." },
    { id: "unnecessary-detail", label: "Remove unnecessary detail", answer: "Remove background unrelated to the request; preserve requirements." },
  ],
};

export function simplificationChoices(question: string): ClarificationChoice[] | null {
  return Object.hasOwn(choices, question) ? [...choices[question]!] : null;
}
