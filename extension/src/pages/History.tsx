import { useEffect, useId, useRef, useState } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import type { PromptActivity } from "../types";
import ValidationScore from "../components/ValidationScore";
import RemovedPromptText from "../components/RemovedPromptText";
import DetailsHeader from "../components/DetailsHeader";
import { autoApplyResult, prepareAutoApply } from "../autoApply";
import { loadAuditHistory, removeAuditHistory, type SavedAudit } from "../auditHistory";
import { deleteSelectedHistory, type HistoryDeleteTarget } from "../historyDeletion";
import AuditFindings from "../components/AuditFindings";
import AuditSummary from "../components/AuditSummary";
import { rerunHistoryPrompt } from "../historyRerun";
import { optimizationMessage, clarifyingQuestions, STAGE_MESSAGES, type OrchestrationResponse } from "../orchestrator";
import { filterHistoryEntries, type HistoryFilterType } from "../historyFilters";

type HistoryEntry =
  | { kind: "prompt"; id: string; createdAt: string; item: PromptActivity }
  | { kind: "audit"; id: string; createdAt: string; audit: SavedAudit };

type SavedValidation = {
  passed?: boolean;
  pass?: boolean;
  score: number;
  reasoning: string;
  react_trace?: string;
};

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function formatTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function formatSavings(item: PromptActivity): string {
  const saved = item.tokens_saved ?? 0;
  const percent = (item.percent_saved ?? 0).toFixed(1);
  return `${saved} tokens saved · ${percent}% reduction`;
}

function promptSummary(item: PromptActivity): string {
  return summarizePrompt(item.optimized_prompt_txt ?? item.org_prompt_txt);
}

function summarizePrompt(prompt: string): string {
  const compact = prompt.replace(/\s+/g, " ").trim();
  const firstSentence = compact.split(/(?<=[.!?])\s+/)[0] || compact;
  return firstSentence.length > 100 ? `${firstSentence.slice(0, 97).trimEnd()}…` : firstSentence;
}

function dateOnly(value: string | Date): Date {
  const date = new Date(value);
  date.setHours(0, 0, 0, 0);
  return date;
}

