import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api";
import { auditHistoryStorageKey, loadAuditHistory, type SavedAudit } from "../auditHistory";
import type { PromptActivity } from "../types";

// The signed-in workspace is keyed by user ID, so a new account starts with fresh state.
export function useHistoryData(userId: string) {
  const api = useApi();
  const cacheKey = `promptHistory:v1:${userId}`;
  const [records, setRecords] = useState<PromptActivity[]>([]);
  const [auditRecords, setAuditRecords] = useState<SavedAudit[]>([]);
  const [promptsPending, setPromptsPending] = useState(true);
  const [auditsPending, setAuditsPending] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [auditHistoryError, setAuditHistoryError] = useState("");
  const latestRecords = useRef<PromptActivity[] | null>(null);
  const request = useRef<AbortController | null>(null);
  const auditVersion = useRef(0);

  const saveRecords = useCallback((next: PromptActivity[]) => {
    latestRecords.current = next;
    setRecords(next);
    // Keep the cache available when the popup closes, without persisting it on disk.
    const session = chrome.storage.session;
    void session?.set({ [cacheKey]: next }).catch(() => {
      if (latestRecords.current === next) return session.remove(cacheKey).catch(() => {});
    });
  }, [cacheKey]);

  useEffect(() => {
    let active = true;
    if (latestRecords.current === null) {
      void chrome.storage.session?.get(cacheKey).then((stored) => {
        const cached: unknown = stored[cacheKey];
        if (!active || latestRecords.current !== null || !Array.isArray(cached)) return;
        latestRecords.current = cached;
        setRecords(cached);
        setPromptsPending(false);
      }).catch(() => {});
    }

    function refreshAudits() {
      const version = ++auditVersion.current;
      const isCurrent = () => active && version === auditVersion.current;
      void loadAuditHistory(userId).then((audits) => {
        if (!isCurrent()) return;
        setAuditRecords(audits);
        setAuditHistoryError("");
      }).catch(() => {
        if (isCurrent()) setAuditHistoryError("Could not load local audit history.");
      }).finally(() => {
        if (isCurrent()) setAuditsPending(false);
      });
    }

    function refreshHistory() {
      refreshAudits();
      request.current?.abort();
      const controller = new AbortController();
      request.current = controller;
      const { signal } = controller;
      const isCurrent = () => active && !signal.aborted;

      void api("/prompt-w-optimized", { signal }).then((data: PromptActivity[]) => {
        if (!isCurrent()) return;
        saveRecords(data.filter((record) => record.user_id === undefined || record.user_id === userId));
        setLoadError("");
      }).catch((error: unknown) => {
        if (isCurrent()) setLoadError(error instanceof Error ? error.message : "Could not load history.");
      }).finally(() => {
        if (isCurrent()) setPromptsPending(false);
      });
    }

    const auditKey = auditHistoryStorageKey(userId);
    function onStorageChange(changes: Record<string, chrome.storage.StorageChange>, area: string) {
      if (area === "local" && Object.hasOwn(changes, auditKey)) refreshAudits();
    }

    refreshHistory();
    chrome.storage.onChanged.addListener(onStorageChange);
    window.addEventListener("prompt-history-updated", refreshHistory);
    return () => {
      active = false;
      request.current?.abort();
      chrome.storage.onChanged.removeListener(onStorageChange);
      window.removeEventListener("prompt-history-updated", refreshHistory);
    };
  }, [api, cacheKey, saveRecords, userId]);

  function removeEntries(deleted: ReadonlySet<string>) {
    request.current?.abort();
    auditVersion.current += 1;
    const current = latestRecords.current;
    if (current) saveRecords(current.filter((item) => !deleted.has(`prompt-${item.org_prompt_id}`)));
    setAuditRecords((audits) => audits.filter((audit) => !deleted.has(`audit-${audit.id}`)));
  }

  return {
    records, auditRecords, isHistoryLoading: promptsPending || auditsPending,
    promptsPending, loadError, auditHistoryError, removeEntries,
  };
}

export type HistoryData = ReturnType<typeof useHistoryData>;
