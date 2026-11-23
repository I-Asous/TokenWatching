import { useEffect, useState, type KeyboardEvent } from "react";
import { useApi, useOrchestrator } from "../api";
import { addAttachments, contextName, uploadContextFiles } from "../context";
import type { ContextCreate } from "../contextTypes";
import AttachmentChips, { AttachButton } from "../components/AttachmentPicker";
import { clarifyingQuestions, keepsPreviousResult, mergeAnswers, optimizationMessage, STAGE_MESSAGES,
  type ClarifyingAnswer, type OrchestrationResponse } from "../orchestrator";
import ClarifyingQuestions from "../components/ClarifyingQuestions";
import ValidationScore from "../components/ValidationScore";
import RemovedPromptText from "../components/RemovedPromptText";
import DetailsHeader from "../components/DetailsHeader";
import type { PromptTarget } from "../promptCapture";
import { autoApplyResult, prepareAutoApply, pullChatDraft, type PromptSource } from "../autoApply";
import PromptCost from "../components/PromptCost";
import { loadApiKey } from "../settings";

type ChatTurn = {
  id: number;
  prompt: string;
  target: PromptTarget;
  result: string | null;
  status: "processing" | "complete" | "error";
  wasOptimized: boolean | null;
  optimizationMessage: string | null;
  details: OrchestrationResponse | null;
  stage: string | null;
  canOptimizeFurther: boolean;
  optimizingFurther: boolean;
  furtherDetails: OrchestrationResponse | null;
  rewrittenByLlm: boolean;
  furtherMessage: string | null;
  promptSource: PromptSource | null;
  applyMessage: string | null;
  // answers given so far to clarifying questions, sent with the original prompt on every later run
  answers: ClarifyingAnswer[];
  // questions still open under the result
  questions: string[];
  // files uploaded with this prompt, sent again with every later run of it (they're uploaded once)
  context: ContextCreate[];
  promptId: number | null;
};

function AttachedNames({ context }: { context: ContextCreate[] }) {
  if (!context.length) return null;
  return <p className="turn-attachments">Attached: {context.map(contextName).join(", ")}</p>;
}

const MAX_PROMPT_LENGTH = 20000;
const SHOW_COUNTER_WITHIN = 10000;

function StageProgress({ stage }: { stage: string | null }) {
  return <p className="progress" role="status"><span className="spinner" aria-hidden="true" />
    {STAGE_MESSAGES[stage ?? ""] ?? "Working on your prompt…"}
  </p>;
}

const promptExamples = [
  "Write a polite email asking my manager to move our meeting to tomorrow.",
  "Explain photosynthesis in simple terms for a middle school student.",
  "Help me plan a quick dinner using rice, vegetables, and eggs.",
  "Summarize these notes into three clear action items.",
];

