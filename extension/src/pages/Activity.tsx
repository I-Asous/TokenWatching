import { useEffect, useRef, useState } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import type { PromptActivity } from "../types";
import AuditIssueChart from "../components/AuditIssueChart";
import AuditFindings from "../components/AuditFindings";
import DiffText from "../components/DiffText";
import PromptDetails from "../components/PromptDetails";
import ExpandableText from "../components/ExpandableText";
import { useAuditIssueStats } from "../hooks/useAuditIssueStats";
import { loadAuditHistory, removeAuditHistory, type SavedAudit } from "../auditHistory";
import { deleteSelectedHistory, type HistoryDeleteTarget } from "../historyDeletion";
import { rerunHistoryPrompt } from "../historyRerun";
import { insertIntoChat } from "../autoApply";
import { STAGE_MESSAGES, type OrchestrationResponse } from "../orchestrator";
import { formatTokens } from "../tokenEstimate";

type Range = "day" | "week" | "month";
type Filter = "all" | "prompts" | "audits";
type SavedHistory = { userId: string; records: PromptActivity[]; loading: boolean; error: string };
type Entry =
  | { kind: "prompt"; id: string; createdAt: string; item: PromptActivity }
  | { kind: "audit"; id: string; createdAt: string; audit: SavedAudit };
type Rerun = { loading: boolean; stage?: string; result?: OrchestrationResponse; error?: string };

const UNDO_MS = 5000;

// The period a range and offset cover: offset 0 is the current day, week (from Sunday) or month, -1 the one before
export function periodBounds(range: Range, offset: number, now = new Date()): { start: Date; end: Date } {
  const start = new Date(now);
  start.setHours(0, 0, 0, 0);
  if (range === "day") start.setDate(start.getDate() + offset);
  else if (range === "week") start.setDate(start.getDate() - start.getDay() + offset * 7);
  else { start.setDate(1); start.setMonth(start.getMonth() + offset); }
  const end = new Date(start);
  if (range === "day") end.setDate(end.getDate() + 1);
  else if (range === "week") end.setDate(end.getDate() + 7);
  else end.setMonth(end.getMonth() + 1);
  return { start, end };
}

function periodLabel(range: Range, start: Date, end: Date): string {
  const short = { month: "short", day: "numeric" } as const;
  if (range === "day") return start.toLocaleDateString(undefined, { weekday: "short", ...short }).toLowerCase();
  if (range === "month") return start.toLocaleDateString(undefined, { month: "long", year: "numeric" }).toLowerCase();
  const last = new Date(end);
  last.setDate(last.getDate() - 1);
  return `${start.toLocaleDateString(undefined, short)} – ${last.toLocaleDateString(undefined, short)}`.toLowerCase();
}

