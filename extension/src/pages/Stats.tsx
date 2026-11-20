import { useEffect, useState } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi } from "../api";
import type { PromptActivity } from "../types";
import { usePreferences } from "../hooks/usePreferences";
import { formatUsd, inputTokenCost, inputTokenRate } from "../pricing";
import AuditIssueChart from "../components/AuditIssueChart";
import { useAuditIssueStats } from "../hooks/useAuditIssueStats";

type StatsRange = "today" | "week" | "month";
type SavedHistory = { userId: string; records: PromptActivity[]; loading: boolean; error: string };

type ChartBucket = {
  key: string;
  label: string;
  sublabel?: string | undefined;
  isCurrent: boolean;
  isUpcoming: boolean;
  original: number;
  optimized: number;
};

const PLOT_HEIGHT = 150;

function formatTokens(value: number): string {
  return value.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatDiff(value: number): string {
  return value > 0 ? `\u2212${formatTokens(value)}` : `+${formatTokens(-value)}`;
}

function dateKey(value: string | Date): string {
  const date = typeof value === "string" ? new Date(value) : value;
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function thisMonth(): string {
  return dateKey(new Date()).slice(0, 7);
}

export default function Stats() {
  const { userId } = useAuth();
  const api = useApi();
  const preferences = usePreferences();
  const [history, setHistory] = useState<SavedHistory | null>(null);
  const [selectedMonth, setSelectedMonth] = useState(thisMonth);
  const [selectedRange, setSelectedRange] = useState<StatsRange>("week");
  const currentHistory = userId && history?.userId === userId ? history : null;
  const records = currentHistory?.records ?? [];
  const isLoading = Boolean(userId) && (!currentHistory || currentHistory.loading);
  const loadError = currentHistory?.error ?? "";

  useEffect(() => {
    if (!userId) { setHistory(null); return; }
    const ownerId = userId;
    let active = true;
    let version = 0;
    async function refreshHistory() {
      const request = ++version;
      setHistory((current) => ({ userId: ownerId, records: current?.userId === ownerId ? current.records : [], loading: true, error: "" }));
      try {
        const data: PromptActivity[] = await api("/prompt-w-optimized");
        if (active && request === version) setHistory({ userId: ownerId,
          records: data.filter((record) => record.user_id === undefined || record.user_id === ownerId), loading: false, error: "" });
      } catch (error: unknown) {
        if (active && request === version) setHistory({ userId: ownerId, records: [], loading: false,
          error: error instanceof Error ? error.message : "Could not load stats." });
      }
    }
    void refreshHistory();
    window.addEventListener("prompt-history-updated", refreshHistory);

    return () => {
      active = false;
      window.removeEventListener("prompt-history-updated", refreshHistory);
    };
  }, [api, userId]);

  const today = dateKey(new Date());
  const todayRecords = records.filter((record) => dateKey(record.org_prompt_input_time) === today);
  const monthRecords = records.filter((record) => dateKey(record.org_prompt_input_time).slice(0, 7) === selectedMonth);
  const sumSaved = (items: PromptActivity[]) => items.reduce((sum, item) => sum + (item.tokens_saved ?? 0), 0);
  const weekStart = new Date();
  weekStart.setHours(0, 0, 0, 0);
  weekStart.setDate(weekStart.getDate() - weekStart.getDay());
  const weekStartKey = dateKey(weekStart);
  const weekEnd = new Date(weekStart);
  weekEnd.setDate(weekEnd.getDate() + 7);
  const weekEndKey = dateKey(weekEnd);
  const weekRecords = records.filter((record) => {
    const key = dateKey(record.org_prompt_input_time);
    return key >= weekStartKey && key < weekEndKey;
  });
  const periodRecords = selectedRange === "today"
    ? todayRecords
    : selectedRange === "week"
      ? weekRecords
      : monthRecords;
  const periodName = selectedRange === "today"
    ? "Today"
    : selectedRange === "week"
      ? "This Week"
      : new Date(Number(selectedMonth.slice(0, 4)), Number(selectedMonth.slice(5, 7)) - 1, 1)
          .toLocaleString(undefined, { month: "long", year: "numeric" });
  const periodTokensSaved = sumSaved(periodRecords);
  const savingsFor = (items: PromptActivity[]) => preferences ? items.flatMap((record) => {
    const cost = inputTokenCost(record.tokens_saved, inputTokenRate(preferences.inputTokenPrices, record.target));
    return cost === null ? [] : [cost];
  }) : [];
  const pricedSavings = savingsFor(periodRecords);
  const overallPricedSavings = savingsFor(records);
  const estimatedSavings = pricedSavings.reduce((sum, cost) => sum + cost, 0);
  const overallEstimatedSavings = overallPricedSavings.reduce((sum, cost) => sum + cost, 0);
  const periodOriginalTokens = periodRecords.reduce((sum, item) => sum + (item.org_prompt_tokens ?? 0), 0);
  const periodReductionPercent = periodOriginalTokens > 0 ? (periodTokensSaved / periodOriginalTokens) * 100 : 0;
  const totalTokensSaved = sumSaved(records);
  const totalOriginalTokens = records.reduce((sum, item) => sum + (item.org_prompt_tokens ?? 0), 0);
  const overallReductionPercent = totalOriginalTokens > 0
    ? (totalTokensSaved / totalOriginalTokens) * 100
    : 0;
  const promptsWithTokensSaved = periodRecords.filter((record) => (record.tokens_saved ?? 0) > 0).length;
  const promptsWithoutTokensSaved = periodRecords.length - promptsWithTokensSaved;

  const [year = new Date().getFullYear(), month = new Date().getMonth() + 1] = selectedMonth.split("-").map(Number);
  const auditPeriodStart = selectedRange === "today" ? new Date(new Date().setHours(0, 0, 0, 0))
    : selectedRange === "week" ? weekStart : new Date(year, month - 1, 1);
  const auditPeriodEnd = selectedRange === "today" ? new Date(auditPeriodStart.getFullYear(), auditPeriodStart.getMonth(), auditPeriodStart.getDate() + 1)
    : selectedRange === "week" ? weekEnd : new Date(year, month, 1);
  const auditStats = useAuditIssueStats(records, auditPeriodStart.getTime(), auditPeriodEnd.getTime());
  const daysInMonth = new Date(year, month, 0).getDate();
  const isCurrentMonth = selectedMonth === thisMonth();
  const todayDate = new Date().getDate();
  const sumOriginal = (items: PromptActivity[]) =>
    items.reduce((sum, record) => sum + (record.org_prompt_tokens ?? 0), 0);
  const sumOptimized = (items: PromptActivity[]) =>
    items.reduce((sum, record) => sum + (record.optimized_prompt_tokens ?? record.org_prompt_tokens ?? 0), 0);

  const chartBuckets: ChartBucket[] = selectedRange === "week"
    ? Array.from({ length: 7 }, (_, index) => {
        const day = new Date(weekStart);
        day.setDate(day.getDate() + index);
        const key = dateKey(day);
        const dayRecords = weekRecords.filter((record) => dateKey(record.org_prompt_input_time) === key);
        return {
          key,
          label: day.toLocaleDateString(undefined, { weekday: "short", day: "numeric" }),
          sublabel: key === today ? "Today" : undefined,
          isCurrent: key === today,
          isUpcoming: key > today,
          original: sumOriginal(dayRecords),
          optimized: sumOptimized(dayRecords),
        };
      })
    : Array.from({ length: Math.ceil(daysInMonth / 7) }, (_, index) => {
        const startDay = index * 7 + 1;
        const endDay = Math.min(startDay + 6, daysInMonth);
        const bucketRecords = monthRecords.filter((record) => {
          const day = new Date(record.org_prompt_input_time).getDate();
          return day >= startDay && day <= endDay;
        });
        const isCurrent = isCurrentMonth && todayDate >= startDay && todayDate <= endDay;
        return {
          key: `${selectedMonth}-${startDay}`,
          label: `${startDay}\u2013${endDay}`,
          sublabel: isCurrent ? "Now" : undefined,
          isCurrent,
          isUpcoming: isCurrentMonth && startDay > todayDate,
          original: sumOriginal(bucketRecords),
          optimized: sumOptimized(bucketRecords),
        };
      });
  const chartOriginalTotal = chartBuckets.reduce((sum, bucket) => sum + bucket.original, 0);
  const chartOptimizedTotal = chartBuckets.reduce((sum, bucket) => sum + bucket.optimized, 0);
  const chartSaved = chartOriginalTotal - chartOptimizedTotal;
  const chartSavedPercent = chartOriginalTotal > 0 ? Math.round((chartSaved / chartOriginalTotal) * 100) : 0;
  const chartMax = Math.max(1, ...chartBuckets.map((bucket) => Math.max(bucket.original, bucket.optimized)));
  const barHeight = (value: number) => (value > 0 ? Math.max(3, Math.round((value / chartMax) * PLOT_HEIGHT)) : 0);
  const chartEyebrow = selectedRange === "week" ? "Saved this week" : `Saved in ${periodName}`;

  return (
    <div className="Board1 stats-page">
      <h4 className="activity-section-title">Prompt Activity</h4>
      <div className="stats-range-tabs" role="group" aria-label="Choose stats time period">
        {(["today", "week", "month"] as const).map((range) => (
          <button
            key={range}
            type="button"
            aria-pressed={selectedRange === range}
            className={selectedRange === range ? "stats-range-tab active" : "stats-range-tab"}
            onClick={() => setSelectedRange(range)}
          >
            {range === "today" ? "Today" : range === "week" ? "Week" : "Month"}
          </button>
        ))}
      </div>
      <div className="activity-grid">
        <section className="activity-card" aria-label={`${periodName} prompt count`}>
          <h5>{`${periodName} Prompts`}</h5>
          <strong className="activity-total">{periodRecords.length}</strong>
          <span className="activity-caption">prompts</span>
        </section>
        <section className="activity-card activity-card-saved" aria-label={`Tokens saved ${periodName.toLowerCase()}`}>
          <h5>Tokens Saved</h5>
          <strong className="activity-total">{periodTokensSaved}</strong>
          <span className="activity-caption">tokens</span>
        </section>
        <section className="activity-card" aria-label={`Token reduction ${periodName.toLowerCase()}`}>
          <h5>Reduction</h5>
          <strong className="activity-total">{periodReductionPercent.toFixed(1)}%</strong>
          <span className="activity-caption">of original tokens</span>
        </section>
        {pricedSavings.length > 0 && <section className="activity-card activity-card-cost" aria-label={`Estimated input-token cost saved ${periodName.toLowerCase()}`}>
          <h5>Estimated Cost Saved</h5>
          <strong className="activity-total">{formatUsd(estimatedSavings)}</strong>
          <span className="activity-caption">{pricedSavings.length} of {periodRecords.length} prompts · current input-token rates</span>
        </section>}
        <section className="activity-card activity-card-overall" aria-label="All-time token reduction across all prompts">
          <h5>All-Time Reduction</h5>
          <strong className="activity-total">{overallReductionPercent.toFixed(1)}%</strong>
          <span className="activity-caption">
            {totalTokensSaved.toLocaleString()} of {totalOriginalTokens.toLocaleString()} original tokens saved
          </span>
        </section>
        {overallPricedSavings.length > 0 && <section className="activity-card activity-card-overall activity-card-cost" aria-label="Overall estimated input-token cost saved across all prompts">
          <h5>Overall Estimated Cost Saved</h5>
          <strong className="activity-total">{formatUsd(overallEstimatedSavings)}</strong>
          <span className="activity-caption">{overallPricedSavings.length} of {records.length} prompts · current input-token rates</span>
        </section>}
      </div>

      <div className="stats-outcome-grid" aria-label="Prompt token savings counts">
        <section className="stats-outcome-card stats-outcome-card-saved" aria-label="Prompts that saved tokens">
          <h5>Optimized</h5>
          <strong>{promptsWithTokensSaved}</strong>
        </section>
        <section className="stats-outcome-card" aria-label="Prompts that did not save tokens">
          <h5>Original Kept</h5>
          <strong>{promptsWithoutTokensSaved}</strong>
        </section>
      </div>

      {isLoading && <p role="status">Loading stats…</p>}
      {loadError && <p role="alert">Could not load stats: {loadError}</p>}
      {!isLoading && !loadError && records.length === 0 && <p>No prompt data yet.</p>}

      {selectedRange !== "today" && !isLoading && !loadError && (
        <section className="savings-chart-card" aria-label={`Original and optimized tokens for ${periodName.toLowerCase()}`}>
          <div className="savings-chart-header">
            <h5 className="savings-chart-eyebrow">{chartEyebrow}</h5>
            {selectedRange === "month" && (
              <input
                className="savings-chart-month"
                type="month"
                value={selectedMonth}
                max={thisMonth()}
                onChange={(event) => {
                  if (event.target.value) setSelectedMonth(event.target.value);
                }}
                aria-label="Choose stats month"
              />
            )}
          </div>
          <div className="savings-chart-headline">
            <strong>{formatTokens(chartSaved)} {Math.abs(chartSaved) === 1 ? "token" : "tokens"}</strong>
            {chartSaved !== 0 && (
              <span className={chartSaved > 0 ? "savings-pill" : "savings-pill savings-pill-negative"}>
                {chartSaved > 0 ? "\u2212" : "+"}{Math.abs(chartSavedPercent)}%
              </span>
            )}
          </div>
          <p className="savings-chart-summary">
            {formatTokens(chartOriginalTotal)} {chartOriginalTotal === 1 ? "token" : "tokens"} → {formatTokens(chartOptimizedTotal)} after optimization
          </p>
          <ul className="savings-chart-legend">
            <li><span className="legend-swatch legend-swatch-original" />Original</li>
            <li><span className="legend-swatch legend-swatch-optimized" />Optimized</li>
            <li><span className="legend-swatch legend-swatch-upcoming" />Upcoming</li>
          </ul>
          <div className="savings-chart-plot" style={{ ["--plot-height" as string]: `${PLOT_HEIGHT}px` }}>
            {chartBuckets.map((bucket) => {
              const diff = bucket.original - bucket.optimized;
              return (
                <div key={bucket.key} className="savings-chart-column">
                  <div className="savings-chart-bars">
                    {bucket.isUpcoming ? (
                      <div className="savings-chart-upcoming" aria-label={`${bucket.label}: upcoming`} />
                    ) : bucket.original > 0 || bucket.optimized > 0 ? (
                      <div className="savings-chart-group">
                        {diff !== 0 && (
                          <span className={diff > 0 ? "savings-pill savings-pill-small" : "savings-pill savings-pill-small savings-pill-negative"}>
                            {formatDiff(diff)}
                          </span>
                        )}
                        <div className="savings-chart-pair">
                          <div className="savings-chart-bar-wrap">
                            <span className="savings-chart-value">{formatTokens(bucket.original)}</span>
                            <div
                              className="savings-chart-bar savings-chart-bar-original"
                              style={{ height: barHeight(bucket.original) }}
                              title={`${bucket.label}: ${formatTokens(bucket.original)} original tokens`}
                            />
                          </div>
                          <div className="savings-chart-bar-wrap">
                            <span className="savings-chart-value savings-chart-value-optimized">{formatTokens(bucket.optimized)}</span>
                            <div
                              className="savings-chart-bar savings-chart-bar-optimized"
                              style={{ height: barHeight(bucket.optimized) }}
                              title={`${bucket.label}: ${formatTokens(bucket.optimized)} tokens after optimization`}
                            />
                          </div>
                        </div>
                      </div>
                    ) : null}
                  </div>
                  <div className={bucket.isCurrent ? "savings-chart-label current" : "savings-chart-label"}>
                    <span>{bucket.label}</span>
                    {bucket.sublabel && <span className="savings-chart-sublabel">{bucket.sublabel}</span>}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}
      <AuditIssueChart {...auditStats} periodLabel={periodName} loading={isLoading || auditStats.loading}
        error={[loadError ? `Could not load saved optimization history: ${loadError}` : "", auditStats.error].filter(Boolean).join(" ")} />
    </div>
  );
}
