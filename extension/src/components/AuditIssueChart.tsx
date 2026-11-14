import { useEffect, useId, useState } from "react";
import { auditIssueDefinition } from "../auditIssueStats";

function AuditIssueLabel({ label, definition }: { label: string; definition: string }) {
  const tooltipId = useId();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    function dismiss(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    window.addEventListener("keydown", dismiss);
    return () => window.removeEventListener("keydown", dismiss);
  }, [open]);

  return (
    <span className="audit-issue-chart-term"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={(event) => {
        if (!event.currentTarget.contains(document.activeElement)) setOpen(false);
      }}>
      <button type="button" className="audit-issue-chart-label"
        aria-describedby={tooltipId}
        onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}>
        {label}
      </button>
      <span className="audit-issue-chart-tooltip" id={tooltipId} role="tooltip" hidden={!open}>
        {definition}
      </span>
    </span>
  );
}

type AuditIssueChartProps = {
  counts: Array<{ id: string; label: string; count: number }>;
  auditCount: number;
  optimizationAuditCount?: number;
  auditOnlyCount?: number;
  missingOptimizationCount?: number;
  historyEntryCount?: number;
  periodLabel: string;
  loading: boolean;
  error: string;
};

export default function AuditIssueChart({
  counts,
  auditCount,
  missingOptimizationCount = 0,
  periodLabel,
  loading,
  error,
}: AuditIssueChartProps) {
  const headingId = useId();
  const summaryId = useId();
  const definitionId = useId();
  const flaggedCounts = counts
    .filter(({ count }) => count > 0)
    .sort((a, b) => b.count - a.count);
  const topIssue = flaggedCounts[0];
  const maximumCount = Math.max(1, ...flaggedCounts.map(({ count }) => count));
  const hasAuditData = auditCount > 0 || flaggedCounts.length > 0;

  return (
    <section
      className="audit-issue-chart"
      aria-labelledby={headingId}
      aria-describedby={topIssue ? `${summaryId} ${definitionId}` : undefined}
      aria-busy={loading}
    >
      <div className="audit-issue-chart-heading">
        <h4 id={headingId}>Most Flagged Issues</h4>
        <span className="audit-issue-chart-period">{periodLabel}</span>
      </div>

      {topIssue && (
        <>
          <p className="audit-issue-chart-summary" id={summaryId}>
            Your most common source of unnecessary tokens: <strong>{topIssue.label}</strong>.
          </p>
          <p className="audit-issue-chart-definition" id={definitionId}>
            {auditIssueDefinition(topIssue.id)}
          </p>
        </>
      )}

      {loading && (
        <p className="audit-issue-chart-status" role="status">Loading audit history…</p>
      )}
      {error && (
        <p className="audit-issue-chart-error" role="alert">
          {error}{hasAuditData ? " Showing available audit data." : ""}
        </p>
      )}

      {flaggedCounts.length > 0 ? (
        <ul className="audit-issue-chart-list" aria-label="History entries flagging each issue">
          {flaggedCounts.map(({ id, label, count }) => (
            <li key={id}>
              <div className="audit-issue-chart-row">
                <AuditIssueLabel label={label} definition={auditIssueDefinition(id)} />
                <strong className="audit-issue-chart-count">
                  {count.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                  <span className="audit-issue-chart-sr-only">
                    {count === 1 ? " saved entry" : " saved entries"}
                  </span>
                </strong>
              </div>
              <div className="audit-issue-chart-track" aria-hidden="true">
                <span
                  className="audit-issue-chart-bar"
                  style={{ width: `${(count / maximumCount) * 100}%` }}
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
