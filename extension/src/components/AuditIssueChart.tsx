import { useEffect, useId, useRef, useState } from "react";
import { auditIssueDefinition } from "../auditIssueStats";

function AuditIssueLabel({ rank, label, count, definition, top }: { rank: number; label: string; count: number; definition: string; top: boolean }) {
  const tooltipId = useId();
  const button = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState({ left: 0, top: 0 });

  function toggle() {
    const box = button.current!.getBoundingClientRect();
    setPosition({ left: Math.max(8, Math.min(box.left, window.innerWidth - 268)), top: box.bottom + 4 });
    setOpen((value) => !value);
  }

  useEffect(() => {
    if (!open) return;
    function dismiss(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    window.addEventListener("keydown", dismiss);
    return () => window.removeEventListener("keydown", dismiss);
  }, [open]);

  return (
    <span>
      <button type="button" ref={button} className={top ? "audit-issue-chart-tag audit-issue-chart-tag-top" : "audit-issue-chart-tag"}
        aria-describedby={tooltipId} aria-expanded={open}
        onBlur={() => setOpen(false)}
        onClick={toggle}>
        <span>[{String(rank).padStart(2, "0")}] {label}</span>
        <span>
          {count.toLocaleString(undefined, { maximumFractionDigits: 0 })}
          <span className="audit-issue-chart-sr-only">
            {count === 1 ? " saved entry" : " saved entries"}
          </span>
        </span>
      </button>
      <span className="audit-issue-chart-tooltip" id={tooltipId} role="tooltip" hidden={!open} style={position}>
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
  loading: boolean;
  error: string;
};

export default function AuditIssueChart({
  counts,
  auditCount,
  missingOptimizationCount = 0,
  loading,
  error,
}: AuditIssueChartProps) {
  const headingId = useId();
  const [slow, setSlow] = useState(false);

  useEffect(() => {
    if (!loading) return;
    const timer = setTimeout(() => setSlow(true), 800);
    return () => {
      clearTimeout(timer);
      setSlow(false);
    };
  }, [loading]);

  const flaggedCounts = counts
    .filter(({ count }) => count > 0)
    .sort((a, b) => b.count - a.count);
  const hasAuditData = auditCount > 0 || flaggedCounts.length > 0;

  return (
    <section
      className="audit-issue-chart"
      aria-labelledby={headingId}
      aria-busy={loading}
    >
      <div className="audit-issue-chart-heading">
        <h4 id={headingId}>Most flagged issues</h4>
        {flaggedCounts.length > 0 && <span>({String(flaggedCounts.length).padStart(2, "0")}) →</span>}
      </div>

      {slow && (
        <p className="audit-issue-chart-status" role="status">Loading audit history…</p>
      )}
      {error && (
        <p className="audit-issue-chart-error" role="alert">
          {error}{hasAuditData ? " Showing available audit data." : ""}
        </p>
      )}

      {flaggedCounts.length > 0 ? (
        <ul className="audit-issue-chart-tags" aria-label="History entries flagging each issue">
          {flaggedCounts.map(({ id, label, count }, index) => (
            <li key={id}>
              <AuditIssueLabel rank={index + 1} label={label} count={count} definition={auditIssueDefinition(id)} top={index === 0} />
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
