import { useId } from "react";
import { auditIssueDefinition } from "../auditIssueStats";

type AuditIssueChartProps = {
  counts: Array<{ id: string; label: string; count: number }>;
  auditCount: number;
  optimizationAuditCount?: number;
  auditOnlyCount?: number;
  missingOptimizationCount?: number;
  historyEntryCount?: number;
  periodLabel: string;
  compact?: boolean;
  loading: boolean;
  error: string;
};

export default function AuditIssueChart({
  counts,
  auditCount,
  missingOptimizationCount = 0,
  periodLabel,
  compact = false,
  loading,
  error,
}: AuditIssueChartProps) {
  const headingId = useId();
  const summaryId = useId();
  const flaggedCounts = counts
    .filter(({ count }) => count > 0)
    .sort((a, b) => b.count - a.count);
  const topIssue = flaggedCounts[0];
  const auditedEntries = Math.max(auditCount, topIssue?.count ?? 0);
  const auditedCount = auditedEntries.toLocaleString();
  const entryLabel = `${auditedCount} audited ${auditedEntries === 1 ? "entry" : "entries"}`;
  const headingDetail = compact
    ? entryLabel
    : auditedEntries > 0 ? `${periodLabel} · ${entryLabel}` : periodLabel;
  const summaryIssue = compact ? undefined : topIssue;

  return (
    <section
      className="audit-issue-chart"
      aria-labelledby={headingId}
      aria-describedby={summaryIssue ? summaryId : undefined}
      aria-busy={loading}
    >
      <div className="audit-issue-chart-heading">
        {compact ? <h3 id={headingId}>Flagged issues</h3> : <h4 id={headingId}>Most Flagged Issues</h4>}
        <span className="audit-issue-chart-period">{headingDetail}</span>
      </div>

      {summaryIssue && (
        <p className="audit-issue-chart-summary" id={summaryId}>
          Most common: <strong>{summaryIssue.label}</strong>. Select an issue to see what it means.
        </p>
      )}

      {loading && (
        <p className="audit-issue-chart-status" role="status">Loading audit history…</p>
      )}
      {error && (
        <p className="audit-issue-chart-error" role="alert">
          {error}{auditedEntries > 0 ? " Showing available audit data." : ""}
        </p>
      )}

      {flaggedCounts.length > 0 ? (
        <ul className="audit-issue-chart-list" aria-label="Audit issues by number of entries flagged">
          {flaggedCounts.map(({ id, label, count }) => (
            <li key={id}>
              <details className="audit-issue-chart-item">
                <summary className="audit-issue-chart-row">
                  <span className="audit-issue-chart-label">{label}</span>
                  <span className="audit-issue-chart-count">
                    <strong>{count.toLocaleString()}</strong> of {auditedCount}
                    <span className="audit-issue-chart-sr-only">
                      {auditedEntries === 1 ? " audited entry" : " audited entries"} flagged
                    </span>
                  </span>
                </summary>
                <p className="audit-issue-chart-definition">{auditIssueDefinition(id)}</p>
              </details>
              <div className="audit-issue-chart-track" aria-hidden="true">
                <span
                  className="audit-issue-chart-bar"
                  style={{ width: `${(count / auditedEntries) * 100}%` }}
                />
              </div>
            </li>
          ))}
        </ul>
      ) : !loading && !error ? (
        <p className="audit-issue-chart-empty">
          {auditCount === 0
            ? missingOptimizationCount > 0 ? "Saved optimization flags are unavailable for this period." : "No saved History entries for this period yet."
            : missingOptimizationCount > 0 ? "No issues flagged in the available audit findings." : "No issues flagged in these saved History entries."}
        </p>
      ) : null}

    </section>
  );
}
