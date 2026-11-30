import { useRef, useState } from "react";
import type { PromptActivity } from "../types";
import AuditIssueChart from "../components/AuditIssueChart";
import StatsPeriodMetrics from "../components/StatsPeriodMetrics";
import TabHelp from "../components/TabHelp";
import { aggregateHistoryAuditIssues } from "../historyAuditStats";
import type { HistoryData } from "../hooks/useHistoryData";

type StatsRange = "week" | "month";

type ChartBucket = {
  key: string;
  label: string;
  sublabel?: string | undefined;
  isCurrent: boolean;
  isUpcoming: boolean;
  original: number;
  optimized: number;
};

const PLOT_HEIGHT = 88;
const RANGE_ORDER = ["week", "month"] as const;
const RANGE_LABELS = { week: "Week", month: "Month" } as const;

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

export default function Stats({ userId, history }: { userId: string; history: HistoryData }) {
  const { records, auditRecords, promptsPending, isHistoryLoading, loadError, auditHistoryError } = history;
  const [selectedMonth, setSelectedMonth] = useState(thisMonth);
  const [selectedRange, setSelectedRange] = useState<StatsRange>("week");
  const rangeMenu = useRef<HTMLDetailsElement>(null);
  const [weekOffset, setWeekOffset] = useState(0);

  function changeMonth(offset: number) {
    setSelectedMonth((current) => {
      const [year, month] = current.split("-").map(Number);
      const next = dateKey(new Date(year!, month! - 1 + offset, 1)).slice(0, 7);
      return next > thisMonth() ? thisMonth() : next;
    });
  }

  function closeRangeMenu() {
    const menu = rangeMenu.current;
    if (!menu?.open) return;
    menu.querySelector("summary")?.focus();
    menu.open = false;
  }

  const today = dateKey(new Date());
  const monthRecords = records.filter((record) => dateKey(record.org_prompt_input_time).slice(0, 7) === selectedMonth);
  const weekStart = new Date();
  weekStart.setHours(0, 0, 0, 0);
  weekStart.setDate(weekStart.getDate() - weekStart.getDay() + weekOffset * 7);
  const weekStartKey = dateKey(weekStart);
  const weekEnd = new Date(weekStart);
  weekEnd.setDate(weekEnd.getDate() + 7);
  const weekEndKey = dateKey(weekEnd);
  const weekLastDay = new Date(weekEnd);
  weekLastDay.setDate(weekLastDay.getDate() - 1);
  const weekDateOptions = { month: "short", day: "numeric", year: "numeric" } as const;
  const weekLabel = `${weekStart.toLocaleDateString(undefined, weekDateOptions)} – ${weekLastDay.toLocaleDateString(undefined, weekDateOptions)}`;
  const weekRecords = records.filter((record) => {
    const key = dateKey(record.org_prompt_input_time);
    return key >= weekStartKey && key < weekEndKey;
  });
  const periodRecords = selectedRange === "week" ? weekRecords : monthRecords;
  const periodName = selectedRange === "week"
    ? weekOffset === 0 ? "This Week" : `Week of ${weekStart.toLocaleDateString(undefined, weekDateOptions)}`
    : new Date(Number(selectedMonth.slice(0, 4)), Number(selectedMonth.slice(5, 7)) - 1, 1)
        .toLocaleString(undefined, { month: "long", year: "numeric" });
  const totalTokensSaved = records.reduce((sum, item) => sum + (item.tokens_saved ?? 0), 0);
  const totalOriginalTokens = records.reduce((sum, item) => sum + (item.org_prompt_tokens ?? 0), 0);
  const overallReductionPercent = totalOriginalTokens > 0
    ? (totalTokensSaved / totalOriginalTokens) * 100
    : 0;
  const [year = new Date().getFullYear(), month = new Date().getMonth() + 1] = selectedMonth.split("-").map(Number);
  const auditPeriodStart = selectedRange === "week" ? weekStart : new Date(year, month - 1, 1);
  const auditPeriodEnd = selectedRange === "week" ? weekEnd : new Date(year, month, 1);
  const auditStats = aggregateHistoryAuditIssues(userId, records, auditRecords, auditPeriodStart.getTime(), auditPeriodEnd.getTime());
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
  const hasChartData = chartOriginalTotal > 0 || chartOptimizedTotal > 0;
  const chartSaved = chartOriginalTotal - chartOptimizedTotal;
  const chartSavedPercent = chartOriginalTotal > 0 ? Math.round((chartSaved / chartOriginalTotal) * 100) : 0;
  const chartMax = Math.max(1, ...chartBuckets.map((bucket) => Math.max(bucket.original, bucket.optimized)));
  const barHeight = (value: number) => (value > 0 ? Math.max(3, Math.round((value / chartMax) * PLOT_HEIGHT)) : 0);
  const chartEyebrow = selectedRange === "week"
    ? weekOffset === 0 ? "Saved this week"
      : `Saved during ${new Intl.DateTimeFormat(undefined, weekDateOptions).formatRange(weekStart, weekLastDay)}`
    : `Saved in ${periodName}`;

  return (
    <section className="Board1 stats-page" aria-labelledby="activity-stats-title">
      <section className="stats-overview" aria-label="Stats overview">
        <header className="stats-overview-header">
          <h2 className="activity-section-title" id="activity-stats-title">Stats</h2>
          <details className="stats-range-menu" ref={rangeMenu}
            onBlur={(event) => {
              if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
            }}
            onKeyDown={(event) => {
              if (event.key !== "Escape" || !event.currentTarget.open) return;
              event.preventDefault();
              closeRangeMenu();
            }}>
            <summary>
              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.7"
                strokeLinecap="round" aria-hidden="true">
                <path d="M4 6h5m4 0h7M4 12h10m4 0h2M4 18h2m4 0h10M9 4v4m9 2v4M6 16v4" />
              </svg>
              Range · {RANGE_LABELS[selectedRange]}
            </summary>
            <div className="stats-range-choices" role="group" aria-label="Time range">
              {RANGE_ORDER.map((range) => (
                <button key={range} type="button" aria-pressed={selectedRange === range}
                  onClick={() => {
                    setSelectedRange(range);
                    closeRangeMenu();
                  }}>
                  {RANGE_LABELS[range]}
                </button>
              ))}
            </div>
          </details>
          <TabHelp />
        </header>
        {selectedRange === "week" && <nav className="stats-period-navigation" aria-label="Week navigation">
          <div className="stats-period-label" aria-live="polite">
            <span>{weekLabel}</span>
            {weekOffset === 0 ? <small>This week</small>
              : <button type="button" onClick={() => setWeekOffset(0)}>This week</button>}
          </div>
          <div className="stats-period-arrows">
            <button type="button" aria-label="Previous week" title="Previous week" onClick={() => setWeekOffset((offset) => offset - 1)}>‹</button>
            <button type="button" aria-label="Next week" title="Next week" disabled={weekOffset === 0}
              onClick={() => setWeekOffset((offset) => Math.min(0, offset + 1))}>›</button>
          </div>
        </nav>}
        {selectedRange === "month" && <nav className="stats-period-navigation" aria-label="Month navigation">
          <div className="stats-period-label" aria-live="polite">
            <span>{periodName}</span>
            {isCurrentMonth ? <small>This month</small>
              : <button type="button" onClick={() => setSelectedMonth(thisMonth())}>This month</button>}
          </div>
          <div className="stats-period-arrows">
            <button type="button" aria-label="Previous month" title="Previous month" onClick={() => changeMonth(-1)}>‹</button>
            <button type="button" aria-label="Next month" title="Next month" disabled={selectedMonth >= thisMonth()}
              onClick={() => changeMonth(1)}>›</button>
          </div>
        </nav>}
        <StatsPeriodMetrics records={periodRecords} periodName={periodName} />
      </section>

      {promptsPending && <p role="status">Loading stats…</p>}
      {loadError && <p role="alert">
        {records.length ? "Could not refresh stats. Showing cached data." : `Could not load stats: ${loadError}`}
      </p>}
      {!promptsPending && !loadError && records.length === 0 && <p>No prompt data yet.</p>}

      <details className="activity-stats-details">
        <summary>Charts and all-time totals</summary>
        {!promptsPending && (!loadError || records.length > 0) && (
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
                    if (event.target.value && event.target.value <= thisMonth()) setSelectedMonth(event.target.value);
                  }}
                  aria-label="Choose stats month"
                />
              )}
            </div>
            <div className="savings-chart-reading">
              <div className="savings-chart-headline">
                <strong>{formatTokens(chartSaved)} <small>{Math.abs(chartSaved) === 1 ? "token" : "tokens"}</small></strong>
                {chartSaved !== 0 && (
                  <span className={chartSaved > 0 ? "savings-pill" : "savings-pill savings-pill-negative"}>
                    {chartSaved > 0 ? "\u2212" : "+"}{Math.abs(chartSavedPercent)}%
                  </span>
                )}
              </div>
              <p className="savings-chart-summary">
                {formatTokens(chartOriginalTotal)} {chartOriginalTotal === 1 ? "token" : "tokens"} → {formatTokens(chartOptimizedTotal)} after optimization
              </p>
            </div>
            {hasChartData && (<>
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
            </>)}
          </section>
        )}
        <AuditIssueChart {...auditStats} periodLabel={periodName} loading={isHistoryLoading}
          error={[loadError ? `Could not load saved optimization history: ${loadError}` : "", auditHistoryError].filter(Boolean).join(" ")} />
        <section className="stats-lifetime-summary stats-metric" aria-label="All-time token reduction across all prompts">
          <h5>All-time reduction</h5>
          <strong className="stats-metric-value">{overallReductionPercent.toFixed(1)}%</strong>
          <p className="stats-metric-context">
            <span><strong>{formatTokens(totalTokensSaved)}</strong> / <strong>{formatTokens(totalOriginalTokens)}</strong> tokens saved</span>
          </p>
        </section>
      </details>
    </section>
  );
}
