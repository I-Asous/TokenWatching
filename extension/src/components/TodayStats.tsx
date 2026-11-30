import type { HistoryData } from "../hooks/useHistoryData";
import { aggregateHistoryAuditIssues } from "../historyAuditStats";
import AuditIssueChart from "./AuditIssueChart";
import StatsPeriodMetrics from "./StatsPeriodMetrics";

export default function TodayStats({ userId, history }: { userId: string; history: HistoryData }) {
  const { records, auditRecords, promptsPending, isHistoryLoading, loadError, auditHistoryError } = history;
  const today = new Date();
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  const end = new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1).getTime();
  const todayRecords = records.filter((record) => {
    const time = Date.parse(record.org_prompt_input_time);
    return time >= start && time < end;
  });
  const auditStats = aggregateHistoryAuditIssues(userId, todayRecords, auditRecords, start, end);

  return <section className="stats-page home-today-stats" aria-labelledby="home-today-heading">
    <h2 id="home-today-heading">Today’s stats</h2>
    <StatsPeriodMetrics records={todayRecords} periodName="Today" />
    {promptsPending && <p role="status">Loading today’s stats…</p>}
    {loadError && <p role="alert">
      {records.length ? "Could not refresh today’s stats. Showing cached data." : `Could not load today’s stats: ${loadError}`}
    </p>}
    <AuditIssueChart {...auditStats} periodLabel="Today" compact loading={isHistoryLoading} error={auditHistoryError} />
  </section>;
}
