import type { OrchestrationResponse } from "../orchestrator";

export default function AuditSummary({ audit }: { audit: OrchestrationResponse["auditResult"] }) {
  if (!audit) return null;
  const issues = audit.issues;
  return <details className="optimization-audit-summary">
    <summary>Auditor findings{issues ? ` · ${issues.length > 0 ? `${issues.length} flagged` : "no rule-based issues"}` : ""}</summary>
    {audit.severity && <p>Severity: {audit.severity}</p>}
    {typeof audit.token_count === "number" && <p>{audit.token_count.toLocaleString()} tokens reviewed</p>}
    {issues && (issues.length > 0
      ? <ul className="auditor-issue-list">{issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul>
      : <p>No rule-based issues were flagged. The AI Optimizer can still find improvements.</p>)}
  </details>;
}
