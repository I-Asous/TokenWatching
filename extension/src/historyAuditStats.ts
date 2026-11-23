import type { SavedAudit } from "./auditHistory";
import { AUDIT_ISSUE_LABELS, auditIssueCategory, type AuditIssueCategory, type AuditIssueCount } from "./auditIssueStats";
import type { PromptActivity } from "./types";

export type HistoryAuditStats = {
  counts: AuditIssueCount[];
  auditCount: number;
  optimizationAuditCount: number;
  auditOnlyCount: number;
  missingOptimizationCount: number;
  historyEntryCount: number;
};

function hasFindings(issues: unknown): issues is string[] {
  return Array.isArray(issues) && issues.every((issue) => typeof issue === "string" && Boolean(issue.trim()));
}

/** Aggregate the entries currently saved in History, using their History dates. */
export function aggregateHistoryAuditIssues(
  userId: string,
  prompts: readonly PromptActivity[],
  localAudits: readonly SavedAudit[],
  start: number,
  end: number,
): HistoryAuditStats {
  const totals = new Map<AuditIssueCategory, number>();
  const seenPrompts = new Set<number>();
  const seenAudits = new Set<string>();
  let optimizationAuditCount = 0;
  let auditOnlyCount = 0;
  let missingOptimizationCount = 0;

  const inPeriod = (createdAt: string) => {
    const date = Date.parse(createdAt);
    return Number.isFinite(date) && date >= start && date < end;
  };
  const countFindings = (issues: readonly string[]) => {
    const categories = new Set(issues.filter((issue) => issue.trim()).map(auditIssueCategory));
    for (const category of categories) totals.set(category, (totals.get(category) ?? 0) + 1);
  };

  if (userId.trim()) {
    for (const prompt of prompts) {
      // Older API rows omit the owner; their authenticated load scopes them.
      if (prompt.user_id !== undefined && prompt.user_id !== userId) continue;
      if (!Number.isFinite(prompt.org_prompt_id) || seenPrompts.has(prompt.org_prompt_id)
        || !inPeriod(prompt.org_prompt_input_time)) continue;
      seenPrompts.add(prompt.org_prompt_id);
      if (!hasFindings(prompt.audit_issues)) {
        missingOptimizationCount += 1;
        continue;
      }
      optimizationAuditCount += 1;
      countFindings(prompt.audit_issues);
    }
    for (const audit of localAudits) {
      if (audit.ownerId !== userId || !audit.id || seenAudits.has(audit.id) || !inPeriod(audit.createdAt)) continue;
      seenAudits.add(audit.id);
      auditOnlyCount += 1;
      countFindings(audit.result.auditResult.issues);
    }
  }

  const counts = [...totals].map(([id, count]) => ({ id, label: AUDIT_ISSUE_LABELS[id], count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  const auditCount = optimizationAuditCount + auditOnlyCount;
  return { counts, auditCount, optimizationAuditCount, auditOnlyCount, missingOptimizationCount,
    historyEntryCount: auditCount + missingOptimizationCount };
}