function Chatbox() {
  const runOrchestrator = useOrchestrator();
  const api = useApi();
  const [promptValue, setPromptValue] = useState("");
  // files attached to the next prompt, uploaded when it's sent
  const [files, setFiles] = useState<File[]>([]);
  const [fileErrors, setFileErrors] = useState<Record<number, string>>({});
  const [fileNotices, setFileNotices] = useState<string[]>([]);
  const [target, setTarget] = useState<PromptTarget>("chatgpt");
  const [promptExampleIndex, setPromptExampleIndex] = useState(0);
  const [showPromptExample, setShowPromptExample] = useState(true);
  const [isSending, setIsSending] = useState(false);
  const [sendMessage, setSendMessage] = useState("");
  const [sendError, setSendError] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [selectedDetails, setSelectedDetails] = useState<ChatTurn | null>(null);
  const [hasApiKey, setHasApiKey] = useState<boolean | null>(null);
  // the active tab's site when it's ChatGPT or Claude, which is when "Pull from chat" is shown
  const [chatTarget, setChatTarget] = useState<PromptTarget | null>(null);

  useEffect(() => {
    loadApiKey().then((key) => setHasApiKey(Boolean(key))).catch(() => setHasApiKey(false));
  }, []);

  useEffect(() => {
    // on open, the chat's draft fills an empty box. "Pull from chat" does the same on demand, replacing the text
    void pullChatDraft().then((draft) => {
      if (draft.status === "unsupported") return;
      setChatTarget(draft.target);
      setTarget(draft.target);
      if (draft.status === "pulled") setPromptValue((current) => current || draft.promptText);
    });
  }, []);

  useEffect(() => {
    if (promptValue) {
      setShowPromptExample(false);
      return;
    }

    setShowPromptExample(true);
    let transitionTimer: number | undefined;
    const cycleTimer = window.setInterval(() => {
      setShowPromptExample(false);
      transitionTimer = window.setTimeout(() => {
        setPromptExampleIndex((index) => (index + 1) % promptExamples.length);
        setShowPromptExample(true);
      }, 300);
    }, 3600);

    return () => {
      window.clearInterval(cycleTimer);
      if (transitionTimer !== undefined) window.clearTimeout(transitionTimer);
    };
  }, [promptValue]);

  const charactersLeft = MAX_PROMPT_LENGTH - promptValue.length;
  const isTooLong = charactersLeft < 0;

  // a change to the list clears the backend's refusals: their indexes no longer match the files
  function attachFiles(picked: File[]) {
    const result = addAttachments(files, picked);
    setFiles(result.files);
    setFileNotices(result.notices);
    setFileErrors({});
  }

  // Replaces the popup's text with whatever the person has typed in the chat right now
  async function pullFromChat() {
    if (isSending) return;
    setSendError("");
    setSendMessage("");
    const draft = await pullChatDraft();
    const site = draft.status !== "unsupported" && draft.target === "claude" ? "Claude" : "ChatGPT";
    if (draft.status === "pulled") {
      setTarget(draft.target);
      setPromptValue(draft.promptText);
      setSendMessage(`Pulled your draft from ${site}.`);
    } else if (draft.status === "empty") {
      setSendMessage(`The ${site} chat box is empty. Type your prompt there first.`);
    } else if (draft.status === "unreachable") {
      setSendError(`Couldn't read the ${site} chat box. Refresh the page and try again.`);
    } else {
      setChatTarget(null);
      setSendError("Open ChatGPT or Claude to pull your draft.");
    }
  }

  // Enter sends and Shift+Enter starts a new line. An Enter that confirms an IME composition (Japanese, Chinese...)
  // only ends the composition
  function sendOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void sendPrompt();
  }

  function removeFile(index: number) {
    setFiles((current) => current.filter((_, i) => i !== index));
    setFileNotices([]);
    setFileErrors({});
  }

  async function sendPrompt() {
    if (isSending) return;
    const txtPrompt = promptValue.trim();
    if (!txtPrompt) {
      setSendError("Enter a prompt first.");
      setSendMessage("");
      return;
    }
    if (isTooLong) {
      setSendError(`Prompts can be up to ${MAX_PROMPT_LENGTH.toLocaleString()} characters.`);
      setSendMessage("");
      return;
    }

    setIsSending(true);
    setSendError("");
    setSendMessage("");
    const turnId = Date.now();
    setTurns((previousTurns) => [
      ...previousTurns,
      { id: turnId, prompt: txtPrompt, target, result: null, status: "processing", wasOptimized: null,
        optimizationMessage: null, details: null, stage: null, canOptimizeFurther: false,
        optimizingFurther: false, furtherDetails: null, rewrittenByLlm: false, furtherMessage: null,
        promptSource: null, applyMessage: null, answers: [], questions: [], context: [], promptId: null },
    ]);

    try {
      const promptSource = await prepareAutoApply(target);
      // files are uploaded once, here, and the same uploads are sent with every later run of this prompt
      let context: ContextCreate[] = [];
      if (files.length) {
        setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, stage: "uploading" } : turn));
        const outcome = await uploadContextFiles(api, files);
        if ("rejected" in outcome) {
          // nothing was uploaded: the prompt and files stay in the input so the person can fix them and resend
          setFileErrors(Object.fromEntries(outcome.rejected.map(({ index, error }) => [index, error])));
          setSendError("Some files couldn't be attached. Remove them and send again.");
          setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, status: "error" } : turn));
          return;
        }
        context = outcome.context;
        setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, context } : turn));
      }
      const result = await runOrchestrator({ prompt: txtPrompt, target, context },
        (stage) => setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, stage } : turn)));
      window.dispatchEvent(new Event("prompt-history-updated"));

      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId
          ? {
              ...turn,
              result: result.finalPrompt,
              status: "complete",
              wasOptimized: result.wasOptimized,
              details: result,
              promptSource,
              canOptimizeFurther: Boolean(result.canOptimizeFurther),
              optimizationMessage: optimizationMessage(result),
              questions: clarifyingQuestions(result),
              promptId: result.prompt_id ?? null,
            }
          : turn,
      ));
      setPromptValue("");
      setFiles([]);
      setFileErrors({});
      setFileNotices([]);
      setSendMessage("Result ready.");
      const applied = await autoApplyResult(promptSource, result, target);
      setTurns((current) => current.map((turn) => turn.id === turnId
        ? { ...turn, promptSource: applied.source, applyMessage: applied.message } : turn));
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend");
      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId ? { ...turn, status: "error" } : turn,
      ));
    } finally {
      setIsSending(false);
    }
  }

  async function optimizeFurther(turnId: number, prompt: string, promptTarget: PromptTarget) {
    if (isSending) return;
    const apiKey = await loadApiKey().catch(() => "");
    if (!apiKey) {
      setSendError("Add your Anthropic API key in Settings to use Make it clearer.");
      return;
    }
    setIsSending(true);
    setSendError("");
    setSendMessage("");
    setTurns((current) => current.map((turn) => turn.id === turnId
      ? { ...turn, optimizingFurther: true, stage: null, furtherMessage: null } : turn));
    const previous = turns.find((turn) => turn.id === turnId);
    try {
      // answers given to the free questions are worked in by the rewrite
      const result = await runOrchestrator({ prompt, target: promptTarget, optimizeFurther: true, apiKey,
        answers: previous?.answers ?? [], context: previous?.context ?? [] },
        (stage) => setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, stage } : turn)));
      window.dispatchEvent(new Event("prompt-history-updated"));
      // the rewrite chose to ask instead: nothing is rewritten until the person answers its questions
      if (result.needsClarification) {
        setTurns((current) => current.map((turn) => turn.id !== turnId ? turn
          : { ...turn, optimizingFurther: false, canOptimizeFurther: false, furtherDetails: result,
            questions: clarifyingQuestions(result, turn.answers), furtherMessage: optimizationMessage(result) }));
        return;
      }
      // the same text as the free cleanup isn't a new rewrite: nothing to fill into the chat, nothing to relabel
      const keep = keepsPreviousResult(result, previous?.result);
      const applied = keep ? null : await autoApplyResult(previous?.promptSource ?? null, result, promptTarget);
      setTurns((current) => current.map((turn) => turn.id !== turnId ? turn
        : keep || !applied
          ? { ...turn, optimizingFurther: false, canOptimizeFurther: Boolean(result.error), furtherDetails: result,
            furtherMessage: result.error ? "The optional rewrite failed. Your previous result was kept."
              : result.wasOptimized ? "No further changes found. Your previous result was kept."
                : "No replacement was accepted. Your previous result was kept." }
          : { ...turn, result: result.finalPrompt, details: result, wasOptimized: result.wasOptimized,
            optimizationMessage: optimizationMessage(result), optimizingFurther: false,
            canOptimizeFurther: false, rewrittenByLlm: true, furtherDetails: null, questions: [],
            promptSource: applied.source, applyMessage: applied.message }));
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend.");
      setTurns((current) => current.map((turn) => turn.id === turnId
        ? { ...turn, optimizingFurther: false, furtherMessage: "The optional rewrite failed. Your previous result was kept." } : turn));
    } finally {
      setIsSending(false);
    }
  }

  // Runs the original prompt again with every answer so far. With an API key the AI rewrite works them in;
  // without one the free pass adds them to the end of the prompt. Either result includes the answers, so it
  // replaces the previous one even when the rewrite failed
  async function answerQuestions(turnId: number, added: ClarifyingAnswer[]) {
    if (isSending) return;
    const turn = turns.find((item) => item.id === turnId);
    if (!turn) return;
    const answers = mergeAnswers(turn.answers, added);
    const apiKey = await loadApiKey().catch(() => "");
    setIsSending(true);
    setSendError("");
    setSendMessage("");
    setTurns((current) => current.map((item) => item.id === turnId
      ? { ...item, optimizingFurther: true, stage: null, furtherMessage: null } : item));
    try {
      const result = await runOrchestrator(
        { prompt: turn.prompt, target: turn.target, answers, context: turn.context,
          ...(turn.promptId ? { prompt_id: turn.promptId } : {}),
          ...(apiKey ? { optimizeFurther: true, apiKey } : {}) },
        (stage) => setTurns((current) => current.map((item) => item.id === turnId ? { ...item, stage } : item)));
      window.dispatchEvent(new Event("prompt-history-updated"));
      const rewritten = Boolean(apiKey && result.wasOptimized && !result.error);
      setTurns((current) => current.map((item) => item.id !== turnId ? item
        : { ...item, result: result.finalPrompt, details: result, wasOptimized: result.wasOptimized,
          optimizationMessage: optimizationMessage(result), optimizingFurther: false, answers,
          questions: clarifyingQuestions(result, answers), canOptimizeFurther: Boolean(result.canOptimizeFurther),
          rewrittenByLlm: rewritten, furtherDetails: null,
          furtherMessage: result.needsClarification ? optimizationMessage(result)
            : rewritten ? "Your answers were worked into the prompt." : "Your answers were added to the prompt." }));
      const applied = await autoApplyResult(turn.promptSource, result, turn.target);
      setTurns((current) => current.map((item) => item.id === turnId
        ? { ...item, promptSource: applied.source, applyMessage: applied.message } : item));
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend.");
      setTurns((current) => current.map((item) => item.id === turnId
        ? { ...item, optimizingFurther: false, furtherMessage: "Your answers couldn't be added. Your previous result was kept." }
        : item));
    } finally {
      setIsSending(false);
    }
  }

  if (selectedDetails?.details) {
    const { details } = selectedDetails;
    const optimizerAttempts = details.optimizerAttempts ?? [];
    const validationAttempts = details.attempts ?? [];
    const hasAuditData = Boolean(details.auditResult?.severity || details.auditResult?.issues?.length
      || typeof details.auditResult?.token_count === "number" || selectedDetails.prompt !== details.finalPrompt);
    const hasOptimizerData = Boolean(optimizerAttempts.length || details.changes?.length || details.promptTypes?.length
      || details.questions?.length || selectedDetails.answers.length || typeof details.tokensSaved === "number");

    return (
      <div className="Board1 optimization-details">
        <DetailsHeader onBack={() => setSelectedDetails(null)} />
        <h2>Prompt details</h2>
        <section className="details-section details-section-original">
          <h3>Your prompt</h3>
          <p className="details-prompt">{selectedDetails.prompt}</p>
          <AttachedNames context={selectedDetails.context} />
        </section>

        {hasAuditData && <section className="details-section details-section-auditor">
          <h3>Auditor</h3>
          {details.auditResult?.severity && <p>Severity: {details.auditResult.severity}</p>}
          {typeof details.auditResult?.token_count === "number" && <p>Original tokens: {details.auditResult.token_count}</p>}
          {Boolean(details.auditResult?.issues?.length) && (
            <ul>{details.auditResult?.issues?.map((issue, index) => <li key={index}>{issue}</li>)}</ul>
          )}
          <RemovedPromptText original={selectedDetails.prompt} result={details.finalPrompt} />
        </section>}

        {hasOptimizerData && <section className="details-section details-section-optimizer">
          <h3>Optimizer</h3>
          {optimizerAttempts.length ? optimizerAttempts.map((attempt, index) => (
            <div className="details-attempt" key={index}>
              <strong>Candidate {index + 1}</strong>
              <p>{attempt.tokensSaved} tokens saved ({Math.round(attempt.percentSaved)}%)</p>
              <p>{attempt.originalTokens} → {attempt.optimizedTokens} tokens</p>
              {Boolean(attempt.changes?.length) && <><strong>Changes</strong><ul>{attempt.changes?.map((change, changeIndex) => <li key={changeIndex}>{change}</li>)}</ul></>}
              {attempt.preservedConstraints?.length ? <><strong>Requirements preserved</strong><ul>{attempt.preservedConstraints.map((item, itemIndex) => <li key={itemIndex}>{item}</li>)}</ul></> : null}
              <details><summary>Candidate prompt</summary><p className="details-prompt">{attempt.optimizedPrompt}</p></details>
            </div>
          )) : <>
            {typeof details.tokensSaved === "number" && <p>
              {details.tokensSaved} tokens saved{typeof details.percentSaved === "number" ? ` (${details.percentSaved.toFixed(1)}%)` : ""}
            </p>}
            {Boolean(details.changes?.length) && <ul>{details.changes?.map((change, index) => <li key={index}>{change}</li>)}</ul>}
          </>}
          {(selectedDetails.answers.length > 0 || details.needsClarification) && <>
            <strong>Clarifying questions</strong>
            <ul>
              {selectedDetails.answers.map((item, index) => <li key={`a${index}`}>{item.question} → {item.answer}</li>)}
              {details.needsClarification && clarifyingQuestions(details, selectedDetails.answers)
                .map((question, index) => <li key={`q${index}`}>{question}</li>)}
            </ul>
          </>}
          {details.promptTypes?.length ? <p>Prompt type: {details.promptTypes.join(", ")}</p> : null}
          <PromptCost target={selectedDetails.target} originalTokens={details.auditResult?.token_count} tokensSaved={details.tokensSaved} />
        </section>}

        {(validationAttempts.length > 0 || details.error) && <section className="details-section details-section-validator">
          <h3>Validator</h3>
          {validationAttempts.map((attempt, index) => (
            <div className="details-attempt" key={index}>
              <strong>Candidate {index + 1}: {attempt.passed ? "Passed" : "Did not pass"}</strong>
              <ValidationScore score={attempt.qualityScore} passed={attempt.passed} promptTypes={details.promptTypes ?? []} />
              <p>{attempt.reasoning}</p>
              {attempt.reactTrace ? <details><summary>Full validation review</summary><p className="details-prompt">{attempt.reactTrace}</p></details> : null}
            </div>
          ))}
          {details.error ? <p role="alert">{details.error}</p> : null}
        </section>}
        <section className="details-section details-section-result">
          <h3>Result</h3>
          <p>{details.wasOptimized ? "Optimized prompt accepted." : "Original prompt kept."}</p>
          <p className="details-prompt">{details.finalPrompt}</p>
        </section>
      </div>
    );
  }

  return (
    <div>
      <div className="Board1">
        {hasApiKey === false && <p className="api-key-missing">Enter Anthropic API key for AI rewrite</p>}
        <h2 className="composer-heading">What do you want to get done?</h2>

        <div className="chat-history">
          {turns.map((turn) => (
            <div className="chat-turn" key={turn.id}>
              <div className="chat-message user-message">
                <span className="message-label">You</span>
                <p>{turn.prompt}</p>
                <AttachedNames context={turn.context} />
              </div>
              <div className="chat-message result-message">
                <div className="result-header">
                  <span className="message-label">Result</span>
                  {turn.status === "complete" && turn.wasOptimized && <span className="result-badge">
                    {turn.rewrittenByLlm ? "Rewritten for clarity" : "Filler cut for free"}
                  </span>}
                </div>
                {turn.status === "processing" && <StageProgress stage={turn.stage} />}
                {turn.status === "error" && <p className="result-note">Could not generate a result. You can try again.</p>}
                {turn.status === "complete" && (
                  <>
                    <p className="result-text">{turn.result}</p>
                    {!turn.wasOptimized && turn.optimizationMessage
                      && <p className="result-note">{turn.optimizationMessage}</p>}
                    <PromptCost target={turn.target} originalTokens={turn.details?.auditResult?.token_count} tokensSaved={turn.details?.tokensSaved} />
                    {turn.optimizingFurther && <StageProgress stage={turn.stage} />}
                    {turn.questions.length > 0 && !turn.optimizingFurther && <ClarifyingQuestions
                      key={turn.questions.join("\n")} questions={turn.questions} disabled={isSending}
                      aiRewrite={Boolean(hasApiKey)} onSubmit={(answers) => void answerQuestions(turn.id, answers)} />}
                    {turn.furtherMessage && <p className="result-note" role="status">{turn.furtherMessage}</p>}
                    {turn.applyMessage && <p className="result-note auto-apply-message" role="status">{turn.applyMessage}</p>}
                    {((turn.canOptimizeFurther && !turn.optimizingFurther) || turn.details || turn.furtherDetails) && (
                      <div className="result-actions">
                        {turn.canOptimizeFurther && !turn.optimizingFurther && <button type="button"
                          className="optimize-further-button" disabled={isSending}
                          onClick={() => void optimizeFurther(turn.id, turn.prompt, turn.target)}>Make it clearer</button>}
                        {turn.details && (
                          <button type="button" className="view-details-button" onClick={() => setSelectedDetails(turn)}>
                            View details
                          </button>
                        )}
                        {turn.furtherDetails && <button type="button" className="view-details-button"
                          onClick={() => setSelectedDetails({ ...turn, details: turn.furtherDetails })}>
                          Optional rewrite details
                        </button>}
                      </div>
                    )}
                  </>
                )}
              </div>
            </div>
          ))}
        </div>

        <div className="composer">
          <AttachmentChips files={files} errors={fileErrors} disabled={isSending} onRemove={removeFile} />
          <div className="composer-input">
            <textarea
              className="composer-textarea"
              value={promptValue}
              aria-label="Enter a prompt"
              onChange={(event) => setPromptValue(event.target.value)}
              onKeyDown={sendOnEnter}
            />
            {!promptValue && (
              <div
                className={`prompt-example${showPromptExample ? "" : " is-fading"}`}
                aria-hidden="true"
              >
                {promptExamples[promptExampleIndex]}
              </div>
            )}
          </div>
          <div className="composer-footer">
            <AttachButton disabled={isSending} onPick={attachFiles} />
            {chatTarget && <button type="button" className="composer-pull" disabled={isSending}
              title={`Replace this text with what you've typed in ${chatTarget === "claude" ? "Claude" : "ChatGPT"}`}
              onClick={() => void pullFromChat()}>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 4v11M7 10l5 5 5-5M5 20h14" />
              </svg>
              Pull from chat
            </button>}
            {/* the full hint doesn't fit on one line beside "Pull from chat", so Shift+Enter moves to the hover text */}
            <span className="composer-hint" title="Shift+Enter for new line">
              {charactersLeft <= SHOW_COUNTER_WITHIN && (
                <span className={isTooLong ? "char-counter over-limit" : "char-counter"}
                  aria-label={`${charactersLeft} characters left`}>
                  {charactersLeft.toLocaleString()} left ·{" "}
                </span>
              )}
              {chatTarget ? "Enter to send" : "Enter to send · Shift+Enter for new line"}
            </span>
            <button
              type="button"
              className="composer-send"
              onClick={sendPrompt}
              disabled={isSending || isTooLong}
              aria-label={isSending ? "Sending prompt" : "Send prompt"}
              title={isSending ? "Sending..." : "Send prompt"}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 12h14M12 5l7 7-7 7" />
              </svg>
            </button>
          </div>
        </div>
        {fileNotices.map((notice) => <p key={notice} className="attachment-notice" role="alert">{notice}</p>)}
        {sendMessage && <p role="status">{sendMessage}</p>}
        {sendError && <p role="alert">{sendError}</p>}
      </div>
    </div>
  );
}

export default Chatbox;
