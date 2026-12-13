import { useEffect, useRef, useState } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import type { PromptActivity } from "../types";
import { restoreRecords } from "../redactions";
import AuditFindings from "../components/AuditFindings";
import AuditIssueChart from "../components/AuditIssueChart";
import DiffText from "../components/DiffText";
import OnOff from "../components/OnOff";
import PromptDetails from "../components/PromptDetails";
import { insertIntoChat } from "../autoApply";
import { issueCounts, useStats } from "../hooks/useStats";
import { periodBounds, type Range } from "../period";
import { loadAuditHistory, removeAuditHistory, type SavedAudit } from "../auditHistory";
import { deleteSelectedHistory, type HistoryDeleteTarget } from "../historyDeletion";
import { formatTokens } from "../tokenEstimate";
import { rerunHistoryPrompt } from "../historyRerun";
import { STAGE_MESSAGES, type OrchestrationResponse } from "../orchestrator";
import { cacheActivityHistory, loadActivityHistory, peekActivityHistory, removeCachedActivityPrompts } from "../activityHistoryCache";
import { cleanHistoryPrefix, loadCleanPromptIds, removeCleanPromptIds } from "../cleanHistory";

type Filter = "all" | "prompts" | "clean";
type SavedHistory = { userId: string; records: PromptActivity[] | null; loading: boolean; error: string };
type Entry =
  | { kind: "prompt"; id: string; createdAt: string; item: PromptActivity }
  | { kind: "audit"; id: string; createdAt: string; audit: SavedAudit };
type Rerun = { status: "running"; stage?: string } | { status: "complete"; result: OrchestrationResponse }
  | { status: "error"; message: string };

const UNDO_MS = 5000;

function periodLabel(range: Range, start: Date, end: Date): string {
  const short = { month: "short", day: "numeric" } as const;
  if (range === "day") return start.toLocaleDateString(undefined, { weekday: "short", ...short });
  if (range === "month") return start.toLocaleDateString(undefined, { month: "long", year: "numeric" });
  const last = new Date(end);
  last.setDate(last.getDate() - 1);
  return `${start.toLocaleDateString(undefined, short)} – ${last.toLocaleDateString(undefined, short)}`;
}

function dayLabel(value: string): string {
  const date = new Date(value);
  const day = new Date(date);
  day.setHours(0, 0, 0, 0);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const diff = Math.round((today.getTime() - day.getTime()) / 86_400_000);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  return date.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });
}

