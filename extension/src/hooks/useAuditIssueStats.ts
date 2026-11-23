import { useEffect, useState } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { loadAuditHistory, type SavedAudit } from "../auditHistory";
import { aggregateHistoryAuditIssues } from "../historyAuditStats";
import type { PromptActivity } from "../types";

type AuditSource = { userId: string; audits: SavedAudit[]; error: string; loading: boolean };

export function useAuditIssueStats(records: readonly PromptActivity[], start: number, end: number) {
  const { userId } = useAuth();
  const [source, setSource] = useState<AuditSource | null>(null);
  useEffect(() => {
    if (!userId) { setSource(null); return; }
    const ownerId = userId;
    let active = true;
    let version = 0;
    async function refresh() {
      const request = ++version;
      setSource((current) => ({ userId: ownerId, audits: current?.userId === ownerId ? current.audits : [], error: "", loading: true }));
      try {
        const audits = await loadAuditHistory(ownerId);
        if (active && request === version) setSource({ userId: ownerId, audits, loading: false, error: "" });
      } catch {
        if (active && request === version) setSource({ userId: ownerId, audits: [], loading: false,
          error: "Could not load local audit history. Counts may be incomplete." });
      }
    }
    function onStorageChange(changes: Record<string, chrome.storage.StorageChange>, area: string) {
      if (area === "local" && Object.hasOwn(changes, `auditHistory:${ownerId}`)) void refresh();
    }
    void refresh();
    chrome.storage.onChanged.addListener(onStorageChange);
    window.addEventListener("prompt-history-updated", refresh);
    return () => {
      active = false;
      chrome.storage.onChanged.removeListener(onStorageChange);
      window.removeEventListener("prompt-history-updated", refresh);
    };
  }, [userId]);
  const current = source?.userId === userId ? source : null;
  const totals = aggregateHistoryAuditIssues(userId ?? "", records, current?.audits ?? [], start, end);
  return { ...totals, loading: Boolean(userId) && (!current || current.loading), error: current?.error ?? "" };
}
