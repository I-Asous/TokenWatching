import { useEffect, useState } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi } from "../api";
import { AUDIT_ISSUE_LABELS, type AuditIssueCategory, type AuditIssueCount } from "../auditIssueStats";
import { periodBounds, type Range } from "../period";

export type UserStats = {
  prompts_sent: number;
  prompts_optimized: number;
  prompts_left_original: number;
  tokens_saved: number;
  tokens_used: number;
  percent_saved: number;
  avg_percent_saved: number;
  money_saved: number;
  common_issues: Array<{ issue: string; count: number; percent: number }>;
};

const ISSUE_CATEGORY: Record<string, AuditIssueCategory> = {
  token_ratio: "wordiness",
  filler: "politeness",
  wordy: "wordiness",
  repeated_length: "repetition",
  blank_lines: "whitespace",
  long_sentences: "wordiness",
  complex_wording: "complexity",
  adverbs: "adverbs",
  repeated_sentences: "repetition",
};

export function issueCounts(issues: UserStats["common_issues"]): AuditIssueCount[] {
  const totals = new Map<AuditIssueCategory, number>();
  for (const { issue, count } of issues) {
    const id = ISSUE_CATEGORY[issue] ?? "other";
    totals.set(id, (totals.get(id) ?? 0) + count);
  }
  return [...totals].map(([id, count]) => ({ id, label: AUDIT_ISSUE_LABELS[id], count }));
}

function statsQuery(timeframe: Range, offset: number) {
  const { start, end } = periodBounds(timeframe, offset);
  return `timeframe=${timeframe}&start=${encodeURIComponent(start.toISOString())}&end=${encodeURIComponent(end.toISOString())}`;
}

export function useStats(timeframe: Range, offset: number) {
  const { userId } = useAuth();
  const api = useApi();
  const [state, setState] = useState<{ key: string; stats: UserStats | null; loading: boolean; error: string } | null>(null);
  const query = statsQuery(timeframe, offset);
  const key = `${userId}:${query}`;

  useEffect(() => {
    if (!userId) { setState(null); return; }
    let active = true;
    let version = 0;
    const cacheKey = `stats:${key}`;
    async function refresh() {
      const request = ++version;
      setState((previous) => ({ key, stats: previous?.key === key ? previous.stats : null, loading: true, error: "" }));
      try {
        const stats: UserStats = await api(`/users/stats?${query}`);
        if (!active || request !== version) return;
        setState({ key, stats, loading: false, error: "" });
        void chrome.storage.local.set({ [cacheKey]: stats }).catch(() => {});
      } catch (error: unknown) {
        if (active && request === version) setState((previous) => ({ key, stats: previous?.key === key ? previous.stats : null, loading: false,
          error: `Could not load stats: ${error instanceof Error ? error.message : "unknown error"}` }));
      }
    }
    void chrome.storage.local.get(cacheKey).then((stored) => {
      const cached = stored[cacheKey] as UserStats | undefined;
      if (active && cached) setState((previous) => previous?.key === key && previous.stats ? previous
        : { key, stats: cached, loading: previous?.key === key ? previous.loading : true, error: previous?.key === key ? previous.error : "" });
    }).catch(() => {});
    void refresh().then(() => {
      if (!active) return;
      const nearby = [statsQuery(timeframe, offset - 1),
        ...(["day", "week", "month"] as const).filter((range) => range !== timeframe).map((range) => statsQuery(range, 0))];
      for (const other of nearby) {
        const otherKey = `stats:${userId}:${other}`;
        chrome.storage.local.get(otherKey).then((stored) => stored[otherKey] ? undefined
          : api(`/users/stats?${other}`).then((stats: UserStats) => chrome.storage.local.set({ [otherKey]: stats })))
          .catch(() => {});
      }
    });
    window.addEventListener("prompt-history-updated", refresh);
    return () => { active = false; window.removeEventListener("prompt-history-updated", refresh); };
  }, [api, userId, key, query, timeframe, offset]);

  const current = state?.key === key ? state : null;
  return { stats: current?.stats ?? null, loading: Boolean(userId) && (!current || (current.loading && !current.stats)), error: current?.error ?? "" };
}