function dateId(date: Date): string {
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

function formatDay(date: Date): string {
  const today = dateOnly(new Date());
  const targetDay = dateOnly(date);
  const dayOffset = Math.round((targetDay.getTime() - today.getTime()) / 86_400_000);
  const dateLabel = date.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
  if (dayOffset === 0) return `Today · ${dateLabel}`;
  if (dayOffset === 1) return `Tomorrow · ${dateLabel}`;
  return dateLabel;
}

function formatWeek(start: Date): string {
  const end = new Date(start);
  end.setDate(end.getDate() + 6);
  const startLabel = start.toLocaleDateString([], { month: "short", day: "numeric" });
  const endLabel = end.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  return `Week of ${startLabel} – ${endLabel}`;
}

export default function History() {
  const { userId } = useAuth();
  const api = useApi();
  const runOrchestrator = useOrchestrator();
  const [records, setRecords] = useState<PromptActivity[]>([]);
  const [auditHistory, setAuditHistory] = useState<{ userId: string; records: SavedAudit[] } | null>(null);
  const [auditHistoryError, setAuditHistoryError] = useState("");
  const [auditHistoryLoading, setAuditHistoryLoading] = useState(true);
  const [selectedAudit, setSelectedAudit] = useState<SavedAudit | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [deletingEntryId, setDeletingEntryId] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<{ id: string; message: string } | null>(null);
  const [deleteMessage, setDeleteMessage] = useState("");
  const refreshVersion = useRef(0);
  const [selectedPrompt, setSelectedPrompt] = useState<PromptActivity | null>(null);
  const [openHistoryId, setOpenHistoryId] = useState<string | null>(null);
  const [savedValidations, setSavedValidations] = useState<SavedValidation[]>([]);
  const [detailsLoading, setDetailsLoading] = useState(false);
  const [detailsError, setDetailsError] = useState("");
  const [reruns, setReruns] = useState<Record<number, { loading: boolean; stage?: string; result?: OrchestrationResponse; error?: string; applyMessage?: string | null }>>({});
  const [copiedText, setCopiedText] = useState("");
  const [filterType, setFilterType] = useState<HistoryFilterType>("all");
  const [filterFrom, setFilterFrom] = useState("");
  const [filterTo, setFilterTo] = useState("");
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filterPopupId = useId();
  const filterHeadingId = useId();
  const auditRecords = auditHistory && auditHistory.userId === userId ? auditHistory.records : [];
  const isHistoryLoading = isLoading || auditHistoryLoading;
  const historyCount = records.length + auditRecords.length;
  const isDeleting = deletingEntryId !== null;
  const hasFilters = filterType !== "all" || filterFrom !== "" || filterTo !== "";
  const activeFilterCount = Number(filterType !== "all") + Number(filterFrom !== "") + Number(filterTo !== "");

  function clearFilters() {
    setFilterType("all");
    setFilterFrom("");
    setFilterTo("");
  }

  useEffect(() => {
    let active = true;
    function refreshHistory() {
      const version = ++refreshVersion.current;
      const isCurrent = () => active && version === refreshVersion.current;
      if (userId) {
        setAuditHistoryLoading(true);
        loadAuditHistory(userId)
          .then((audits) => {
            if (isCurrent()) {
              setAuditHistory({ userId, records: audits });
              setAuditHistoryError("");
            }
          })
          .catch(() => { if (isCurrent()) setAuditHistoryError("Could not load local audit history."); })
          .finally(() => { if (isCurrent()) setAuditHistoryLoading(false); });
      } else {
        setAuditHistory(null);
        setAuditHistoryLoading(false);
      }
      api("/prompt-w-optimized")
        .then((data: PromptActivity[]) => {
        if (isCurrent()) {
          setLoadError("");
          setRecords([...data].sort((a, b) =>
            new Date(b.org_prompt_input_time).getTime() - new Date(a.org_prompt_input_time).getTime(),
          ));
        }
      })
      .catch((error: unknown) => {
        if (isCurrent()) setLoadError(error instanceof Error ? error.message : "Could not load history.");
      })
      .finally(() => {
        if (isCurrent()) setIsLoading(false);
      });
    }

    refreshHistory();
    window.addEventListener("prompt-history-updated", refreshHistory);

    return () => {
      active = false;
      window.removeEventListener("prompt-history-updated", refreshHistory);
    };
  }, [api, userId]);

  async function deleteEntry(entry: HistoryEntry) {
    if (isDeleting || !userId) return;
    const label = entry.kind === "audit" ? "audit" : "conversation";
    if (!window.confirm(`Delete this ${label} from History? This cannot be undone.`)) return;
    const target: HistoryDeleteTarget = entry.kind === "audit"
      ? { kind: "audit", id: entry.id, auditId: entry.audit.id }
      : { kind: "prompt", id: entry.id, promptId: entry.item.org_prompt_id };

    setDeletingEntryId(entry.id);
    refreshVersion.current += 1;
    setDeleteError(null);
    setDeleteMessage("");
    try {
      const result = await deleteSelectedHistory([target], api, (ids) => removeAuditHistory(userId, ids));
      if (!result.deletedIds.includes(entry.id)) throw new Error("Deletion failed");
      if (entry.kind === "audit") {
        setAuditHistory((current) => current?.userId === userId
          ? { ...current, records: current.records.filter((audit) => audit.id !== entry.audit.id) } : current);
        setSelectedAudit((current) => current?.ownerId === userId && current.id === entry.audit.id ? null : current);
      } else {
        setRecords((current) => current.filter((item) => item.org_prompt_id !== entry.item.org_prompt_id));
        setSelectedPrompt((current) => current?.org_prompt_id === entry.item.org_prompt_id ? null : current);
      }
      setOpenHistoryId((current) => current === entry.id ? null : current);
      setDeleteMessage(entry.kind === "audit" ? "Audit deleted from History." : "Conversation deleted from History.");
    } catch {
      setDeleteError({ id: entry.id, message: `Could not delete this ${label}. Please try again.` });
    } finally {
      setDeletingEntryId(null);
      window.dispatchEvent(new Event("prompt-history-updated"));
    }
  }

  async function openDetails(item: PromptActivity) {
    setSelectedPrompt(item);
    setSavedValidations([]);
    setDetailsError("");
    setDetailsLoading(false);
    if (!item.optimized_prompt_id) {
      return;
    }

    setDetailsLoading(true);
    try {
      const validations = await api(`/validations?optimized_prompt_id=${item.optimized_prompt_id}`) as SavedValidation[];
      setSavedValidations(validations ?? []);
    } catch (error) {
      setDetailsError(error instanceof Error ? error.message : "Could not load saved validator findings.");
    } finally {
      setDetailsLoading(false);
    }
  }

  async function rerunPrompt(item: PromptActivity) {
    if (isDeleting || reruns[item.org_prompt_id]?.loading) return;
    setReruns((current) => ({ ...current, [item.org_prompt_id]: { loading: true } }));
    try {
      const promptSource = await prepareAutoApply(item.target || "chatgpt");
      const result = await rerunHistoryPrompt(item, runOrchestrator, (stage) => setReruns((current) => ({
        ...current, [item.org_prompt_id]: { ...current[item.org_prompt_id], loading: true, stage },
      })));
      const applied = clarifyingQuestions(result).length > 0 ? { message: null }
        : await autoApplyResult(promptSource, result, item.target || "chatgpt");
      setReruns((current) => ({ ...current, [item.org_prompt_id]: { loading: false, result, applyMessage: applied.message } }));
      window.dispatchEvent(new Event("prompt-history-updated"));
    } catch (error) {
      setReruns((current) => ({
        ...current,
        [item.org_prompt_id]: {
          loading: false,
          error: error instanceof Error ? error.message : "Could not rerun this prompt.",
        },
      }));
    }
  }

  async function copyText(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedText(label);
      window.setTimeout(() => setCopiedText((current) => current === label ? "" : current), 1800);
    } catch {
      setCopiedText(`failed-${label}`);
    }
  }

  if (selectedAudit && selectedAudit.ownerId === userId) {
    return <main className="Board1 optimization-details">
      <DetailsHeader title="Audit details" onBack={() => setSelectedAudit(null)} />
      <section className="details-section details-section-original">
        <h3>Your prompt</h3>
        <p className="details-prompt">{selectedAudit.prompt}</p>
      </section>
      <section className="details-section details-section-auditor">
        <h3>Auditor</h3>
        <AuditFindings result={selectedAudit.result} />
      </section>
    </main>;
  }

  if (selectedPrompt) {
    return (
      <main className="Board1 optimization-details">
        <DetailsHeader title="Prompt details" onBack={() => setSelectedPrompt(null)} />
        <section className="details-section details-section-original">
          <h3>Your prompt</h3>
          <p className="details-prompt">{selectedPrompt.org_prompt_txt}</p>
        </section>
        {(selectedPrompt.severity || typeof selectedPrompt.org_prompt_tokens === "number"
          || selectedPrompt.org_prompt_txt !== (selectedPrompt.optimized_prompt_txt ?? selectedPrompt.org_prompt_txt)) && <section className="details-section details-section-auditor">
          <h3>Auditor</h3>
          {selectedPrompt.severity && <p>Severity: {selectedPrompt.severity}</p>}
          {typeof selectedPrompt.org_prompt_tokens === "number" && <p>Original prompt: {selectedPrompt.org_prompt_tokens} tokens</p>}
          <RemovedPromptText original={selectedPrompt.org_prompt_txt} result={selectedPrompt.optimized_prompt_txt ?? selectedPrompt.org_prompt_txt} />
        </section>}
        {(typeof selectedPrompt.tokens_saved === "number" || typeof selectedPrompt.org_prompt_tokens === "number") && <section className="details-section details-section-optimizer">
          <div className="optimizer-section-heading"><h3>Optimizer</h3></div>
          {typeof selectedPrompt.tokens_saved === "number" && <div className="optimizer-savings">
            <div><span>Tokens saved</span><strong>{selectedPrompt.tokens_saved.toLocaleString()}</strong></div>
            {typeof selectedPrompt.percent_saved === "number" && <span className="optimizer-reduction">{selectedPrompt.percent_saved.toFixed(1)}% reduction</span>}
          </div>}
          {typeof selectedPrompt.org_prompt_tokens === "number" && <div className="optimizer-token-comparison" role="group" aria-label="Token comparison">
            <dl><dt>Original</dt><dd>{selectedPrompt.org_prompt_tokens.toLocaleString()} <small>tokens</small></dd></dl>
            <span aria-hidden="true">→</span>
            <dl><dt>Optimized</dt><dd>{(selectedPrompt.optimized_prompt_tokens ?? selectedPrompt.org_prompt_tokens).toLocaleString()} <small>tokens</small></dd></dl>
          </div>}
        </section>}
        {(savedValidations.length > 0 || detailsLoading || detailsError) && <section className="details-section details-section-validator">
          <h3>Validator</h3>
          {savedValidations.map((validation, index) => (
            <div className="details-attempt" key={index}>
              <strong>{(validation.passed ?? validation.pass) ? "Passed" : "Did not pass"}</strong>
              <ValidationScore score={validation.score} passed={validation.passed ?? validation.pass} />
              <p>{validation.reasoning}</p>
              {validation.react_trace ? <details><summary>Full validation review</summary><p className="details-prompt">{validation.react_trace}</p></details> : null}
            </div>
          ))}
          {detailsLoading && <p role="status">Loading validation findings…</p>}
          {detailsError && <p role="alert">{detailsError}</p>}
        </section>}
        <section className="details-section details-section-result">
          <h3>Saved result</h3>
          <p className="details-prompt">{selectedPrompt.optimized_prompt_txt ?? selectedPrompt.org_prompt_txt}</p>
        </section>
      </main>
    );
  }

  const entries: HistoryEntry[] = [
    ...records.map((item): HistoryEntry => ({ kind: "prompt", id: `prompt-${item.org_prompt_id}`, createdAt: item.org_prompt_input_time, item })),
    ...auditRecords.map((audit): HistoryEntry => ({ kind: "audit", id: `audit-${audit.id}`, createdAt: audit.createdAt, audit })),
  ];
  entries.sort((a, b) => {
    const aTime = Date.parse(a.createdAt);
    const bTime = Date.parse(b.createdAt);
    if (!Number.isFinite(aTime)) return Number.isFinite(bTime) ? 1 : 0;
    if (!Number.isFinite(bTime)) return -1;
    return bTime - aTime;
  });
  const filtered = filterHistoryEntries(entries, { type: filterType, from: filterFrom, to: filterTo });
  const weeks = new Map<string, { start: Date | null; days: Map<string, { date: Date | null; entries: HistoryEntry[] }> }>();
  filtered.entries.forEach((entry) => {
    const date = dateOnly(entry.createdAt);
    if (Number.isNaN(date.getTime())) {
      const undated = weeks.get("undated")?.days.get("undated");
      if (undated) undated.entries.push(entry);
      else weeks.set("undated", { start: null, days: new Map([["undated", { date: null, entries: [entry] }]]) });
      return;
    }
    const weekStart = new Date(date);
    weekStart.setDate(weekStart.getDate() - weekStart.getDay());
    const weekKey = dateId(weekStart);
    let week = weeks.get(weekKey);
    if (!week) {
      week = { start: weekStart, days: new Map() };
      weeks.set(weekKey, week);
    }
    const dayKey = dateId(date);
    let day = week.days.get(dayKey);
    if (!day) {
      day = { date, entries: [] };
      week.days.set(dayKey, day);
    }
    day.entries.push(entry);
  });

  return (
    <main className="Board1 history-page">
      <header className="history-heading">
        <h4>Saved history</h4>
        <button type="button" className="history-filter-trigger"
          popoverTarget={filterPopupId} aria-haspopup="dialog" aria-expanded={filtersOpen}
          aria-controls={filterPopupId}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
            <path d="M4 7h16M7 12h10M10 17h4" strokeLinecap="round" />
          </svg>
          Filters
          {activeFilterCount > 0 && <span className="history-filter-badge" aria-label={`${activeFilterCount} active filters`}>{activeFilterCount}</span>}
        </button>
      </header>

      <section className="history-filter-panel" id={filterPopupId} popover="auto"
        role="dialog" aria-labelledby={filterHeadingId}
        onToggle={(event) => setFiltersOpen(event.newState === "open")}>
        <div className="history-filter-heading">
          <h5 id={filterHeadingId}>Filter history</h5>
          <button type="button" className="history-filter-done"
            popoverTarget={filterPopupId} popoverTargetAction="hide">Done</button>
        </div>
        <div className="history-filter-types" role="group" aria-label="History type">
          {([ ["all", "All"], ["audits", "Audits"], ["optimizations", "Optimizations"] ] as const).map(([value, label]) => (
            <button key={value} type="button" className="history-filter-type"
              aria-pressed={filterType === value} autoFocus={filterType === value}
              onClick={() => setFilterType(value)}>{label}</button>
          ))}
        </div>
        <div className="history-filter-dates">
          <label className="history-filter-date" htmlFor="history-filter-from">From
            <input id="history-filter-from" type="date" value={filterFrom}
              aria-describedby={filtered.error ? "history-filter-help history-filter-error" : "history-filter-help"}
              aria-invalid={!!filtered.error} onChange={(event) => setFilterFrom(event.target.value)} />
          </label>
          <label className="history-filter-date" htmlFor="history-filter-to">To
            <input id="history-filter-to" type="date" value={filterTo}
              aria-describedby={filtered.error ? "history-filter-help history-filter-error" : "history-filter-help"}
              aria-invalid={!!filtered.error} onChange={(event) => setFilterTo(event.target.value)} />
          </label>
        </div>
        <p className="history-filter-help" id="history-filter-help">Local dates. Optimizations includes attempts that kept the original.</p>
        {filtered.error && <p className="history-filter-error" id="history-filter-error" role="alert">{filtered.error}</p>}
        <div className="history-filter-footer">
          {!isHistoryLoading && !filtered.error && historyCount > 0 && <p className="history-filter-count" role="status">
            {hasFilters ? `${filtered.entries.length} of ${historyCount}` : historyCount} saved {historyCount === 1 ? "entry" : "entries"}
          </p>}
          <button type="button" className="history-filter-clear" disabled={!hasFilters} onClick={clearFilters}>Clear filters</button>
        </div>
      </section>

      {!isHistoryLoading && historyCount > 0 && !filtered.error && <p className="history-overview">
        {hasFilters ? `${filtered.entries.length} of ${historyCount}` : historyCount} saved {historyCount === 1 ? "entry" : "entries"}
      </p>}
      {filtered.error && !filtersOpen && <p className="history-filter-error" role="alert">{filtered.error}</p>}

      {isHistoryLoading && <p role="status">Loading history…</p>}
      {loadError && <p role="alert">Could not load history: {loadError}</p>}
      {auditHistoryError && <p role="alert">{auditHistoryError}</p>}
      {deleteMessage && <p role="status">{deleteMessage}</p>}
      {!isHistoryLoading && !loadError && !auditHistoryError && historyCount === 0 && <p>No saved prompts yet.</p>}
      {!isHistoryLoading && !loadError && !auditHistoryError && historyCount > 0 && !filtered.error && filtered.entries.length === 0 && (
        <p className="history-filter-empty" role="status">No saved prompts match these filters. Change the dates or type, or clear filters to see all entries.</p>
      )}

      <section className="history-conversations" aria-label="Saved prompt conversations">
        {[...weeks.entries()].map(([weekKey, week]) => (
          <section className="history-week" key={weekKey}>
            <h5 className="history-week-heading">{week.start ? formatWeek(week.start) : "Date unavailable"}</h5>
            {[...week.days.entries()].map(([dayKey, day]) => (
              <section className="history-day" key={dayKey}>
                {day.date && <h6 className="history-day-heading">{formatDay(day.date)}</h6>}
                {day.entries.map((entry) => {
                  if (entry.kind === "audit") {
                    const audit = entry.audit;
                    return <details className="history-item history-item-audit" key={entry.id}
                      open={openHistoryId === entry.id}
                      onToggle={(event) => {
                        if (event.currentTarget.open && openHistoryId !== entry.id) setOpenHistoryId(entry.id);
                        else if (!event.currentTarget.open && openHistoryId === entry.id) setOpenHistoryId(null);
                      }}>
                      <summary className="history-item-summary">
                        <div className="history-item-header">
                          <span className="history-entry-type history-audit-status">Audit</span>
                          <span className="history-entry-time"><time dateTime={audit.createdAt} title={formatDate(audit.createdAt)}>{formatTime(audit.createdAt)}</time><span className="history-entry-chevron" aria-hidden="true">⌄</span></span>
                        </div>
                        <p className="history-preview history-audit-preview">{summarizePrompt(audit.prompt)}</p>
                        <span className="history-token-count">{audit.result.auditResult.token_count.toLocaleString()} tokens audited · {audit.result.auditResult.issues.length} flagged</span>
                      </summary>
                      <div className="history-expanded-content">
                        <AuditFindings result={audit.result} />
                        <div className="history-actions">
                          <button type="button" className="history-action-button" onClick={() => void copyText(audit.prompt, entry.id)}>
                            Copy prompt
                          </button>
                          <button type="button" className="history-action-button history-delete-button"
                            disabled={isDeleting || !userId} aria-label={`Delete audit: ${summarizePrompt(audit.prompt)}`}
                            onClick={() => void deleteEntry(entry)}>
                            {deletingEntryId === entry.id ? "Deleting…" : "Delete"}
                          </button>
                        </div>
                        <button type="button" className="history-action-button history-details-button" disabled={isDeleting} onClick={() => setSelectedAudit(audit)}>
                          View audit details
                        </button>
                        {deleteError?.id === entry.id && <p className="history-action-error" role="alert">{deleteError.message}</p>}
                        {copiedText === entry.id && <small role="status">Prompt copied.</small>}
                        {copiedText === `failed-${entry.id}` && <small role="alert">Copy failed. Allow clipboard access and try again.</small>}
                      </div>
                    </details>;
                  }
                  const item = entry.item;
                  const hasRewrite = Boolean(item.optimized_prompt_txt && item.optimized_prompt_txt !== item.org_prompt_txt);
                  const rerun = reruns[item.org_prompt_id];
                  const rerunResult = rerun?.result;
                  const rerunQuestions = rerunResult ? clarifyingQuestions(rerunResult) : [];
                  return (
                  <details
                    className={hasRewrite ? "history-item history-item-optimized" : "history-item history-item-original"}
                    key={entry.id}
                    open={openHistoryId === entry.id}
                    onToggle={(event) => {
                      if (event.currentTarget.open && openHistoryId !== entry.id) {
                        setOpenHistoryId(entry.id);
                      } else if (!event.currentTarget.open && openHistoryId === entry.id) {
                        setOpenHistoryId(null);
                      }
                    }}
                  >
                    <summary className="history-item-summary">
                      <div className="history-item-header">
                        <span className="history-entry-type">{hasRewrite ? "Optimized" : "Original kept"}</span>
                        <span className="history-entry-time"><time dateTime={item.org_prompt_input_time} title={formatDate(item.org_prompt_input_time)}>{formatTime(item.org_prompt_input_time)}</time><span className="history-entry-chevron" aria-hidden="true">⌄</span></span>
                      </div>
                      <p className={`history-preview ${hasRewrite ? "history-optimized-preview" : "history-unoptimized-preview"}`}>
                        {promptSummary(item)}
                      </p>
                      <span className="history-token-count">{formatSavings(item)}</span>
                    </summary>
                    <div className="history-expanded-content">
                      <div className="history-full-optimized">
                        <span className="history-message-label">{hasRewrite ? "Optimized prompt" : "Original prompt kept"}</span>
                        <p>{item.optimized_prompt_txt ?? item.org_prompt_txt}</p>
                      </div>
                      {item.optimized_prompt_txt && item.optimized_prompt_txt !== item.org_prompt_txt && <details className="history-original-prompt">
                        <summary>Original prompt <span>{item.org_prompt_tokens ?? 0} tokens</span></summary>
                        <p>{item.org_prompt_txt}</p>
                      </details>}
                      <div className="history-actions">
                        <button type="button" className="history-action-button" onClick={() => void copyText(item.org_prompt_txt, `original-${item.org_prompt_id}`)}>
                          Copy original
                        </button>
                        <button type="button" className="history-action-button" onClick={() => void copyText(item.optimized_prompt_txt ?? item.org_prompt_txt, `result-${item.org_prompt_id}`)}>
                          Copy result
                        </button>
                        <button type="button" className="history-action-button history-delete-button"
                          disabled={isDeleting || !userId} aria-label={`Delete conversation: ${promptSummary(item)}`}
                          onClick={() => void deleteEntry(entry)}>
                          {deletingEntryId === entry.id ? "Deleting…" : "Delete"}
                        </button>
                        <button
                          type="button"
                          className="history-action-button history-rerun-button"
                          title="Rerun full optimization"
                          aria-label="Rerun full optimization"
                          onClick={() => void rerunPrompt(item)}
                          disabled={rerun?.loading || isDeleting}
                        >
                          {rerun?.loading ? "Rerunning…" : "Rerun"}
                        </button>
                      </div>
                      <button type="button" className="history-action-button history-details-button" disabled={isDeleting} onClick={() => void openDetails(item)}>
                        View details
                      </button>
                      {rerun?.loading && <p className="progress" role="status"><span className="spinner" aria-hidden="true" />
                        {STAGE_MESSAGES[rerun.stage ?? ""] ?? "Rerunning optimization…"}
                      </p>}
                      {deleteError?.id === entry.id && <p className="history-action-error" role="alert">{deleteError.message}</p>}
                      {copiedText.startsWith(`original-${item.org_prompt_id}`) && <small role="status">Original prompt copied.</small>}
                      {copiedText.startsWith(`result-${item.org_prompt_id}`) && <small role="status">Result copied.</small>}
                      {(copiedText === `failed-original-${item.org_prompt_id}` || copiedText === `failed-result-${item.org_prompt_id}`) && <small role="alert">Copy failed. Allow clipboard access and try again.</small>}
                      {rerun?.error && <p className="history-action-error" role="alert">{rerun.error}</p>}
                      {rerunResult && (
                        <div className="history-rerun-result">
                          <span className="history-message-label">New optimization result</span>
                          <button type="button" className="history-action-button" onClick={() => void copyText(rerunResult.finalPrompt, `rerun-${item.org_prompt_id}`)}>Copy new result</button>
                          <p>{rerunResult.finalPrompt}</p>
                          <small>
                            {rerunQuestions.length > 0 ? "More details are needed before continuing."
                              : rerunResult.error ? optimizationMessage(rerunResult) : rerunResult.wasOptimized
                              ? `${rerunResult.tokensSaved ?? 0} tokens saved`
                              : optimizationMessage(rerunResult)}
                          </small>
                          <AuditSummary audit={rerunResult.auditResult} />
                          {rerunQuestions.length > 0 && <div>
                            <strong>Clarification questions</strong>
                            <ul>{rerunQuestions.map((question) => <li key={question}>{question}</li>)}</ul>
                            <p>Add these details to the prompt in Chatbox before optimizing it again.</p>
                          </div>}
                          {rerun?.applyMessage && <p role="status">{rerun.applyMessage}</p>}
                          {copiedText === `rerun-${item.org_prompt_id}` && <small role="status">New result copied.</small>}
                          {copiedText === `failed-rerun-${item.org_prompt_id}` && <small role="alert">Copy failed. Allow clipboard access and try again.</small>}
                        </div>
                      )}
                    </div>
                  </details>
                );})}
              </section>
            ))}
          </section>
        ))}
      </section>
    </main>
  );
}
