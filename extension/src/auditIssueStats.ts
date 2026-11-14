export const AUDIT_ISSUE_LABELS = {
  politeness: "Politeness & filler",
  wordiness: "Wordiness",
  repetition: "Repeated instructions",
  complexity: "Complex wording",
  adverbs: "Excess adverbs",
  whitespace: "Extra whitespace",
  other: "Other flagged issues",
} as const;

export type AuditIssueCategory = keyof typeof AUDIT_ISSUE_LABELS;

export const AUDIT_ISSUE_DEFINITIONS = {
  politeness: "Repeated courtesies or filler phrases that add length without changing your request.",
  wordiness: "Using more words than needed to express the same request.",
  repetition: "Repeating an instruction that is already clear elsewhere in the prompt.",
  complexity: "Complicated words or sentence structures that could express the same meaning more simply.",
  adverbs: "Extra words like 'very' or 'really' that add little meaning to your request.",
  whitespace: "Unnecessary spaces or blank lines that make the prompt longer.",
  other: "Additional issues flagged by the auditor that do not fit the categories above.",
} as const satisfies Record<AuditIssueCategory, string>;

export function auditIssueDefinition(id: string): string {
  return Object.prototype.hasOwnProperty.call(AUDIT_ISSUE_DEFINITIONS, id)
    ? AUDIT_ISSUE_DEFINITIONS[id as AuditIssueCategory]
    : AUDIT_ISSUE_DEFINITIONS.other;
}

export type AuditIssueCount = { id: AuditIssueCategory; label: string; count: number };

export function auditIssueCategory(issue: string): AuditIssueCategory {
  const text = issue.trim().toLowerCase().replace(/\s+/g, " ");
  if (/^about \d+ of \d+ tokens are politeness|^(?:politeness|hedging|filler)\b/.test(text)) return "politeness";
  if (/^about \d+ tokens are wordy phrases|^high token to word ratio|^long sentences|^(?:wordiness|verbosity|wordy|overly verbose|over verbose)\b/.test(text)) return "wordiness";
  if (/^\d+ sentences each ask for the same length|^\d+ sentence\(s\) repeat|^(?:repeated|repetitive|duplicate|repetition)\b/.test(text)) return "repetition";
  if (/^dense,? complex wording|^(?:complex|dense) wording/.test(text)) return "complexity";
  if (/^lots of adverbs|^(?:excess|excessive) adverbs/.test(text)) return "adverbs";
  if (/^unnecessary blank lines|^(?:extra|unnecessary) whitespace|^whitespace/.test(text)) return "whitespace";
  return "other";
}

