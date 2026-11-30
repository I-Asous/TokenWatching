import type { PromptActivity } from "../types";

const numberFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

export default function StatsPeriodMetrics({ records, periodName }: { records: readonly PromptActivity[]; periodName: string }) {
  const tokensSaved = records.reduce((sum, item) => sum + (item.tokens_saved ?? 0), 0);
  const originalTokens = records.reduce((sum, item) => sum + (item.org_prompt_tokens ?? 0), 0);
  const reduction = originalTokens > 0 ? (tokensSaved / originalTokens) * 100 : 0;
  const optimized = records.filter((item) => (item.tokens_saved ?? 0) > 0).length;

  return <div className="stats-period-metrics">
    <section className="stats-metric" aria-label={`${periodName} prompt count`}>
      <h5>Prompts</h5>
      <strong className="stats-metric-value">{numberFormat.format(records.length)}</strong>
      <p className="stats-metric-context">
        <span><strong>{numberFormat.format(optimized)}</strong> optimized</span>{" "}
        <span><strong>{numberFormat.format(records.length - optimized)}</strong> original kept</span>
      </p>
    </section>
    <section className="stats-metric" aria-label={`Token reduction ${periodName.toLowerCase()}`}>
      <h5>Token reduction</h5>
      <strong className="stats-metric-value">{reduction.toFixed(1)}%</strong>
      <p className="stats-metric-context">
        <span><strong>{numberFormat.format(tokensSaved)}</strong> {Math.abs(tokensSaved) === 1 ? "token" : "tokens"} saved</span>
      </p>
    </section>
  </div>;
}
