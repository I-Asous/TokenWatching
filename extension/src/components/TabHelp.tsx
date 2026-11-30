import { useId } from 'react';

const TIPS = [
  'Choose Week or Month to change Stats. The arrows browse earlier periods. Today’s stats are on Home.',
  'Open Charts and all-time totals for token comparisons, flagged issues, and savings across all saved prompts.',
  'History search matches original prompts, optimized results, and audits. Use Filters to narrow by date or type.',
  'Open an entry to see its result and details. Choose Reoptimize to run the saved prompt in Home.',
  'Choose Delete next to Filters to select entries for deletion.',
  'Audit-only history is stored locally in this browser.',
];

export default function TabHelp() {
  const id = useId();
  return <>
    <button type="button" className="tab-help-button" popoverTarget={id}
      aria-label="Activity help" title="Activity help">?</button>
    <div id={id} popover="auto" className="tab-help-popover" role="dialog" aria-labelledby={`${id}-title`}>
      <div className="tab-help-heading">
        <h2 id={`${id}-title`}>Activity help</h2>
        <button type="button" popoverTarget={id} popoverTargetAction="hide" aria-label="Close help">×</button>
      </div>
      <ul>{TIPS.map((tip) => <li key={tip}>{tip}</li>)}</ul>
    </div>
  </>;
}
