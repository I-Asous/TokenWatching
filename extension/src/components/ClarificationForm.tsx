import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import type { ClarifyingAnswer } from "../clarification";
import { clarificationAnswer, clarificationChoices, clarificationDraftDetailLimit, selectedChoiceIds,
  toggleClarificationChoice, type ClarificationDraft } from "../clarificationChoices";
import { SIMPLIFICATION_QUESTIONS } from "../cleanupPreferences";

type ClarificationFormProps = {
  questions: string[];
  promptTypes: string[];
  drafts: Record<string, ClarificationDraft>;
  onDraftChange: (question: string, draft: ClarificationDraft) => void;
  disabled: boolean;
  onSubmit: (answers: ClarifyingAnswer[], skippedQuestions: string[]) => void;
};

export default function ClarificationForm({ questions, promptTypes, drafts, onDraftChange, disabled, onSubmit }: ClarificationFormProps) {
  const formId = useId();
  const [step, setStep] = useState(0);
  const [skipped, setSkipped] = useState<string[]>([]);
  const slideTitle = useRef<HTMLLegendElement>(null);
  const reviewTitle = useRef<HTMLHeadingElement>(null);
  const firstSlide = useRef(true);
  const reviewing = step >= questions.length;
  const question = questions[step] ?? "";
  const questionId = `${formId}-question-${step}`;
  const choices = clarificationChoices(question, promptTypes);
  const draft = drafts[question];
  const selectedIds = selectedChoiceIds(draft);
  const detailChoices = choices.filter((choice) => selectedIds.includes(choice.id) && choice.detailLabel);
  const detailLabel = detailChoices.length === 1 ? detailChoices[0]!.detailLabel : "Details for your selected answers";
  const detail = draft?.detail ?? "";
  const limit = clarificationDraftDetailLimit(question, draft, promptTypes);
  const currentAnswer = clarificationAnswer(question, draft, promptTypes);
  const answers = questions.flatMap((item) => {
    const answer = clarificationAnswer(item, drafts[item], promptTypes);
    return !skipped.includes(item) && answer !== null ? [{ question: item, answer }] : [];
  });

  useEffect(() => {
    // Leave focus alone when the form first appears; move it with slide navigation.
    if (firstSlide.current) { firstSlide.current = false; return; }
    (reviewing ? reviewTitle.current : slideTitle.current)?.focus();
  }, [step, reviewing]);

  function next() {
    setStep((index) => Math.min(index + 1, questions.length));
  }

  function continueWithAnswer() {
    if (currentAnswer === null) return;
    setSkipped((items) => items.filter((item) => item !== question));
    next();
  }

  function skip() {
    setSkipped((items) => items.includes(question) ? items : [...items, question]);
    next();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    if (!reviewing) { continueWithAnswer(); return; }
    onSubmit(answers, skipped);
  }

  return (
    <form className="clarification-form" onSubmit={submit} aria-labelledby={`${formId}-title`}>
      <h4 className="clarification-title" id={`${formId}-title`}>Clarification questions</h4>
      <p className="clarification-description" id={`${formId}-description`}>
        Select all that apply, then choose Next. Skip any question you're unsure about.
      </p>
      {promptTypes.length > 0 && <ul className="clarification-types" aria-label="Detected prompt categories">
        {[...new Set(promptTypes)].map((type) => <li key={type}>{type.replaceAll("_", " ")}</li>)}
      </ul>}
      <fieldset className="clarification-fields" disabled={disabled}>
        <legend className="clarification-legend">Clarification questions</legend>
        <p className="clarification-progress" aria-live="polite" aria-atomic="true">
          {reviewing ? "Ready to continue" : `Question ${step + 1} of ${questions.length}`}
        </p>
        <div className="clarification-slide" key={step}>
          {reviewing ? <>
            <h5 ref={reviewTitle} tabIndex={-1} className="clarification-review-title">Review your choices</h5>
            <p className="clarification-description">{answers.length} answered · {skipped.length} skipped</p>
            <ol className="clarification-review">
              {questions.map((item, index) => <li key={item}>
                <div><strong>{item}</strong><span>{answers.find((answer) => answer.question === item)?.answer ?? "Skipped"}</span></div>
                <button type="button" className="clarification-nav-button" onClick={() => setStep(index)} aria-label={`Edit answer: ${item}`}>Edit</button>
              </li>)}
            </ol>
          </> : <fieldset className="clarification-question" aria-describedby={`${formId}-description`}>
            <legend ref={slideTitle} tabIndex={-1}>{question}</legend>
            {question === SIMPLIFICATION_QUESTIONS[1] && <p className="clarification-description">
              Choose one wording approach. You can also add your own instructions.
            </p>}
            <div className="clarification-choices">
              {choices.map((choice, choiceIndex) => {
                const id = `${questionId}-choice-${choiceIndex}`;
                return <label htmlFor={id} className={`clarification-option${selectedIds.includes(choice.id) ? " is-selected" : ""}`} key={choice.id}>
                  <input id={id} type="checkbox" name={questionId} value={choice.id}
                    checked={selectedIds.includes(choice.id)}
                    onChange={() => {
                      onDraftChange(question, toggleClarificationChoice(question, draft, choice.id, promptTypes));
                      setSkipped((items) => items.filter((item) => item !== question));
                    }} />
                  <span><strong>{choice.label}</strong>{choice.description && <small>{choice.description}</small>}</span>
                </label>;
              })}
            </div>
            {detailChoices.length > 0 && <div className="clarification-field">
              <label htmlFor={`${questionId}-detail`}>{detailLabel}</label>
              <textarea id={`${questionId}-detail`} className="clarification-answer"
                value={detail} onChange={(event) => onDraftChange(question, { choiceIds: selectedIds, detail: event.target.value })}
                maxLength={limit} rows={3} aria-describedby={`${questionId}-limit`} />
              <span className="clarification-limit" id={`${questionId}-limit`}>
                {detail.length.toLocaleString()} / {limit.toLocaleString()} characters
              </span>
            </div>}
          </fieldset>}
        </div>
        <div className="clarification-navigation">
          <button type="button" className="clarification-nav-button" disabled={step === 0} onClick={() => setStep((index) => Math.max(0, index - 1))}>Back</button>
          {!reviewing && <>
            <button type="button" className="clarification-nav-button clarification-skip" onClick={skip}>Skip</button>
            <button type="button" className="clarification-submit" disabled={currentAnswer === null} onClick={continueWithAnswer}>Next</button>
          </>}
          {reviewing && <button type="submit" className="clarification-submit">
            {answers.length ? "Send choices" : "Keep current result"}
          </button>}
        </div>
      </fieldset>
    </form>
  );
}
