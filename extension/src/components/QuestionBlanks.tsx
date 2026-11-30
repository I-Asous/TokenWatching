import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import type { Clarification } from "../orchestrator";
import { answersReply, blankLabel, nextUnanswered, promptSegments, shortAnswer } from "../clarify";
import { hasOpenPopover, isEditing } from "../shortcutKeys";

type QuestionBlanksProps = {
  // the prompt the agent asked about, shown with a yellow blank on each part it asked about
  prompt: string;
  clarifications: Clarification[];
  // one per clarification, null until answered. Kept by the caller, so a reply that fails keeps them
  answers: (string | null)[];
  onAnswers: (answers: (string | null)[]) => void;
  disabled: boolean;
  shortcutsEnabled: boolean;
  // resolves false when the answers couldn't be sent
  onSend: (text: string) => Promise<boolean>;
  onSkip: () => void;
  // switches to the free-text reply box
  onTypeInstead: () => void;
};

// How long a tapped option shows its check before the question folds into an answer row
const FOLD_DELAY_MS = 250;

function reducedMotion(): boolean {
  return typeof window !== "undefined" && Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
}

// The agent's questions while it waits: the prompt with a yellow blank on each part it asked about (questions about
// nothing in the prompt follow it). Tapping a blank opens its options and a typed answer; a tapped option shows a
// check, then the question folds into an answer row with "change", and the next blank opens. Continue sends every
// answer as one chat reply. Keys: 1-4 pick an option of the open question, Enter continues once all are answered
export default function QuestionBlanks({ prompt, clarifications, answers, onAnswers, disabled, shortcutsEnabled, onSend, onSkip,
  onTypeInstead }: QuestionBlanksProps) {
  const count = clarifications.length;
  const [open, setOpen] = useState<number | null>(() => nextUnanswered(answers, count));
  const [picked, setPicked] = useState<{ index: number; option: string } | null>(null);
  const [draft, setDraft] = useState("");
  const latest = useRef(answers);
  latest.current = answers;
  const foldTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(foldTimer.current), []);

  const answered = clarifications.map((_, index) => Boolean(answers[index]?.trim()));
  const filled = answered.filter(Boolean).length;
  const allFilled = count > 0 && filled === count;

  function answer(index: number, value: string) {
    const next = clarifications.map((_, i) => i === index ? value : latest.current[i] ?? null);
    onAnswers(next);
    setOpen(nextUnanswered(next, count, index));
    setPicked(null);
    setDraft("");
  }

  function pick(index: number, option: string) {
    if (disabled || picked) return;
    if (reducedMotion()) {
      answer(index, option);
      return;
    }
    setPicked({ index, option });
    foldTimer.current = setTimeout(() => answer(index, option), FOLD_DELAY_MS);
  }

  // reopens a question; a typed answer goes back in the box to edit
  function reopen(index: number) {
    clearTimeout(foldTimer.current);
    setPicked(null);
    setOpen(index);
    const current = answers[index] ?? "";
    setDraft(clarifications[index]?.options.includes(current) ? "" : current);
  }

  function submitTyped(event?: FormEvent) {
    event?.preventDefault();
    const value = draft.trim();
    if (disabled || open === null || !value) return;
    answer(open, value);
  }

  function typedKey(event: KeyboardEvent<HTMLTextAreaElement | HTMLInputElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    submitTyped();
  }

  async function send() {
    if (disabled || !allFilled) return;
    await onSend(answersReply(clarifications, latest.current));
  }

  useEffect(() => {
    function onKey(event: globalThis.KeyboardEvent) {
      if (disabled || !shortcutsEnabled || event.defaultPrevented || event.isComposing || event.repeat || hasOpenPopover()
        || isEditing(event.target) || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      const target = event.target as Element | null;
      if (event.key === "Enter" && allFilled && !target?.closest?.("button, a[href], summary, [role=button]")) {
        event.preventDefault();
        void send();
        return;
      }
      const option = open === null ? undefined : clarifications[open]?.options[Number(event.key) - 1];
      if (open !== null && option !== undefined && /^[1-9]$/.test(event.key)) {
        event.preventDefault();
        pick(open, option);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const current = open === null ? null : clarifications[open] ?? null;

  return <section className="blanks" aria-label="The agent's questions">
    <div className="row row-inv paused-bar"><div className="split">
      <span className="b"><span className="pause-icon" aria-hidden="true" />paused · {count} {count === 1 ? "blank" : "blanks"} to fill</span>
      <span className="num">{filled} / {count} filled</span>
    </div></div>

    <div className="row">
      <p className="cap meta">your prompt · tap a yellow blank</p>
      <p className="blank-prompt">
        {promptSegments(prompt, clarifications).map((segment, key) => {
          if ("text" in segment) return <span key={key}>{segment.text}</span>;
          const index = segment.blank;
          const value = answers[index]?.trim();
          const clarification = clarifications[index];
          if (!clarification) return null;
          return <button type="button" key={key} className={value ? "blank blank-done" : "blank"}
            aria-expanded={open === index} disabled={disabled}
            aria-label={`${clarification.question} ${value ? `Your answer: ${value}` : "Not answered yet"}`}
            onClick={() => open === index ? setOpen(null) : reopen(index)}>
            {value ? shortAnswer(value) : segment.words ?? `${blankLabel(clarification, index)}?`} ▾
          </button>;
        })}
      </p>
    </div>

    {filled > 0 && <ul className="answers" aria-label="Your answers">
      {clarifications.map((clarification, index) => answered[index] && open !== index
        ? <li className="answer-row" key={index}>
            <span className="cap meta answer-k">{blankLabel(clarification, index)}</span>
            <span className="answer-v"><span aria-hidden="true">✓ </span>{shortAnswer(answers[index]!)}</span>
            <button type="button" className="link" disabled={disabled}
              aria-label={`Change your answer to: ${clarification.question}`} onClick={() => reopen(index)}>change</button>
          </li>
        : null)}
    </ul>}

    {current && open !== null && <div className="row">
      <div className="blank-pop" role="group" aria-label={current.question}>
        <p className="cap">{current.question}</p>
        {current.options.length > 0 && <div className="pills">
          {current.options.map((option, choice) => {
            const chosen = picked ? picked.index === open && picked.option === option : answers[open] === option;
            return <button type="button" key={option} className="pill pill-o answer-pill" aria-pressed={chosen}
              disabled={disabled} onClick={() => pick(open, option)}>
              <span className="pill-key" aria-hidden="true">{chosen ? "✓" : choice + 1}</span>{option}
            </button>;
          })}
        </div>}
        <form className="blank-own" onSubmit={submitTyped}>
          {current.options.length > 0
            ? <input className="field" value={draft} maxLength={500} disabled={disabled} aria-label="Type your own answer"
                placeholder="or type your own…" onChange={(event) => setDraft(event.target.value)} onKeyDown={typedKey} />
            : <textarea className="field" value={draft} rows={2} maxLength={1500} disabled={disabled}
                aria-label="Type your answer" placeholder="type your answer…"
                onChange={(event) => setDraft(event.target.value)} onKeyDown={typedKey} />}
          <button type="submit" className="btn" disabled={disabled || !draft.trim()}>set</button>
        </form>
      </div>
    </div>}

    <div className="row"><div className="btns">
      <button type="button" className="btn btn-fill" disabled={disabled || !allFilled} onClick={() => void send()}>
        continue <span className="key">↵</span>
      </button>
      <button type="button" className="link" disabled={disabled} onClick={onSkip}>skip</button>
      <span className="spacer" />
      <button type="button" className="link" disabled={disabled} onClick={onTypeInstead}>type a reply instead</button>
    </div></div>
  </section>;
}
