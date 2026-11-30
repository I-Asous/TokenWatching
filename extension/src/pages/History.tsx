import { useId, useRef, useState, type ToggleEvent } from "react";
import { useApi } from "../api";
import type { PromptActivity } from "../types";
import DetailsHeader from "../components/DetailsHeader";
import HistoryPromptDetails from "../components/HistoryPromptDetails";
import { removeAuditHistory, type SavedAudit } from "../auditHistory";
import { deleteSelectedHistory, type HistoryDeleteTarget } from "../historyDeletion";
import AuditFindings from "../components/AuditFindings";
import { filterHistoryEntries, type HistoryFilterType } from "../historyFilters";
import type { HistoryData } from "../hooks/useHistoryData";

type HistoryEntry =
  | { kind: "prompt"; id: string; createdAt: string; item: PromptActivity }
  | { kind: "audit"; id: string; createdAt: string; audit: SavedAudit };

const ENTRY_LABELS = { optimized: "Optimized", audit: "Audited", original: "Original kept" };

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

function normalizeSearch(text: string): string {
  return text.trim().replace(/\s+/g, " ").toLowerCase();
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

export default function History({ userId, history, onReoptimize }: {
  userId: string; history: HistoryData; onReoptimize: (item: PromptActivity) => void;
}) {
  const api = useApi();
  const { records, auditRecords, isHistoryLoading, loadError, auditHistoryError, removeEntries } = history;
  const [selectedAudit, setSelectedAudit] = useState<SavedAudit | null>(null);
  const [selectedEntryIds, setSelectedEntryIds] = useState<Set<string> | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [deleteMessage, setDeleteMessage] = useState("");
  const [openHistoryId, setOpenHistoryId] = useState<string | null>(null);
  const [copiedText, setCopiedText] = useState("");
  const [filterType, setFilterType] = useState<HistoryFilterType>("all");
  const [filterFrom, setFilterFrom] = useState("");
  const [filterTo, setFilterTo] = useState("");
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [searchText, setSearchText] = useState("");
  const searchInput = useRef<HTMLInputElement>(null);
  const filterPopupId = useId();
  const filterHeadingId = useId();
  const historyCount = records.length + auditRecords.length;
  const isSelecting = selectedEntryIds !== null;
  const hasFilters = filterType !== "all" || filterFrom !== "" || filterTo !== "";
  const activeFilterCount = Number(filterType !== "all") + Number(filterFrom !== "") + Number(filterTo !== "");

  function clearFilters() {
    setFilterType("all");
    setFilterFrom("");
    setFilterTo("");
  }

  function toggleHistoryEntry(id: string, event: ToggleEvent<HTMLDetailsElement>) {
    if (event.target !== event.currentTarget) return;
    const open = event.currentTarget.open;
    setOpenHistoryId((current) => open ? id : current === id ? null : current);
  }

  function toggleEntrySelection(id: string, checked: boolean) {
    setSelectedEntryIds((current) => {
      if (!current) return current;
      const next = new Set(current);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  async function deleteEntries(selected: HistoryEntry[]) {
    if (isDeleting || selected.length === 0) return;
    const label = selected.length === 1 ? "1 selected entry" : `${selected.length} selected entries`;
    if (!window.confirm(`Delete ${label} from History? This cannot be undone.`)) return;
    const targets = selected.map((entry): HistoryDeleteTarget => entry.kind === "audit"
      ? { kind: "audit", id: entry.id, auditId: entry.audit.id }
      : { kind: "prompt", id: entry.id, promptId: entry.item.org_prompt_id });

    setIsDeleting(true);
    setDeleteError("");
    setDeleteMessage("");
    try {
      const { deletedIds, failedIds } = await deleteSelectedHistory(targets, api, (ids) => removeAuditHistory(userId, ids));
      if (deletedIds.length > 0) {
        removeEntries(new Set(deletedIds));
        setDeleteMessage(deletedIds.length === 1 ? "1 entry deleted." : `${deletedIds.length} entries deleted.`);
      }
      setSelectedEntryIds(failedIds.length > 0 ? new Set(failedIds) : null);
      if (failedIds.length > 0) {
        const failedLabel = failedIds.length === 1 ? "1 entry" : `${failedIds.length} entries`;
        setDeleteError(`Could not delete ${failedLabel}. Please try again.`);
      }
    } catch {
      setDeleteError("Could not delete the selected entries. Please try again.");
    } finally {
      setIsDeleting(false);
      window.dispatchEvent(new Event("prompt-history-updated"));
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
    return <section className="Board1 optimization-details" aria-label="Audit details">
      <DetailsHeader title="Audit details" onBack={() => setSelectedAudit(null)} />
      <section className="details-section details-section-original">
        <h3>Your prompt</h3>
        <p className="details-prompt">{selectedAudit.prompt}</p>
      </section>
      <section className="details-section details-section-auditor">
        <h3>Audit findings</h3>
        <AuditFindings result={selectedAudit.result} />
      </section>
    </section>;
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
  const query = normalizeSearch(searchText);
  const visibleEntries = query ? filtered.entries.filter((entry) => {
    const prompts = entry.kind === "audit" ? [entry.audit.prompt] : [entry.item.org_prompt_txt, entry.item.optimized_prompt_txt];
    return prompts.some((prompt) => prompt && normalizeSearch(prompt).includes(query));
  }) : filtered.entries;
  const selectedEntries = visibleEntries.filter((entry) => selectedEntryIds?.has(entry.id));
  const weeks = new Map<string, { start: Date | null; days: Map<string, { date: Date | null; entries: HistoryEntry[] }> }>();
  visibleEntries.forEach((entry) => {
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
    <section className="Board1 history-page" aria-labelledby="activity-history-title">
      <h2 className="activity-section-title" id="activity-history-title">History</h2>
      <header className="history-heading">
        <div className="history-search" role="search" aria-label="Saved prompts">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
            <circle cx="10.5" cy="10.5" r="5.5" />
            <path d="m15 15 4 4" strokeLinecap="round" />
          </svg>
          <input ref={searchInput} type="search" aria-label="Search History" placeholder="Search History…"
            value={searchText} disabled={isDeleting} onChange={(event) => setSearchText(event.target.value)} />
          {searchText && <button type="button" aria-label="Clear search" disabled={isDeleting} onClick={() => {
            setSearchText("");
            searchInput.current?.focus();
          }}>×</button>}
        </div>
        <div className="history-toolbar">
          <button type="button" className="history-toolbar-button history-filter-trigger" disabled={isDeleting}
            popoverTarget={filterPopupId} aria-haspopup="dialog" aria-expanded={filtersOpen}
            aria-controls={filterPopupId}>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
              <path d="M4 7h16M7 12h10M10 17h4" strokeLinecap="round" />
            </svg>
            Filters
            {activeFilterCount > 0 && <span className="history-filter-badge" aria-label={`${activeFilterCount} active filters`}>{activeFilterCount}</span>}
          </button>
          <button type="button" className="history-toolbar-button"
            disabled={isDeleting || (!isSelecting && visibleEntries.length === 0)}
            onClick={() => {
              setOpenHistoryId(null);
              setDeleteError("");
              setDeleteMessage("");
              setSelectedEntryIds(isSelecting ? null : new Set());
            }}>
            {isSelecting ? "Cancel" : "Delete"}
          </button>
          {isSelecting && <button type="button" className="history-toolbar-button history-delete-button"
            disabled={isDeleting || selectedEntries.length === 0}
            onClick={() => void deleteEntries(selectedEntries)}>
            {isDeleting ? "Deleting…" : `Delete selected (${selectedEntries.length})`}
          </button>}
        </div>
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
          <button type="button" className="history-filter-clear" disabled={!hasFilters} onClick={clearFilters}>Clear filters</button>
        </div>
      </section>

      {filtered.error && !filtersOpen && <p className="history-filter-error" role="alert">{filtered.error}</p>}

      {isHistoryLoading && historyCount === 0 && <p role="status">Loading history…</p>}
      {loadError && <p role="alert">{records.length > 0 ? "Could not refresh history" : "Could not load history"}: {loadError}</p>}
      {auditHistoryError && <p role="alert">{auditHistoryError}</p>}
      {deleteMessage && <p role="status">{deleteMessage}</p>}
      {deleteError && <p className="history-action-error" role="alert">{deleteError}</p>}
      {!isHistoryLoading && !loadError && !auditHistoryError && historyCount === 0 && <p>No saved prompts yet.</p>}
      {!isHistoryLoading && !loadError && !auditHistoryError && historyCount > 0 && !filtered.error && visibleEntries.length === 0 && (
        <p className="history-filter-empty" role="status">{query
          ? hasFilters ? "No saved prompts match this search and these filters." : "No saved prompts match this search."
          : "No saved prompts match these filters. Change the dates or type, or clear filters to see all entries."}</p>
      )}

      <section className="history-conversations" aria-label="Saved prompt conversations">
        {[...weeks.entries()].map(([weekKey, week]) => (
          <section className="history-week" key={weekKey}>
            {[...week.days.entries()].map(([dayKey, day]) => (
              <section className="history-day" key={dayKey}>
                <h5 className="history-day-heading">{day.date ? formatDay(day.date) : "Date unavailable"}</h5>
                {day.entries.map((entry) => {
                  const isOpen = openHistoryId === entry.id;
                  const hasRewrite = entry.kind === "prompt"
                    && Boolean(entry.item.optimized_prompt_txt && entry.item.optimized_prompt_txt !== entry.item.org_prompt_txt);
                  const entryType = entry.kind === "audit" ? "audit" : hasRewrite ? "optimized" : "original";
                  const itemClass = `history-item history-item-${entryType}`;
                  const badgeClass = entryType === "audit" ? "history-entry-type history-audit-status" : "history-entry-type";
                  const badge = <span className={badgeClass}>{ENTRY_LABELS[entryType]}</span>;
                  if (selectedEntryIds) {
                    const summary = entry.kind === "audit" ? summarizePrompt(entry.audit.prompt) : promptSummary(entry.item);
                    return <label className={`${itemClass} history-select-entry`} key={entry.id}>
                      <input type="checkbox" checked={selectedEntryIds.has(entry.id)} disabled={isDeleting}
                        onChange={(event) => toggleEntrySelection(entry.id, event.target.checked)} />
                      <span className="history-select-preview">
                        <span className="history-item-header">
                          {badge}
                          <time dateTime={entry.createdAt} title={formatDate(entry.createdAt)}>{formatTime(entry.createdAt)}</time>
                        </span>
                        <span className="history-preview">{summary}</span>
                      </span>
                    </label>;
                  }
                  if (entry.kind === "audit") {
                    const audit = entry.audit;
                    return <details className={itemClass} key={entry.id}
                      open={isOpen}
                      onToggle={(event) => toggleHistoryEntry(entry.id, event)}>
                      <summary className="history-item-summary">
                        <div className="history-item-header">
                          {badge}
                          <span className="history-entry-time"><time dateTime={audit.createdAt} title={formatDate(audit.createdAt)}>{formatTime(audit.createdAt)}</time><span className="history-entry-chevron" aria-hidden="true">⌄</span></span>
                        </div>
                        {isOpen && <span className="history-audit-label">Your prompt</span>}
                        <p className="history-preview history-audit-preview">{isOpen ? audit.prompt : summarizePrompt(audit.prompt)}</p>
                        <span className="history-token-count">{audit.result.auditResult.token_count.toLocaleString()} tokens audited · {audit.result.auditResult.issues.length} flagged</span>
                      </summary>
                      {isOpen && <div className="history-expanded-content">
                        <h3 className="history-audit-label">Audit findings</h3>
                        <AuditFindings result={audit.result} />
                        <button type="button" className="history-action-button history-details-button" disabled={isDeleting} onClick={() => setSelectedAudit(audit)}>
                          View audit details
                        </button>
                      </div>}
                    </details>;
                  }
                  const item = entry.item;
                  const result = item.optimized_prompt_txt ?? item.org_prompt_txt;
                  const promptPreview = <>
                    <p className={`history-preview history-prompt-preview ${hasRewrite ? "history-optimized-preview" : "history-unoptimized-preview"}`}>
                      {isOpen ? result : promptSummary(item)}
                    </p>
                    <span className="history-token-count">{formatSavings(item)}</span>
                  </>;
                  return (
                  <details
                    className={itemClass}
                    key={entry.id}
                    open={isOpen}
                    onToggle={(event) => toggleHistoryEntry(entry.id, event)}
                  >
                    <summary className="history-item-summary">
                      <div className="history-item-header">
                        {badge}
                        <span className="history-entry-time"><time dateTime={item.org_prompt_input_time} title={formatDate(item.org_prompt_input_time)}>{formatTime(item.org_prompt_input_time)}</time><span className="history-entry-chevron" aria-hidden="true">⌄</span></span>
                      </div>
                      {(!isOpen || !hasRewrite) && promptPreview}
                    </summary>
                    {isOpen && <div className="history-expanded-content">
                      <div className="history-actions">
                        <button type="button" className="history-action-button" onClick={() => void copyText(result, `result-${item.org_prompt_id}`)}>
                          Copy result
                        </button>
                        <button
                          type="button"
                          className="history-action-button history-rerun-button"
                          title="Reoptimize the original prompt in Home"
                          onClick={() => onReoptimize(item)}
                          disabled={isDeleting}
                        >
                          Reoptimize
                        </button>
                      </div>
                      {copiedText === `result-${item.org_prompt_id}` && <small role="status">Result copied.</small>}
                      {copiedText === `failed-result-${item.org_prompt_id}` && <small role="alert">Copy failed. Allow clipboard access and try again.</small>}
                      {hasRewrite && <>
                        <div>{promptPreview}</div>
                        <details className="history-original-prompt">
                          <summary>Original prompt <span>{item.org_prompt_tokens ?? 0} tokens</span></summary>
                          <p>{item.org_prompt_txt}</p>
                        </details>
                      </>}
                      <HistoryPromptDetails item={item} hasRewrite={hasRewrite} />
                    </div>}
                  </details>
                );})}
              </section>
            ))}
            {week.start && <footer className="history-week-footer">{formatWeek(week.start)}</footer>}
          </section>
        ))}
      </section>
    </section>
  );
}
