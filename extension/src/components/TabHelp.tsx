import { useId } from 'react';
import type { Tab } from './Navbar';

const HELP: Record<Exclude<Tab, 'settings'>, { title: string; description: string; tips: string[] }> = {
  prompt: {
    title: 'How Optimize works',
    description: 'Shorten your prompt while keeping its meaning and requirements.',
    tips: [
      'Enter a prompt or use Pull from chat, then select Optimize.',
      'The Auditor flags issues, the Optimizer rewrites the prompt, and the Validator checks that its meaning is preserved.',
      'If the pipeline asks clarification questions, answer them or skip them to keep your current result.',
      'Choose Audit only to see findings without rewriting. Open Pipeline trace to follow progress, or View details to inspect a result.',
    ],
  },
  stats: {
    title: 'How Stats works',
    description: 'Track your prompt activity and how much text optimization has reduced.',
    tips: [
      'Choose Today, Week, or Month to change the period. Use Previous and Next to browse earlier weeks or months.',
      'The token chart compares original and optimized prompts. All-Time Reduction covers all saved optimization history.',
      'The audit chart shows the most commonly flagged issues from available audit and optimization findings in the selected period.',
    ],
  },
  history: {
    title: 'How History works',
    description: 'Review saved optimized prompts and audits.',
    tips: [
      'Use the filters to narrow entries by date or by audit versus optimization.',
      'Open an entry to read the original prompt, its result, and the available findings. Use View details for a closer look.',
      'Copy the prompt you want to reuse, rerun an optimization, or delete an individual entry from its actions.',
      'Audit-only history is stored locally in this browser.',
    ],
  },
};

export default function TabHelp({ tab }: { tab: Exclude<Tab, 'settings'> }) {
  const id = useId();
  const help = HELP[tab];
  return <>
    <button type="button" className="tab-help-button" popoverTarget={id}
      aria-label={help.title} title={help.title}>?</button>
    <div id={id} popover="auto" className="tab-help-popover" role="dialog" aria-labelledby={`${id}-title`}>
      <div className="tab-help-heading">
        <h2 id={`${id}-title`}>{help.title}</h2>
        <button type="button" popoverTarget={id} popoverTargetAction="hide" aria-label="Close help">×</button>
      </div>
      <p>{help.description}</p>
      <ul>{help.tips.map((tip) => <li key={tip}>{tip}</li>)}</ul>
    </div>
  </>;
}
