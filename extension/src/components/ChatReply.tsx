import { useState, type FormEvent, type KeyboardEvent } from "react";

type ChatReplyProps = {
  disabled: boolean;
  // true while the agent is waiting on its questions: the placeholder asks for answers and Skip is offered
  asking: boolean;
  // resolves false when the reply couldn't be sent, so the draft is put back
  onSend: (text: string) => Promise<boolean>;
  onSkip?: () => void;
};

// The box under the latest result for replying to the agent: answering its questions, or telling it what to change.
// Enter sends and Shift+Enter starts a new line, like the main input
export default function ChatReply({ disabled, asking, onSend, onSkip }: ChatReplyProps) {
  const [draft, setDraft] = useState("");

  async function send(event?: FormEvent) {
    event?.preventDefault();
    const text = draft.trim();
    if (disabled || !text) return;
    setDraft("");
    if (!(await onSend(text))) setDraft(text);
  }

  function sendOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send();
  }

  // One square bar: the box grows with the text, and ↵ sits joined to its right edge
  return <form className="chat-reply" onSubmit={(event) => void send(event)}>
    <div className="reply-bar">
      <textarea className="reply-input" value={draft} maxLength={2000} disabled={disabled} rows={1}
        aria-label="Reply to Token Watching"
        placeholder={asking ? "answer, or tell it what you want" : "What would you like me to adjust?"}
        onChange={(event) => setDraft(event.target.value)} onKeyDown={sendOnEnter} />
      <button type="submit" className="reply-send" disabled={disabled || !draft.trim()}
        aria-label={asking ? "Rewrite with answers" : "Send"} title={asking ? "Rewrite with answers (Enter)" : "Send (Enter)"}>↵</button>
    </div>
    {asking && onSkip && <button type="button" className="link reply-skip" disabled={disabled} onClick={onSkip}>skip the questions</button>}
  </form>;
}
