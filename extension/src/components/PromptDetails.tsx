import { Fragment, useEffect, useState, type ReactNode } from "react";
import { useApi } from "../api";
import type { PromptActivity } from "../types";
import { loadPromptDetails, type DetailsCall, type DetailsContext, type DetailsRun, type PromptDetails as Details } from "../promptDetails";
import { auditIssueCategory } from "../auditIssueStats";
import { formatTokens } from "../tokenEstimate";
import ValidationScore from "./ValidationScore";
import ExpandableText from "./ExpandableText";
import "./PromptDetails.css";

type Chip = { text: string; fill?: boolean };
type Section = { id: string; name: string; chips: Chip[]; body: ReactNode };
type Props = {
  item: PromptActivity;
  rerunning: boolean;
  onClose: () => void;
  onCopy: (text: string) => void;
  onInsert: (target: string | null, text: string) => void;
  onRerun: () => void;
};

function money(value: number): string {
  return `$${value.toFixed(4)}`;
}

function clock(value: string): string {
  return new Date(value).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

function contextLabel(item: DetailsContext): string {
  const name = item.metadata?.name;
  return typeof name === "string" && name.trim() ? name : item.file_link?.split("/").at(-1) ?? item.type;
}

function runSeconds(run: DetailsRun): number | null {
  if (!run.finished_at) return null;
  const ms = Date.parse(run.finished_at) - Date.parse(run.started_at);
  return Number.isFinite(ms) && ms >= 0 ? ms / 1000 : null;
}

function skipText(reason: string | null | undefined): string | null {
  switch (reason) {
    case "tooShort": return "too short for an ai pass";
    case "nothingCuttable": return "nothing worth an ai pass";
    case "notEnglish": return "ai pass only runs on english";
    case "type": return "this kind of prompt isn't rewritten";
    case "localFinished": return "free cleanup was enough";
    default: return null;
  }
}

function callTokens(call: DetailsCall): string[] {
  const parts: string[] = [];
  if (call.input_tokens !== null) parts.push(`${formatTokens(call.input_tokens)} in`);
  if (call.output_tokens !== null) parts.push(`${formatTokens(call.output_tokens)} out`);
  if (call.cache_read_tokens) parts.push(`${formatTokens(call.cache_read_tokens)} cache read`);
  if (call.cache_write_tokens) parts.push(`${formatTokens(call.cache_write_tokens)} cache write`);
  return parts;
}

function Chips({ chips }: { chips: Chip[] }) {
  if (!chips.length) return null;
  return <span className="details-chips">
    {chips.map((chip, index) => <span key={index} className={`details-chip${chip.fill ? " details-chip-fill" : ""}`}>{chip.text}</span>)}
  </span>;
}

function sectionsFor(details: Details, run: DetailsRun | undefined): Section[] {
  const sections: Section[] = [];
  const final = run?.attempts.find((attempt) => attempt.is_final);
  const originalTokens = run?.audit?.token_count;

  if (final) sections.push({
    id: "original", name: "original",
    chips: typeof originalTokens === "number" ? [{ text: `${formatTokens(originalTokens)} tokens`, fill: true }] : [],
    body: <ExpandableText><p className="result-prompt">{details.txt_prompt}</p></ExpandableText>,
  });

  if (details.context.length) sections.push({
    id: "attachments", name: "attachments",
    chips: details.context.map((item, index) => ({ text: contextLabel(item), fill: index === 0 })),
    body: <ul>{details.context.map((item) => <li key={item.context_id} className="split">
      <span>{contextLabel(item)}</span>
      <span className="meta num">{item.type}{typeof item.context_tokens === "number" ? ` · ${formatTokens(item.context_tokens)} tokens` : ""}</span>
    </li>)}</ul>,
  });

  if (!run) return sections;

  if (run.questions.length || run.reply?.trim()) {
    const answered = run.questions.filter((question) => question.answer?.trim()).length;
    sections.push({
      id: "questions", name: "questions",
      chips: run.questions.length ? [{ text: `${answered} of ${run.questions.length} answered`, fill: true }] : [{ text: "reply", fill: true }],
      body: <div className="chat-thread">
        {run.reply?.trim() && <div className="chat-bubble"><span className="message-label">token watching</span><p>{run.reply}</p></div>}
        {run.questions.map((question) => <Fragment key={question.question_id}>
          <div className="chat-bubble"><span className="message-label">token watching · {clock(question.asked_at)}</span><p>{question.question}</p></div>
          <div className="chat-bubble from-user">
            <span className="message-label">you{question.answered_at ? ` · ${clock(question.answered_at)}` : ""}</span>
            <p>{question.answer?.trim() || "not answered"}</p>
          </div>
        </Fragment>)}
      </div>,
    });
  }

  const audit = run.audit;
  const vagueness = run.vagueness;
  if (audit || vagueness) {
    const kinds = [...new Set(audit?.issues.map((issue) => auditIssueCategory(issue.issue_type)) ?? [])];
    sections.push({
      id: "auditor", name: "auditor",
      chips: [...(audit ? [{ text: audit.severity.toLowerCase(), fill: true }] : []), ...kinds.map((text) => ({ text }))],
      body: <>
        {audit && <>
          {audit.issues.length ? <ul>{audit.issues.map((issue) => <li key={issue.issue_id}>{issue.issue_type}</li>)}</ul> : <p>No issues flagged.</p>}
          <p className="meta num">{formatTokens(audit.token_count)} tokens counted · ≈ {money(audit.estimated_cost)} to send as written</p>
        </>}
        {vagueness && <>
          <h3>vagueness · {vagueness.level.toLowerCase()} · {vagueness.score}</h3>
          {vagueness.signals.length > 0 && <ul>{vagueness.signals.map((signal) => <li key={signal.signal_id}>“{signal.phrase}” · {signal.kind}</li>)}</ul>}
        </>}
      </>,
    });
  }

  if (final || details.prompt_types.length) sections.push({
    id: "optimizer", name: (final ? final.llm_call_id === null : run.optimizer_skipped) ? "free cleanup" : "optimizer",
    chips: [
      ...(final ? [{ text: `${final.changes.length} changes`, fill: true }, { text: `${final.preserved_constraints.length} kept` }] : []),
      ...details.prompt_types.map((text) => ({ text })),
    ],
    body: <>
      {final && final.changes.length > 0 && <><h3>changes</h3><ul>{final.changes.map((change, index) => <li key={index}>{change}</li>)}</ul></>}
      {final && final.preserved_constraints.length > 0 && <>
        <h3>requirements kept</h3>
        <ul>{final.preserved_constraints.map((item, index) => <li key={index}>{item}</li>)}</ul>
      </>}
      {details.prompt_types.length > 0 && <div className="pills">{details.prompt_types.map((type) => <span className="pill pill-o" key={type}>{type}</span>)}</div>}
    </>,
  });

  if (run.attempts.length) sections.push({
    id: "attempts", name: "attempts",
    chips: run.attempts.map((attempt, index) => ({
      text: `#${index + 1} · ${attempt.validation ? `${attempt.validation.score}/10 ${attempt.validation.passed ? "✓" : "✕"}` : "not scored"}`,
      fill: attempt.is_final,
    })),
    body: <ul>{run.attempts.map((attempt, index) => <li key={attempt.optimized_prompt_id} className="details-line">
      <span aria-hidden="true">{attempt.is_final ? "✓" : attempt.validation?.passed === false ? "✕" : "·"}</span>
      <span>
        <strong>#{index + 1} · {formatTokens(attempt.tokens)} tokens{attempt.is_final ? " · selected" : ""}</strong>
        <small>{attempt.validation ? attempt.validation.reasoning : "Not scored."}</small>
      </span>
      <span className="num">{attempt.validation ? `${attempt.validation.score}/10` : "—"}</span>
    </li>)}</ul>,
  });

  const validation = (final?.validation ? final : [...run.attempts].reverse().find((attempt) => attempt.validation))?.validation;
  if (validation) sections.push({
    id: "validator", name: "validator",
    chips: [{ text: `${validation.score}/10`, fill: true }, { text: validation.passed ? "passed" : "not passed" }],
    body: <>
      <ValidationScore score={validation.score} passed={validation.passed} />
      <p>{validation.reasoning}</p>
      {validation.react_trace.trim() && <details>
        <summary className="link">full review</summary>
        <p className="result-prompt">{validation.react_trace}</p>
      </details>}
    </>,
  });

  if (run.llm_calls.length) {
    const total = run.llm_calls.reduce((sum, call) => sum + (call.cost ?? 0), 0);
    const took = runSeconds(run);
    sections.push({
      id: "cost", name: "cost",
      chips: [{ text: money(total), fill: true }, ...(took !== null ? [{ text: `${took.toFixed(1)} s` }] : []), { text: `${run.llm_calls.length} calls` }],
      body: <>
        <ul>{run.llm_calls.map((call) => <li key={call.call_id} className="details-line">
          <span aria-hidden="true">{call.succeeded ? "✓" : "!"}</span>
          <span>
            <strong>{call.agent}</strong>
            <small>{[call.model, ...callTokens(call)].join(" · ")}{call.error_message ? ` · ${call.error_message}` : ""}</small>
          </span>
          <span className="num">{call.latency_ms !== null ? `${(call.latency_ms / 1000).toFixed(1)} s` : "—"}</span>
        </li>)}</ul>
        <p className="details-total num"><span>{run.llm_calls.length} calls</span><span>{money(total)}</span></p>
        <p className="meta num">started {clock(run.started_at)}{run.finished_at ? ` · finished ${clock(run.finished_at)}` : ""} · {run.status}</p>
      </>,
    });
  }

  return sections;
}

export default function PromptDetails({ item, rerunning, onClose, onCopy, onInsert, onRerun }: Props) {
  const api = useApi();
  const [loaded, setLoaded] = useState<{ id: number; details?: Details; error?: string } | null>(null);
  const [retry, setRetry] = useState(0);
  const [round, setRound] = useState<number | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const id = item.org_prompt_id;
    setLoaded(null);
    loadPromptDetails(api, id)
      .then((details) => { if (active) setLoaded({ id, details }); })
      .catch((error: unknown) => { if (active) setLoaded({ id, error: error instanceof Error ? error.message : "unknown error" }); });
    return () => { active = false; };
  }, [api, item.org_prompt_id, retry]);

  const current = loaded?.id === item.org_prompt_id ? loaded : null;
  const details = current?.details;
  const runs = details?.runs ?? [];
  const runIndex = round ?? runs.length - 1;
  const run = runs[runIndex];
  const final = run?.attempts.find((attempt) => attempt.is_final);
  const failed = run?.status === "failed";
  const originalTokens = run?.audit?.token_count ?? item.org_prompt_tokens;
  const resultTokens = details ? final?.tokens ?? originalTokens : item.optimized_prompt_tokens ?? originalTokens;
  const percent = details ? final?.percent_saved : item.percent_saved;
  const accepted = details ? Boolean(final) : Boolean(item.optimized_prompt_txt);
  const result = details ? final?.txt_prompt ?? details.txt_prompt : item.optimized_prompt_txt ?? item.org_prompt_txt;
  const target = details ? details.target : item.target;
  const when = new Date(details?.inputted_at ?? item.org_prompt_input_time)
    .toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }).toLowerCase();
  const skipped = skipText(run?.optimizer_skipped);
  const heroChips: Chip[] = [
    { text: accepted ? "accepted" : "original kept", fill: true },
    ...(final ? [{ text: final.llm_call_id === null ? "free cleanup" : "✦ ai pass" }] : []),
  ];
  const answered = run?.questions.filter((question) => question.answer).length ?? 0;

  return <div className="overlay details-overlay" role="dialog" aria-modal="true" aria-label="Prompt details">
    <div className="topbar">
      <button type="button" className="details-back" onClick={onClose} autoFocus>‹ activity</button>
      <span className="spacer" />
      <span className="meta num">{when}</span>
      {target && <span className="pill pill-o">{target}</span>}
    </div>

    <div className="details-hero">
      {failed ? <>
        <p className="details-word">stopped</p>
        <p>while {run?.error_stage ?? "running"} · original kept</p>
      </> : <>
        <p className="details-giant">{typeof percent === "number" && percent > 0 ? `−${Math.round(percent)}%` : "—"}</p>
        {typeof originalTokens === "number" && <p className="num">{formatTokens(originalTokens)} → {formatTokens(resultTokens ?? originalTokens)} tokens</p>}
      </>}
    </div>

    <dl className="details-meta">
      {failed ? <>
        <div><dt>stage</dt><dd>{run?.error_stage ?? "running"}</dd></div>
        {run?.error_message && <div><dt>error</dt><dd>{run.error_message}</dd></div>}
        <div><dt>kept</dt><dd><Chips chips={[{ text: "original prompt", fill: true }]} /></dd></div>
      </> : <>
        <div><dt>status</dt><dd><Chips chips={heroChips} /></dd></div>
        {skipped && <div><dt>why</dt><dd>{skipped}</dd></div>}
      </>}
      {runs.length > 1 && <div><dt>rounds</dt><dd><div className="seg" role="group" aria-label="Round">
        {runs.map((entry, index) => <button type="button" key={entry.run_id} aria-pressed={index === runIndex}
          onClick={() => { setRound(index); setOpen(null); }}>round {index + 1}</button>)}
      </div></dd></div>}
      {run?.questions.length ? <div><dt>questions</dt><dd>{run.questions.length} asked · {answered} answered</dd></div> : null}
    </dl>

    <div className="row">
      <p className="cap">{accepted && !failed ? "result" : "your prompt"}</p>
      <ExpandableText><p className="result-prompt">{result}</p></ExpandableText>
      <div className="actions" role="group" aria-label="Result actions">
        {failed && <button type="button" className="action action-primary" disabled={rerunning} onClick={onRerun}>rerun</button>}
        <button type="button" className={failed ? "action" : "action action-primary"} onClick={() => onInsert(target, result)}>insert into chat</button>
        <button type="button" className="action" onClick={() => onCopy(result)}>copy</button>
        {!failed && <button type="button" className="action" disabled={rerunning} onClick={onRerun}>rerun</button>}
      </div>
    </div>

    {!current && <p className="row working" role="status">loading details</p>}
    {current?.error && <div className="row">
      <p className="b" role="alert">Couldn't load the details.</p>
      <p className="meta">{current.error}</p>
      <div className="btns"><button type="button" className="btn" onClick={() => setRetry((value) => value + 1)}>retry</button></div>
    </div>}
    {details && sectionsFor(details, run).map((section, index) => {
      const isOpen = open === section.id;
      return <Fragment key={section.id}>
        <button type="button" className={`details-sec${isOpen ? " open" : ""}`} aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : section.id)}>
          <span className="details-n num">{String(index + 1).padStart(2, "0")}</span>
          <span className="details-sec-name">{section.name}</span>
          <span className="details-pm" aria-hidden="true">{isOpen ? "−" : "+"}</span>
          <Chips chips={section.chips} />
        </button>
        {isOpen && <div className="details-body">{section.body}</div>}
      </Fragment>;
    })}
  </div>;
}
