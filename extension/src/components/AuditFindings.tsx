import type { AuditResponse } from "../audit";
import { MAX_SAVED_AUDITS } from "../auditHistory";
import { usePreferences } from "../hooks/usePreferences";
import { formatUsd, inputTokenCost, inputTokenRate } from "../pricing";

type AuditFindingsProps = {
  result: AuditResponse;
  target: string;
};

export default function AuditFindings({ result, target }: AuditFindingsProps) {
  const preferences = usePreferences();
  const audit = result.auditResult;
  const rate = preferences ? inputTokenRate(preferences.inputTokenPrices, target) : null;
  const cost = inputTokenCost(audit.token_count, rate);

  return <div className="audit-findings">
    <dl className="audit-metrics">
      <div><dt>Severity</dt><dd>{audit.severity}</dd></div>
      <div><dt>Tokens</dt><dd>{audit.token_count.toLocaleString()}</dd></div>
      {cost !== null && <div><dt>Estimated input cost</dt><dd>{formatUsd(cost)}</dd></div>}
    </dl>
    {result.promptTypes.length > 0 && <p className="audit-prompt-types">Prompt type: {result.promptTypes.join(", ")}</p>}
    <h4>Flagged issues</h4>
    {audit.issues.length > 0
      ? <ul className="auditor-issue-list">{audit.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul>
      : <p>No issues flagged by the Auditor.</p>}
    <p className="audit-only-caption">Audit only. Your prompt has not been changed.</p>
    <p className="audit-only-caption">Audit history is stored locally in this browser (latest {MAX_SAVED_AUDITS} audits).</p>
    {cost !== null && <small>Estimate for sending this prompt, using your current input-token rate.</small>}
  </div>;
}
