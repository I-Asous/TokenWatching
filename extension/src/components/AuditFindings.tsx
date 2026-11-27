import type { AuditResponse } from "../audit";
import { MAX_SAVED_AUDITS } from "../auditHistory";

type AuditFindingsProps = {
  result: AuditResponse;
};

export default function AuditFindings({ result }: AuditFindingsProps) {
  const audit = result.auditResult;

  return <div className="audit-findings">
    <dl className="audit-metrics">
      <div><dt>Severity</dt><dd>{audit.severity}</dd></div>
      <div><dt>Tokens</dt><dd>{audit.token_count.toLocaleString()}</dd></div>
    </dl>
    {result.promptTypes.length > 0 && <p className="audit-prompt-types">Prompt type: {result.promptTypes.join(", ")}</p>}
    <h4>Flagged issues</h4>
    {audit.issues.length > 0
      ? <ul className="auditor-issue-list">{audit.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul>
      : <p>No issues flagged by the Auditor.</p>}
    <p className="audit-only-caption">Audit only. Your prompt has not been changed.</p>
    <p className="audit-only-caption">Audit history is stored locally in this browser (latest {MAX_SAVED_AUDITS} audits).</p>
  </div>;
}
