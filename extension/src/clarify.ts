import type { Clarification } from "./orchestrator";

// The prompt cut into plain text and blanks: each question whose words are in the prompt sits on them, in prompt
// order, with those words; the rest follow the prompt. A place outside the prompt, or overlapping an earlier blank,
// is ignored and that question follows the prompt too
export type Segment = { text: string } | { blank: number; words?: string };

export function promptSegments(prompt: string, clarifications: Clarification[]): Segment[] {
  const placed = clarifications
    .map((clarification, index) => ({ index, start: clarification.start, end: clarification.end }))
    .filter((item): item is { index: number; start: number; end: number } =>
      item.start !== null && item.end !== null && item.start >= 0 && item.end <= prompt.length && item.start < item.end)
    .sort((a, b) => a.start - b.start);
  const segments: Segment[] = [];
  const inPrompt = new Set<number>();
  let cursor = 0;
  for (const item of placed) {
    if (item.start < cursor) continue;
    if (item.start > cursor) segments.push({ text: prompt.slice(cursor, item.start) });
    segments.push({ blank: item.index, words: prompt.slice(item.start, item.end) });
    inPrompt.add(item.index);
    cursor = item.end;
  }
  if (cursor < prompt.length) segments.push({ text: prompt.slice(cursor) });
  clarifications.forEach((_, index) => {
    if (inPrompt.has(index)) return;
    segments.push({ text: " " }, { blank: index });
  });
  return segments;
}

// What a question's answer row and its unanswered blank are called: its label, else its place in the list
export function blankLabel(clarification: Clarification, index: number): string {
  return clarification.label.trim() || `question ${index + 1}`;
}

const SHOWN_ANSWER_LENGTH = 28;

// An answer as it reads in the prompt's blank and the answer row: one line, cut short when long (pasted text)
export function shortAnswer(answer: string): string {
  const line = answer.replace(/\s+/g, " ").trim();
  return line.length > SHOWN_ANSWER_LENGTH ? `${line.slice(0, SHOWN_ANSWER_LENGTH - 1)}…` : line;
}

// The reply the agent gets, short like its own (ASD-STE100): one "Label: answer" line per answered question, in
// question order ("Topic: Big-O and complexity"). A question with no label is written out in full, since the agent
// worded it itself and the label alone wouldn't say which question it answers
export function answersReply(clarifications: Clarification[], answers: (string | null)[]): string {
  return clarifications
    .map((clarification, index) => {
      const answer = answers[index]?.trim();
      if (!answer) return "";
      const label = clarification.label.trim();
      return label ? `${label[0]!.toUpperCase()}${label.slice(1)}: ${answer}` : `${clarification.question} ${answer}`;
    })
    .filter(Boolean)
    .join("\n");
}

// The first question after `from` (wrapping round) that has no answer yet, or null when all are answered
export function nextUnanswered(answers: (string | null)[], count: number, from = -1): number | null {
  for (let step = 1; step <= count; step += 1) {
    const index = (from + step + count) % count;
    if (!answers[index]?.trim()) return index;
  }
  return null;
}