function timeLabel(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

function firstLine(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

function promptText(entry: Entry): string {
  return (entry.kind === "prompt" ? entry.item.org_prompt_txt : entry.audit.prompt) ?? "";
}

function isTyping(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return Boolean(element && (element.tagName === "TEXTAREA" || element.tagName === "INPUT" || element.isContentEditable));
}

// Frames 09–11: History and Stats in one ruled list
export default function Activity() {
  const { userId } = useAuth();
  const api = useApi();
  const runOrchestrator = useOrchestrator();
  const [history, setHistory] = useState<SavedHistory | null>(null);
  const [audits, setAudits] = useState<{ userId: string; records: SavedAudit[] } | null>(null);
  const [cleanHistory, setCleanHistory] = useState<{ userId: string; ids: Set<number> } | null>(null);
  const [range, setRange] = useState<Range>("week");
  const [offset, setOffset] = useState(0);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [openId, setOpenId] = useState<string | null>(null);
  const [showChangesFor, setShowChangesFor] = useState<string | null>(null);
  const [selected, setSelected] = useState(0);
  const [deleteSelection, setDeleteSelection] = useState<Set<string> | null>(null);
  const [pending, setPending] = useState<Set<string> | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);
  const [notice, setNotice] = useState("");
  const [detailsId, setDetailsId] = useState<number | null>(null);
  const [reruns, setReruns] = useState<Record<number, Rerun>>({});
  const runningIds = useRef(new Set<number>());
  const search = useRef<HTMLInputElement>(null);
  const pendingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingBatch = useRef<Entry[] | null>(null);

  const current = userId && history?.userId === userId ? history : null;
  const snapshot = current?.records ?? (userId ? peekActivityHistory(userId) : null);
  const records = snapshot ?? [];
  const isLoading = Boolean(userId) && snapshot === null && (!current || current.loading);
  const loadError = current?.error && (snapshot === null
    ? `Could not load saved history: ${current.error}`
    : `Could not refresh saved history: ${current.error}. Showing cached data.`);
  const auditRecords = audits && audits.userId === userId ? audits.records : [];
  const detailsItem = records.find((record) => record.org_prompt_id === detailsId);
  const cleanIds = cleanHistory?.userId === userId ? cleanHistory?.ids : undefined;

  // Show the account's last snapshot while the API refreshes in the background.
  useEffect(() => {
    if (!userId) { setHistory(null); return; }
    const ownerId = userId;
    let active = true;
    let version = 0;
    void loadActivityHistory(ownerId).then((cached) => {
      if (!active || cached === null) return;
      setHistory((previous) => previous?.userId === ownerId && previous.records === null
        ? { ...previous, records: peekActivityHistory(ownerId) }
        : previous);
    });

    async function refresh() {
      const request = ++version;
      setHistory({ userId: ownerId, records: peekActivityHistory(ownerId), loading: true, error: "" });
      try {
        const data: PromptActivity[] = await api("/prompt-w-optimized");
        const fresh = await restoreRecords(data.filter((record) => record.user_id === undefined || record.user_id === ownerId));
        if (!active || request !== version) return;
        cacheActivityHistory(ownerId, fresh);
        setHistory({ userId: ownerId, records: fresh, loading: false, error: "" });
      } catch (error: unknown) {
        if (active && request === version) setHistory({ userId: ownerId, records: peekActivityHistory(ownerId), loading: false,
          error: error instanceof Error ? error.message : "unknown error" });
      }
    }
    void refresh();
    window.addEventListener("prompt-history-updated", refresh);
    return () => { active = false; window.removeEventListener("prompt-history-updated", refresh); };
  }, [api, userId]);

  // Audits saved in this browser before Audit only was folded into Clean
  useEffect(() => {
    if (!userId) { setAudits(null); return; }
    let active = true;
    let version = 0;
    const owner = userId;
    async function refreshAudits() {
      const request = ++version;
      try {
        const records = await loadAuditHistory(owner);
        if (active && request === version) setAudits({ userId: owner, records });
      } catch {
        // Existing local audits stay visible if storage cannot be read.
      }
    }
    void refreshAudits();
    window.addEventListener("prompt-history-updated", refreshAudits);
    return () => { active = false; window.removeEventListener("prompt-history-updated", refreshAudits); };
  }, [userId]);

  useEffect(() => {
    if (!userId || !snapshot) return;
    const owner = userId;
    const prefix = cleanHistoryPrefix(owner);
    const promptIds = snapshot.map((record) => record.org_prompt_id);
    let active = true;
    let version = 0;

    async function refreshCleanHistory() {
      const request = ++version;
      try {
        const ids = await loadCleanPromptIds(owner, promptIds);
        if (active && request === version) setCleanHistory({ userId: owner, ids });
      } catch {
        // The last known labels can still be shown if local storage is unavailable.
      }
    }

    function onStorageChange(changes: Record<string, chrome.storage.StorageChange>, area: string) {
      if (area === "local" && Object.keys(changes).some((key) => key.startsWith(prefix))) void refreshCleanHistory();
    }
    void refreshCleanHistory();
    chrome.storage.onChanged?.addListener(onStorageChange);
    return () => {
      active = false;
      chrome.storage.onChanged?.removeListener(onStorageChange);
    };
  }, [snapshot, userId]);

  const { start, end } = periodBounds(range, offset);
  const inPeriod = (value: string) => {
    const time = Date.parse(value);
    return Number.isFinite(time) && time >= start.getTime() && time < end.getTime();
  };
  const periodRecords = records.filter((record) => inPeriod(record.org_prompt_input_time));
  const { stats, loading: statsLoading, error: statsError } = useStats(range, offset);
  const historySaved = periodRecords.reduce((sum, record) => sum + Math.max(0, record.tokens_saved ?? 0), 0);
  const historyOriginal = periodRecords.reduce((sum, record) => sum + (record.org_prompt_tokens ?? 0), 0);
  const average = stats?.avg_percent_saved ?? (historyOriginal > 0 ? (historySaved / historyOriginal) * 100 : 0);

  const needle = query.trim().toLowerCase();
  const entries: Entry[] = [
    ...records.map((item): Entry => ({ kind: "prompt", id: `prompt-${item.org_prompt_id}`, createdAt: item.org_prompt_input_time, item })),
    ...auditRecords.map((audit): Entry => ({ kind: "audit", id: `audit-${audit.id}`, createdAt: audit.createdAt, audit })),
  ]
    .filter((entry) => inPeriod(entry.createdAt) && !pending?.has(entry.id))
    .filter((entry) => filter === "all" || (entry.kind === "prompt"
      && (filter === "prompts" || cleanIds?.has(entry.item.org_prompt_id))))
    .filter((entry) => !needle || promptText(entry).toLowerCase().includes(needle)
      || (entry.kind === "prompt" && (entry.item.optimized_prompt_txt ?? "").toLowerCase().includes(needle)))
    .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt));
  const selectedForDeletion = deleteSelection ? entries.filter((entry) => deleteSelection.has(entry.id)) : [];
  const counts = {
    all: periodRecords.length + auditRecords.filter((audit) => inPeriod(audit.createdAt)).length,
    prompts: periodRecords.length,
    clean: periodRecords.filter((record) => cleanIds?.has(record.org_prompt_id)).length,
  };

  function step(by: number) {
    setOffset((value) => Math.min(0, value + by));
    setOpenId(null);
    setSelected(0);
  }

  function choose(next: Range) {
    setRange(next);
    setOffset(0);
    setOpenId(null);
    setSelected(0);
  }

  function beginDelete(id?: string) {
    setOpenId(null);
    setDeleteSelection(new Set(id ? [id] : []));
  }

  function markForDeletion(id: string, checked: boolean) {
    setDeleteSelection((current) => {
      if (!current) return null;
      const next = new Set(current);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  // Hide the selected rows immediately and commit the batch after the Undo window.
  async function commitDelete(batch: readonly Entry[]) {
    if (!userId) return;
    setIsDeleting(true);
    const targets = batch.map((entry): HistoryDeleteTarget => entry.kind === "audit"
      ? { kind: "audit", id: entry.id, auditId: entry.audit.id }
      : { kind: "prompt", id: entry.id, promptId: entry.item.org_prompt_id });
    try {
      const { deletedIds, failedIds } = await deleteSelectedHistory(targets, api, (ids) => removeAuditHistory(userId, ids));
      const deleted = new Set(deletedIds);
      const promptIds = new Set(targets.flatMap((entry) => entry.kind === "prompt" && deleted.has(entry.id) ? [entry.promptId] : []));
      setAudits((value) => value?.userId === userId
        ? { ...value, records: value.records.filter((audit) => !deleted.has(`audit-${audit.id}`)) } : value);
      await removeCachedActivityPrompts(userId, promptIds);
      void removeCleanPromptIds(userId, promptIds).catch(() => {});
      if (failedIds.length) setNotice(`Couldn’t delete ${failedIds.length === 1 ? "1 entry" : `${failedIds.length} entries`}. Check the list and try again.`);
    } catch {
      setNotice("Couldn’t delete the selected entries. Try again.");
    } finally {
      window.dispatchEvent(new Event("prompt-history-updated"));
      setPending(null);
      setIsDeleting(false);
    }
  }

  function removeSelected() {
    if (pending || pendingBatch.current || selectedForDeletion.length === 0) return;
    const batch = selectedForDeletion;
    pendingBatch.current = batch;
    setPending(new Set(batch.map((entry) => entry.id)));
    setDeleteSelection(null);
    setNotice("");
    pendingTimer.current = setTimeout(() => {
      pendingBatch.current = null;
      pendingTimer.current = null;
      void commitDelete(batch);
    }, UNDO_MS);
  }

  function undo() {
    if (pendingTimer.current) clearTimeout(pendingTimer.current);
    pendingTimer.current = null;
    pendingBatch.current = null;
    setPending(null);
  }

  // Leaving Activity commits a pending delete instead of dropping it
  useEffect(() => () => {
    if (pendingTimer.current) clearTimeout(pendingTimer.current);
    const batch = pendingBatch.current;
    pendingBatch.current = null;
    if (batch) void commitDelete(batch);
  }, []);

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setNotice("Copied.");
    } catch {
      setNotice("Couldn't copy. Select the text instead.");
    }
  }

  async function insert(target: string | null, text: string) {
    setNotice((await insertIntoChat(target, text)) ?? "Inserted into the chat. Review it and send.");
  }

  async function rerun(item: PromptActivity) {
    const id = item.org_prompt_id;
    if (runningIds.current.has(id)) return;
    runningIds.current.add(id);
    setOpenId(`prompt-${id}`);
    setReruns((current) => ({ ...current, [id]: { status: "running" } }));
    try {
      const result = await rerunHistoryPrompt(item, runOrchestrator, (stage) => {
        setReruns((current) => ({ ...current, [id]: { status: "running", stage } }));
      });
      setReruns((current) => ({ ...current, [id]: { status: "complete", result } }));
      window.dispatchEvent(new Event("prompt-history-updated"));
    } catch (error) {
      setReruns((current) => ({ ...current, [id]: { status: "error",
        message: error instanceof Error ? error.message : "Could not rerun this prompt." } }));
    } finally {
      runningIds.current.delete(id);
    }
  }

  // / search, J/K or arrows move, Enter opens, C copy, R rerun, D details, Backspace delete, [ and ] step the period
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (detailsId !== null) {
        if (event.key === "Escape") setDetailsId(null);
        return;
      }
      if (isTyping(event.target)) {
        if (event.key === "Escape" && event.target === search.current) { setQuery(""); search.current?.blur(); }
        return;
      }
      const entry = entries[selected];
      const key = event.key;
      if (key === "/") { event.preventDefault(); search.current?.focus(); }
      else if (key === "j" || key === "ArrowDown") { event.preventDefault(); setSelected((value) => Math.min(entries.length - 1, value + 1)); }
      else if (key === "k" || key === "ArrowUp") { event.preventDefault(); setSelected((value) => Math.max(0, value - 1)); }
      else if (key === "[") step(-1);
      else if (key === "]") step(1);
      else if (key === "Escape") { setOpenId(null); setDeleteSelection(null); }
      else if (!entry) return;
      else if (deleteSelection) return;
      else if (key === "Enter" && (event.target as HTMLElement | null)?.tagName !== "BUTTON") {
        setOpenId((value) => value === entry.id ? null : entry.id);
      }
      else if ((key === "Backspace" || key === "Delete") && !pending) { event.preventDefault(); beginDelete(entry.id); }
      else if (key === "c") void copy(entry.kind === "prompt" ? entry.item.optimized_prompt_txt ?? entry.item.org_prompt_txt : entry.audit.prompt);
      else if (key === "r" && entry.kind === "prompt") void rerun(entry.item);
      else if (key === "d" && entry.kind === "prompt") setDetailsId(entry.item.org_prompt_id);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  let lastDay = "";
  return (
    <main className="view activity">
      <div className="row"><div className="split">
        <div className="seg" role="group" aria-label="Period">
          {(["day", "week", "month"] as const).map((item) => <button type="button" key={item} aria-pressed={range === item} onClick={() => choose(item)}>{item}</button>)}
        </div>
        <span className="split num">
          <button type="button" className="icon-btn" aria-label="Previous period" onClick={() => step(-1)}>‹</button>
          <button type="button" className="link" disabled={offset === 0} onClick={() => { setOffset(0); setSelected(0); }}>{periodLabel(range, start, end)}</button>
          <button type="button" className="icon-btn" aria-label="Next period" disabled={offset === 0} onClick={() => step(1)}>›</button>
        </span>
      </div></div>

      <div className="kpis" aria-label="Period totals" aria-busy={statsLoading && isLoading}>
        <div className="kpi"><span className="kpi-v">{stats?.prompts_sent ?? periodRecords.length}</span><span>prompts</span></div>
        <div className="kpi"><span className="kpi-v">{formatTokens(stats?.tokens_saved ?? historySaved)}</span><span>tokens saved</span></div>
        <div className="kpi"><span className="kpi-v">{Math.round(average)}%</span><span>avg cut</span></div>
      </div>
      <AuditIssueChart counts={issueCounts(stats?.common_issues ?? [])} auditCount={stats?.prompts_sent ?? 0}
        loading={statsLoading} error={statsError} />
      {loadError && <p className="row b" role="alert">{loadError}</p>}

      <div className="row">
        <label className="search">
          <span aria-hidden="true">⌕</span>
          <input ref={search} type="search" value={query} placeholder="search prompts…" aria-label="Search prompts"
            onChange={(event) => { setQuery(event.target.value); setSelected(0); }} />
          {query ? <button type="button" aria-label="Clear search" onClick={() => setQuery("")}>×</button> : <span className="kbd">/</span>}
        </label>
        <div className="activity-filter-bar">
          <div className="pills" role="group" aria-label="Filter">
            {(["all", "prompts", "clean"] as const).map((item) =>
              <button type="button" key={item} className="pill pill-o" aria-pressed={filter === item}
                onClick={() => { setFilter(item); setSelected(0); }}>{item} {counts[item]}</button>)}
          </div>
          <div className="pills activity-delete-actions" role="group" aria-label="History deletion">
            {deleteSelection ? <>
              <button type="button" className="pill pill-o" onClick={() => setDeleteSelection(null)}>Cancel</button>
              <button type="button" className="pill" disabled={selectedForDeletion.length === 0} onClick={removeSelected}>
                Delete selected ({selectedForDeletion.length})
              </button>
            </> : <button type="button" className="pill pill-o" disabled={Boolean(pending) || entries.length === 0}
              onClick={() => beginDelete()}>Delete</button>}
          </div>
        </div>
      </div>

      {isLoading && !records.length ? <p className="row working" role="status">loading</p>
        : entries.length === 0 ? <div className="row">
            <p className="big">{needle ? <>no<br />match.</> : <>nothing<br />yet.</>}</p>
            <p>{needle ? `Nothing in this period contains “${query.trim()}”.`
              : filter === "clean" ? "No Clean runs recorded in this period." : "Clean a prompt from Home and it shows up here."}</p>
            {(needle || filter !== "all") && <div className="btns">
              <button type="button" className="btn btn-fill" onClick={() => { setQuery(""); setFilter("all"); }}>clear filters</button>
            </div>}
          </div>
        : <ul aria-label="Saved prompts">
            {entries.map((entry, index) => {
              const day = dayLabel(entry.createdAt);
              const heading = day !== lastDay ? <li className="row cap" aria-hidden="true">{day}</li> : null;
              lastDay = day;
              const open = openId === entry.id;
              const item = entry.kind === "prompt" ? entry.item : null;
              const run = item ? reruns[item.org_prompt_id] : undefined;
              const prompt = promptText(entry);
              const optimized = item?.optimized_prompt_txt;
              const hasRewrite = optimized && optimized !== prompt;
              const showChanges = showChangesFor === entry.id;
              const usedClean = item && cleanIds?.has(item.org_prompt_id);
              const entryPrefix = entry.kind === "audit" ? "Audit · " : usedClean ? "Clean · " : "";
              const percent = item?.percent_saved;
              if (deleteSelection) {
                const checked = deleteSelection.has(entry.id);
                return <li key={entry.id} style={{ display: "contents" }}>
                  {heading}
                  <label className={`li activity-delete-entry${checked ? " li-open" : ""}`}>
                    <input type="checkbox" checked={checked} onChange={(event) => markForDeletion(entry.id, event.target.checked)} />
                    <span className="li-time">{timeLabel(entry.createdAt)}</span>
                    <span className="li-text">{entryPrefix}{firstLine(prompt)}</span>
                  </label>
                </li>;
              }
              return <li key={entry.id} style={{ display: "contents" }}>
                {heading}
                <button type="button" className={`li${open || index === selected ? " li-open" : ""}`} aria-expanded={open}
                  aria-current={index === selected ? "true" : undefined}
                  onClick={() => { setSelected(index); setOpenId(open ? null : entry.id); }}>
                  <span className="li-time">{timeLabel(entry.createdAt)}</span>
                  <span className="li-text">
                    {open && hasRewrite ? <DiffText as="span" original={prompt} result={optimized} showRemoved={showChanges} />
                      : `${entryPrefix}${open ? prompt : firstLine(prompt)}`}
                  </span>
                  <span className="li-v">{typeof percent === "number" && percent > 0 ? `−${Math.round(percent)}%` : "—"}</span>
                </button>
                {open && item && <div className="row">
                  <p className="meta num">
                    {typeof item.org_prompt_tokens === "number" ? `${formatTokens(item.org_prompt_tokens)} → ${formatTokens(item.optimized_prompt_tokens ?? item.org_prompt_tokens)} tokens` : "Tokens not recorded"}
                    {` · ${(item.target || "chatgpt").toUpperCase()}`}
                    {usedClean && " · Clean"}
                  </p>
                  {Boolean(item.audit_issues?.length) && <ul className="findings">
                    {item.audit_issues?.slice(0, 3).map((issue, issueIndex) => <li key={issueIndex}><span>—</span><span>{issue}</span></li>)}
                  </ul>}
                  <div className="btns history-actions">
                    <button type="button" className="btn" onClick={() => void copy(item.optimized_prompt_txt ?? item.org_prompt_txt)}>copy <span className="key">C</span></button>
                    <button type="button" className="btn" disabled={run?.status === "running"}
                      onClick={() => void rerun(item)}>rerun <span className="key">R</span></button>
                    {hasRewrite && <div className="history-diff-switch" title="Show removed text">
                      <span aria-hidden="true">Changes</span>
                      <OnOff label="Show removed text" value={showChanges}
                        onChange={(enabled) => setShowChangesFor(enabled ? entry.id : null)} />
                    </div>}
                  </div>
                  <button type="button" className="link" onClick={() => setDetailsId(item.org_prompt_id)}>details › <span className="key">D</span></button>
                  {run?.status === "running" && <p className="working" role="status">{STAGE_MESSAGES[run.stage ?? ""]?.toLowerCase() ?? "making clearer"}</p>}
                  {run?.status === "error" && <p className="b" role="alert">{run.message}</p>}
                  {run?.status === "complete" && <div className="box">
                    <p className="cap">rerun result</p>
                    <p className="result-prompt">{run.result.finalPrompt}</p>
                    <div className="btns"><button type="button" className="btn" onClick={() => void copy(run.result.finalPrompt)}>copy new result</button></div>
                  </div>}
                </div>}
                {open && entry.kind === "audit" && <div className="row">
                  <AuditFindings result={entry.audit.result} />
                  <div className="btns">
                    <button type="button" className="btn" onClick={() => void copy(entry.audit.prompt)}>copy</button>
                  </div>
                </div>}
              </li>;
            })}
          </ul>}

      {detailsItem && <PromptDetails item={detailsItem} rerunning={reruns[detailsItem.org_prompt_id]?.status === "running"}
        onClose={() => setDetailsId(null)} onCopy={(text) => void copy(text)} onInsert={(target, text) => void insert(target, text)}
        onRerun={() => {
          setDetailsId(null);
          void rerun(detailsItem);
        }} />}

      {pending && <div className="toast" role="status">
        <span>{isDeleting ? "Deleting" : "Marked for deletion"} · {pending.size} {pending.size === 1 ? "entry" : "entries"}</span>
        {!isDeleting && <button type="button" onClick={undo}>Undo</button>}
      </div>}
      {notice && !pending && <div className="toast" role="status">
        <span>{notice}</span>
        <button type="button" onClick={() => setNotice("")}>OK</button>
      </div>}
    </main>
  );
}
