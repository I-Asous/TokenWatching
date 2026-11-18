import { useState, type FormEvent } from "react";
import type { ClarifyingAnswer } from "../orchestrator";

type ClarifyingQuestionsProps = {
  questions: string[];
  disabled: boolean;
  // true: answering runs the AI rewrite, which works the answers in. false: the free pass adds them to the prompt
  aiRewrite: boolean;
  onSubmit: (answers: ClarifyingAnswer[]) => void;
};

// One optional field per clarifying question. Only the answered ones are sent
export default function ClarifyingQuestions({ questions, disabled, aiRewrite, onSubmit }: ClarifyingQuestionsProps) {
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const answers = questions
    .map((question) => ({ question, answer: (drafts[question] ?? "").trim() }))
    .filter((item) => item.answer);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (disabled || !answers.length) return;
    onSubmit(answers);
    setDrafts({});
  }

  return <form className="clarifying-questions" onSubmit={submit}>
    <strong>A few details would make this clearer</strong>
    {questions.map((question, index) => (
      <label key={question}>
        <span>{question}</span>
        <input type="text" value={drafts[question] ?? ""} maxLength={2000} disabled={disabled}
          aria-label={`Answer ${index + 1}: ${question}`}
          onChange={(event) => setDrafts((current) => ({ ...current, [question]: event.target.value }))} />
      </label>
    ))}
    <small>Answer any you like; leave the rest blank.</small>
    <button type="submit" className="optimize-further-button" disabled={disabled || !answers.length}>
      {aiRewrite ? "Update with AI" : "Add to prompt"}
    </button>
  </form>;
}