function dayLabel(value: string): string {
  const date = new Date(value);
  const day = new Date(date);
  day.setHours(0, 0, 0, 0);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const diff = Math.round((today.getTime() - day.getTime()) / 86_400_000);
  if (diff === 0) return "today";
  if (diff === 1) return "yesterday";
  return date.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" }).toLowerCase();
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
  const [range, setRange] = useState<Range>("week");
  const [offset, setOffset] = useState(0);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [openId, setOpenId] = useState<string | null>(null);
  const [selected, setSelected] = useState(0);
  const [pending, setPending] = useState<Entry | null>(null);
  const [notice, setNotice] = useState("");
  const [reruns, setReruns] = useState<Record<string, Rerun>>({});
  const [views, setViews] = useState<Record<string, "diff" | "clean">>({});
  const [detailsId, setDetailsId] = useState<number | null>(null);
  const search = useRef<HTMLInputElement>(null);
  const pendingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingEntry = useRef<Entry | null>(null);

  const current = userId && history?.userId === userId ? history : null;
  const records = current?.records ?? [];
  const isLoading = Boolean(userId) && (!current || current.loading);
  const loadError = current?.error ?? "";
  const auditRecords = audits && audits.userId === userId ? audits.records : [];
  const detailsItem = records.find((record) => record.org_prompt_id === detailsId);

  // Saved runs from the API, scoped to this account; a refresh from an earlier account is dropped
  useEffect(() => {
    if (!userId) { setHistory(null); return; }
    const ownerId = userId;
    let active = true;
    let version = 0;
    async function refresh() {
      const request = ++version;
      setHistory((previous) => ({ userId: ownerId, records: previous?.userId === ownerId ? previous.records : [], loading: true, error: "" }));
      try {
        const data: PromptActivity[] = await api("/prompt-w-optimized");
        if (active && request === version) setHistory({ userId: ownerId, loading: false, error: "",
          records: data.filter((record) => record.user_id === undefined || record.user_id === ownerId) });
      } catch (error: unknown) {
        if (active && request === version) setHistory({ userId: ownerId, records: [], loading: false,
          error: `Could not load saved history: ${error instanceof Error ? error.message : "unknown error"}` });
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
    loadAuditHistory(userId).then((records) => { if (active) setAudits({ userId, records }); }).catch(() => {});
    return () => { active = false; };
  }, [userId]);

  const { start, end } = periodBounds(range, offset);
  const inPeriod = (value: string) => {
    const time = Date.parse(value);
    return Number.isFinite(time) && time >= start.getTime() && time < end.getTime();
  };
  const periodRecords = records.filter((record) => inPeriod(record.org_prompt_input_time));
  const saved = periodRecords.reduce((sum, record) => sum + Math.max(0, record.tokens_saved ?? 0), 0);
  const original = periodRecords.reduce((sum, record) => sum + (record.org_prompt_tokens ?? 0), 0);
  const average = original > 0 ? Math.round((saved / original) * 100) : 0;
  const auditStats = useAuditIssueStats(records, start.getTime(), end.getTime());

  const needle = query.trim().toLowerCase();
  const entries: Entry[] = [
    ...records.map((item): Entry => ({ kind: "prompt", id: `prompt-${item.org_prompt_id}`, createdAt: item.org_prompt_input_time, item })),
    ...auditRecords.map((audit): Entry => ({ kind: "audit", id: `audit-${audit.id}`, createdAt: audit.createdAt, audit })),
  ]
    .filter((entry) => inPeriod(entry.createdAt) && entry.id !== pending?.id)
    .filter((entry) => filter === "all" || (filter === "prompts" ? entry.kind === "prompt" : entry.kind === "audit"))
    .filter((entry) => !needle || promptText(entry).toLowerCase().includes(needle)
      || (entry.kind === "prompt" && (entry.item.optimized_prompt_txt ?? "").toLowerCase().includes(needle)))
    .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt));
  const counts = {
    all: records.filter((record) => inPeriod(record.org_prompt_input_time)).length + auditRecords.filter((audit) => inPeriod(audit.createdAt)).length,
    prompts: periodRecords.length,
    audits: auditRecords.filter((audit) => inPeriod(audit.createdAt)).length,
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

  // Delete hides the row at once and offers Undo; the delete itself runs when the Undo window ends
  async function commitDelete(entry: Entry) {
    if (!userId) return;
    const target: HistoryDeleteTarget = entry.kind === "audit"
      ? { kind: "audit", id: entry.id, auditId: entry.audit.id }
      : { kind: "prompt", id: entry.id, promptId: entry.item.org_prompt_id };
    try {
      const result = await deleteSelectedHistory([target], api, (ids) => removeAuditHistory(userId, ids));
      if (!result.deletedIds.includes(entry.id)) throw new Error("Deletion failed");
      if (entry.kind === "audit") setAudits((value) => value ? { ...value, records: value.records.filter((audit) => audit.id !== entry.audit.id) } : value);
      else setHistory((value) => value ? { ...value, records: value.records.filter((item) => item.org_prompt_id !== entry.item.org_prompt_id) } : value);
    } catch {
      setNotice("Couldn't delete that entry. It's back in the list.");
    } finally {
      window.dispatchEvent(new Event("prompt-history-updated"));
    }
  }

  function remove(entry: Entry) {
    if (pendingEntry.current) {
      // a second delete commits the first one now
      if (pendingTimer.current) clearTimeout(pendingTimer.current);
      void commitDelete(pendingEntry.current);
    }
    pendingEntry.current = entry;
    setPending(entry);
    setOpenId(null);
    setNotice("");
    pendingTimer.current = setTimeout(() => {
      pendingEntry.current = null;
      setPending(null);
      void commitDelete(entry);
    }, UNDO_MS);
  }

  function undo() {
    if (pendingTimer.current) clearTimeout(pendingTimer.current);
    pendingEntry.current = null;
    setPending(null);
  }

  // Leaving Activity commits a pending delete instead of dropping it
  useEffect(() => () => {
    if (pendingTimer.current) clearTimeout(pendingTimer.current);
    if (pendingEntry.current) void commitDelete(pendingEntry.current);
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

  async function rerun(entry: Entry & { kind: "prompt" }) {
    if (reruns[entry.id]?.loading) return;
    setReruns((value) => ({ ...value, [entry.id]: { loading: true } }));
    try {
      const result = await rerunHistoryPrompt(entry.item, runOrchestrator, (stage) => setReruns((value) => ({
        ...value, [entry.id]: { ...value[entry.id], loading: true, stage },
      })));
      setReruns((value) => ({ ...value, [entry.id]: { loading: false, result } }));
      window.dispatchEvent(new Event("prompt-history-updated"));
    } catch (error) {
      setReruns((value) => ({ ...value, [entry.id]: { loading: false, error: error instanceof Error ? error.message : "Could not rerun this prompt." } }));
    }
  }

  // / search, J/K or arrows move, Enter opens, C copy, R rerun, I insert, Backspace delete, [ and ] step the period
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
      else if (key === "Escape") setOpenId(null);
      else if (!entry) return;
      else if (key === "Enter") setOpenId((value) => value === entry.id ? null : entry.id);
      else if (key === "Backspace" || key === "Delete") { event.preventDefault(); remove(entry); }
      else if (key === "c") void copy(entry.kind === "prompt" ? entry.item.optimized_prompt_txt ?? entry.item.org_prompt_txt : entry.audit.prompt);
      else if (key === "i") void insert(entry.kind === "prompt" ? entry.item.target : entry.audit.target,
        entry.kind === "prompt" ? entry.item.optimized_prompt_txt ?? entry.item.org_prompt_txt : entry.audit.prompt);
      else if (key === "r" && entry.kind === "prompt") void rerun(entry);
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

      <div className="kpis" aria-label="Period totals" aria-busy={isLoading}>
        <div className="kpi"><span className="kpi-v">{periodRecords.length}</span><span>prompts</span></div>
        <div className="kpi"><span className="kpi-v">{formatTokens(saved)}</span><span>tokens saved</span></div>
        <div className="kpi"><span className="kpi-v">{average}%</span><span>avg cut</span></div>
      </div>
      {loadError && <p className="row b" role="alert">{loadError}</p>}

      <div className="row">
        <label className="search">
          <span aria-hidden="true">⌕</span>
          <input ref={search} type="search" value={query} placeholder="search prompts…" aria-label="Search prompts"
            onChange={(event) => { setQuery(event.target.value); setSelected(0); }} />
          {query ? <button type="button" aria-label="Clear search" onClick={() => setQuery("")}>×</button> : <span className="kbd">/</span>}
        </label>
        <div className="pills" role="group" aria-label="Filter">
          {(["all", "prompts", "audits"] as const).filter((item) => item !== "audits" || counts.audits > 0).map((item) =>
            <button type="button" key={item} className="pill pill-o" aria-pressed={filter === item}
              onClick={() => { setFilter(item); setSelected(0); }}>{item} {counts[item]}</button>)}
        </div>
      </div>

      {isLoading && !records.length ? <p className="row working" role="status">loading</p>
        : entries.length === 0 ? <div className="row">
            <p className="big">{needle ? <>no<br />match.</> : <>nothing<br />yet.</>}</p>
            <p>{needle ? `Nothing in this period contains “${query.trim()}”.` : "Clean a prompt from home and it shows up here."}</p>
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
              const percent = item?.percent_saved;
              const run = reruns[entry.id];
              return <li key={entry.id} style={{ display: "contents" }}>
                {heading}
                <button type="button" className={`li${open || index === selected ? " li-open" : ""}`} aria-expanded={open}
                  aria-current={index === selected ? "true" : undefined}
                  onClick={() => { setSelected(index); setOpenId(open ? null : entry.id); }}>
                  <span className="li-time">{timeLabel(entry.createdAt)}</span>
                  <span className="li-text">{entry.kind === "audit" ? "audit · " : ""}{firstLine(promptText(entry))}</span>
                  <span className="li-v">{typeof percent === "number" && percent > 0 ? `−${Math.round(percent)}%` : "—"}</span>
                </button>
                {open && item && <div className="row">
                  {item.optimized_prompt_txt && item.optimized_prompt_txt !== item.org_prompt_txt
                    ? <>
                        <div className="seg" role="group" aria-label="Result view">
                          <button type="button" aria-pressed={views[entry.id] !== "clean"} onClick={() => setViews((value) => ({ ...value, [entry.id]: "diff" }))}>diff</button>
                          <button type="button" aria-pressed={views[entry.id] === "clean"} onClick={() => setViews((value) => ({ ...value, [entry.id]: "clean" }))}>clean</button>
                        </div>
                        <ExpandableText>
                          {views[entry.id] === "clean"
                            ? <p className="result-prompt">{item.optimized_prompt_txt}</p>
                            : <DiffText original={item.org_prompt_txt} result={item.optimized_prompt_txt} />}
                        </ExpandableText>
                      </>
                    : <ExpandableText><p className="result-prompt">{item.org_prompt_txt}</p></ExpandableText>}
                  <p className="meta num">
                    {typeof item.org_prompt_tokens === "number" ? `${formatTokens(item.org_prompt_tokens)} → ${formatTokens(item.optimized_prompt_tokens ?? item.org_prompt_tokens)} tokens` : "tokens not recorded"}
                    {` · ${item.target || "no site"}`}
                  </p>
                  {Boolean(item.audit_issues?.length) && <ul className="findings">
                    {item.audit_issues?.slice(0, 3).map((issue, issueIndex) => <li key={issueIndex}><span>—</span><span>{issue}</span></li>)}
                  </ul>}
                  <div className="btns">
                    <button type="button" className="btn" onClick={() => void copy(item.optimized_prompt_txt ?? item.org_prompt_txt)}>copy <span className="key">C</span></button>
                    <button type="button" className="btn" disabled={run?.loading} onClick={() => void rerun(entry as Entry & { kind: "prompt" })}>rerun <span className="key">R</span></button>
                    <button type="button" className="btn" onClick={() => void insert(item.target, item.optimized_prompt_txt ?? item.org_prompt_txt)}>insert <span className="key">I</span></button>
                    <button type="button" className="btn btn-fill" onClick={() => remove(entry)}>delete <span className="key">⌫</span></button>
                  </div>
                  <button type="button" className="link" onClick={() => setDetailsId(item.org_prompt_id)}>details › <span className="key">D</span></button>
                  {run?.loading && <p className="working">{STAGE_MESSAGES[run.stage ?? ""]?.toLowerCase() ?? "making clearer"}</p>}
                  {run?.error && <p className="b" role="alert">{run.error}</p>}
                  {run?.result && <div className="box">
                    <p className="cap">rerun result</p>
                    <p className="result-prompt">{run.result.finalPrompt}</p>
                    <div className="btns"><button type="button" className="btn" onClick={() => void copy(run.result!.finalPrompt)}>copy new result</button></div>
                  </div>}
                </div>}
                {open && entry.kind === "audit" && <div className="row">
                  <p className="result-prompt">{entry.audit.prompt}</p>
                  <AuditFindings result={entry.audit.result} />
                  <div className="btns">
                    <button type="button" className="btn" onClick={() => void copy(entry.audit.prompt)}>copy</button>
                    <button type="button" className="btn btn-fill" onClick={() => remove(entry)}>delete <span className="key">⌫</span></button>
                  </div>
                </div>}
              </li>;
            })}
          </ul>}

      <div className="row">
        <AuditIssueChart counts={auditStats.counts} auditCount={auditStats.auditCount}
          optimizationAuditCount={auditStats.optimizationAuditCount} auditOnlyCount={auditStats.auditOnlyCount}
          missingOptimizationCount={auditStats.missingOptimizationCount} periodLabel={periodLabel(range, start, end)}
          loading={auditStats.loading} error={auditStats.error} />
      </div>

      {detailsItem && <PromptDetails item={detailsItem} rerunning={Boolean(reruns[`prompt-${detailsItem.org_prompt_id}`]?.loading)}
        onClose={() => setDetailsId(null)} onCopy={(text) => void copy(text)} onInsert={(target, text) => void insert(target, text)}
        onRerun={() => {
          setDetailsId(null);
          setOpenId(`prompt-${detailsItem.org_prompt_id}`);
          void rerun({ kind: "prompt", id: `prompt-${detailsItem.org_prompt_id}`, createdAt: detailsItem.org_prompt_input_time, item: detailsItem });
        }} />}

      {pending && <div className="toast" role="status">
        <span>deleted · {firstLine(promptText(pending)).slice(0, 32)}</span>
        <button type="button" onClick={undo}>undo</button>
      </div>}
      {notice && !pending && <div className="toast" role="status">
        <span>{notice}</span>
        <button type="button" onClick={() => setNotice("")}>ok</button>
      </div>}
    </main>
  );
}
