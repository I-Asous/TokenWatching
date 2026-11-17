import { useEffect, useRef, useState } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import { runAudit, type AuditResponse } from "../audit";
import AuditFindings from "../components/AuditFindings";
import AuditSummary from "../components/AuditSummary";
import { saveAuditHistory } from "../auditHistory";
import { optimizationMessage, STAGE_MESSAGES, type OrchestrationResponse } from "../orchestrator";
import ValidationScore from "../components/ValidationScore";
import RemovedPromptText from "../components/RemovedPromptText";
import DetailsHeader from "../components/DetailsHeader";
import { getPromptTarget, type CapturedPrompt, type PromptTarget } from "../promptCapture";
import { autoApplyResult, prepareAutoApply, type PromptSource } from "../autoApply";
import PromptCost from "../components/PromptCost";
import { loadApiKey } from "../settings";
import ClarificationForm from "../components/ClarificationForm";
import type { ClarificationDraft } from "../clarificationChoices";
import { simplificationQuestions } from "../simplificationQuestions";
import { acceptsClarificationResult, clarificationRequest, mergeClarifications,
  MAX_CLARIFICATION_ROUNDS, MAX_PROMPT_LENGTH, type ClarifyingAnswer } from "../clarification";

type ChatTurn = {
  id: number;
  mode: "optimize" | "audit";
  audit: AuditResponse | null;
  prompt: string;
  submittedPrompt: string;
  target: PromptTarget;
  result: string | null;
  status: "processing" | "complete" | "error";
  wasOptimized: boolean | null;
  optimizationMessage: string | null;
  details: OrchestrationResponse | null;
  stage: string | null;
  optimizingFurther: boolean;
  furtherDetails: OrchestrationResponse | null;
  furtherMessage: string | null;
  promptSource: PromptSource | null;
  applyMessage: string | null;
  clarificationAnswers: ClarifyingAnswer[];
  clarificationSkipped: string[];
  clarificationApplied: boolean;
  clarificationResult: OrchestrationResponse | null;
  clarificationDrafts: Record<string, ClarificationDraft>;
  clarificationError: string | null;
  clarificationRounds: number;
};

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
  const { userId } = useAuth();
  const api = useApi();
  const runOrchestrator = useOrchestrator();
  const [promptValue, setPromptValue] = useState("");
  const [target, setTarget] = useState<PromptTarget>("chatgpt");
  const [promptExampleIndex, setPromptExampleIndex] = useState(0);
  const [showPromptExample, setShowPromptExample] = useState(true);
  const [isSending, setIsSending] = useState(false);
  const [sendMessage, setSendMessage] = useState("");
  const [sendError, setSendError] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [selectedDetails, setSelectedDetails] = useState<ChatTurn | null>(null);
  const promptInput = useRef<HTMLTextAreaElement>(null);
  const [hasApiKey, setHasApiKey] = useState<boolean | null>(null);

  useEffect(() => {
    loadApiKey().then((key) => setHasApiKey(Boolean(key))).catch(() => setHasApiKey(false));
  }, []);

  useEffect(() => {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      const activeTab = tabs[0];
      const siteTarget = getPromptTarget(activeTab?.url ?? "");
      if (!activeTab?.id || !siteTarget) return;
      setTarget(siteTarget);

      chrome.tabs.sendMessage(activeTab.id, { action: "get_prompt_text" }, (response: CapturedPrompt | undefined) => {
        // Pages opened before the extension reload may need a refresh before capture works.
        if (chrome.runtime.lastError) return;
        if (response?.promptText) setPromptValue((current) => current || response.promptText);
      });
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

  async function sendPrompt(mode: "optimize" | "audit" = "optimize") {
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
      { id: turnId, mode, audit: null, prompt: txtPrompt, submittedPrompt: txtPrompt, target, result: null, status: "processing", wasOptimized: null,
        optimizationMessage: null, details: null, stage: null,
        optimizingFurther: false, furtherDetails: null, furtherMessage: null,
        promptSource: null, applyMessage: null, clarificationAnswers: [], clarificationSkipped: [], clarificationApplied: false, clarificationResult: null,
        clarificationDrafts: {}, clarificationError: null, clarificationRounds: 0 },
    ]);

    try {
      if (mode === "audit") {
        const audit = await runAudit(api, { prompt: txtPrompt, target });
        setTurns((current) => current.map((turn) => turn.id === turnId
          ? { ...turn, status: "complete", audit } : turn));
        try {
          if (!userId) throw new Error("No signed-in user");
          await saveAuditHistory(userId, { prompt: txtPrompt, target }, audit);
          window.dispatchEvent(new Event("prompt-history-updated"));
          setSendMessage("Audit ready and saved to local History. Your prompt was not changed.");
        } catch {
          setSendMessage("Audit ready, but it could not be saved to local History. Your findings are shown above.");
        }
        return;
      }
      const promptSource = await prepareAutoApply(target);
      const result = await runOrchestrator({ prompt: txtPrompt, target, optimizeFurther: true },
        (stage) => setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, stage } : turn)));
      const clarificationResult = simplificationQuestions(result, txtPrompt).length ? result : null;
      window.dispatchEvent(new Event("prompt-history-updated"));

      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId
          ? {
              ...turn,
              result: result.finalPrompt,
              status: "complete",
              wasOptimized: result.wasOptimized,
              details: result,
              clarificationResult,
              promptSource,
              optimizationMessage: optimizationMessage(result),
            }
          : turn,
      ));
      setPromptValue((current) => current.trim() === txtPrompt ? "" : current);
      setSendMessage(clarificationResult ? "Answer or skip the clarification questions." : "Result ready.");
      if (!clarificationResult) {
        const applied = await autoApplyResult(promptSource, result, target);
        setTurns((current) => current.map((turn) => turn.id === turnId
          ? { ...turn, promptSource: applied.source, applyMessage: applied.message } : turn));
      }
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend");
      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId ? { ...turn, status: "error" } : turn,
      ));
    } finally {
      setIsSending(false);
    }
  }

  function editSubmittedPrompt(turn: ChatTurn) {
    setPromptValue(turn.submittedPrompt);
    setTarget(turn.target);
    setSendError("");
    setSendMessage("Your submitted prompt is in the editor. Add the missing details and send it again.");
    promptInput.current?.focus();
  }

  async function submitClarification(turnId: number, updates: ClarifyingAnswer[], skipped: string[]) {
    const turn = turns.find((item) => item.id === turnId);
    if (isSending || !turn?.clarificationResult) return;
    const skippedQuestions = [...new Set([...turn.clarificationSkipped, ...skipped])];
    // Skipping everything keeps the accepted result and costs no additional run.
    if (!updates.length) {
      setIsSending(true);
      try {
        const applied = turn.details ? await autoApplyResult(turn.promptSource, turn.details, turn.target)
          : { source: turn.promptSource, message: null };
        setTurns((current) => current.map((item) => item.id === turnId ? {
          ...item, clarificationResult: null, clarificationSkipped: skippedQuestions, clarificationDrafts: {},
          clarificationRounds: MAX_CLARIFICATION_ROUNDS, promptSource: applied.source, applyMessage: applied.message,
          clarificationError: null, furtherMessage: "Questions skipped. Your current result was kept.",
        } : item));
        setSendMessage("Your current result was kept.");
      } finally {
        setIsSending(false);
      }
      return;
    }
    if (turn.clarificationRounds >= MAX_CLARIFICATION_ROUNDS) return;
    let answers: ClarifyingAnswer[];
    let request: ReturnType<typeof clarificationRequest>;
    try {
      answers = mergeClarifications(turn.clarificationAnswers, updates, skippedQuestions);
      request = clarificationRequest(turn.prompt, turn.target, answers);
    } catch (error) {
      setTurns((current) => current.map((item) => item.id === turnId
        ? { ...item, clarificationError: error instanceof Error ? error.message : "Check your answers." } : item));
      return;
    }

    setIsSending(true);
    setSendError("");
    setSendMessage("");
    setTurns((current) => current.map((item) => item.id === turnId
      ? { ...item, optimizingFurther: true, stage: null, clarificationError: null, furtherMessage: null } : item));
    try {
      const result = await runOrchestrator(request,
        (stage) => setTurns((current) => current.map((item) => item.id === turnId ? { ...item, stage } : item)));
      window.dispatchEvent(new Event("prompt-history-updated"));
      if (result.error) throw new Error(optimizationMessage(result));
      const accepted = acceptsClarificationResult(turn.result ?? turn.prompt, result, answers);
      const answersApplied = result.answersApplied === true;
      const applied = accepted ? await autoApplyResult(turn.promptSource, result, turn.target)
        : { source: turn.promptSource, message: null };
      setTurns((current) => current.map((item) => item.id === turnId ? {
        ...item,
        ...(accepted ? {
          result: result.finalPrompt, submittedPrompt: turn.prompt, details: result, wasOptimized: result.wasOptimized,
          optimizationMessage: optimizationMessage(result), clarificationApplied: answersApplied,
          promptSource: applied.source, applyMessage: applied.message,
        } : {}),
        status: "complete", optimizingFurther: false,
        furtherDetails: accepted ? null : result,
        furtherMessage: accepted ? null : "No shorter rewrite was accepted. Your current result was kept.",
        clarificationAnswers: answers, clarificationSkipped: skippedQuestions,
        clarificationResult: null, clarificationDrafts: {}, clarificationError: null,
        clarificationRounds: item.clarificationRounds + 1,
      } : item));
      setSendMessage(accepted ? "Rewrite ready." : "Your current shorter result was kept.");
      const previous = turns.find((turn) => turn.id === turnId);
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
            canOptimizeFurther: false, rewrittenByLlm: true, furtherDetails: null,
            promptSource: applied.source, applyMessage: applied.message }));
    } catch (error) {
      setTurns((current) => current.map((item) => item.id === turnId ? {
        ...item, optimizingFurther: false,
        clarificationError: error instanceof Error ? error.message : "Could not reach the backend. Please try again.",
      } : item));
    } finally {
      setIsSending(false);
    }
  }

  if (selectedDetails?.mode === "audit" && selectedDetails.audit) {
    return <div className="Board1 optimization-details">
      <DetailsHeader title="Audit details" onBack={() => setSelectedDetails(null)} />
      <section className="details-section details-section-original">
        <h3>Your prompt</h3>
        <p className="details-prompt">{selectedDetails.prompt}</p>
      </section>
      <section className="details-section details-section-auditor">
        <h3>Auditor</h3>
        <AuditFindings result={selectedDetails.audit} target={selectedDetails.target} />
      </section>
    </div>;
  }

  if (selectedDetails?.details) {
    const { details } = selectedDetails;
    const optimizerAttempt = details.optimizerAttempts?.find((attempt) => attempt.optimizedPrompt === details.finalPrompt);
    const validationAttempt = (details.attempts ?? [])
      .filter((attempt) => attempt.passed && attempt.optimizedPrompt === details.finalPrompt
        && Number.isFinite(attempt.qualityScore))
      .sort((a, b) => b.qualityScore - a.qualityScore)[0];
    const hasAuditData = Boolean(details.auditResult?.severity || details.auditResult?.issues?.length
      || typeof details.auditResult?.token_count === "number" || selectedDetails.submittedPrompt !== details.finalPrompt);
    const hasOptimizerData = Boolean(optimizerAttempt || details.changes?.length || details.promptTypes?.length
      || details.questions?.length || typeof details.tokensSaved === "number");

    return (
      <div className="Board1 optimization-details">
        <DetailsHeader title="Prompt details" onBack={() => setSelectedDetails(null)} />
        <section className="details-section details-section-original">
          <h3>Your prompt</h3>
          <p className="details-prompt">{selectedDetails.prompt}</p>
        </section>

        {selectedDetails.clarificationAnswers.length > 0 && <section className="details-section details-section-original">
          <h3>Details you provided</h3>
          <dl className="clarification-answer-summary">
            {selectedDetails.clarificationAnswers.map((answer) => <div key={answer.question}>
              <dt>{answer.question}</dt><dd>{answer.answer}</dd>
            </div>)}
          </dl>
        </section>}

        {hasAuditData && <section className="details-section details-section-auditor">
          <h3>Auditor</h3>
          {details.auditResult?.severity && <p>Severity: {details.auditResult.severity}</p>}
          {typeof details.auditResult?.token_count === "number" && <p>Original tokens: {details.auditResult.token_count}</p>}
          {Boolean(details.auditResult?.issues?.length) && (
            <ul className="auditor-issue-list">{details.auditResult?.issues?.map((issue, index) => <li key={index}>{issue}</li>)}</ul>
          )}
          <RemovedPromptText original={selectedDetails.submittedPrompt} result={details.finalPrompt} />
        </section>}

        {hasOptimizerData && <section className="details-section details-section-optimizer">
          <h3>Optimizer</h3>
          {optimizerAttempt ? (
            <div className="details-attempt">
              <strong>Selected result</strong>
              <p>{optimizerAttempt.tokensSaved} tokens saved ({Math.round(optimizerAttempt.percentSaved)}%)</p>
              <p>{optimizerAttempt.originalTokens} → {optimizerAttempt.optimizedTokens} tokens</p>
              {Boolean(optimizerAttempt.changes?.length) && <><strong>Changes</strong><ul>{optimizerAttempt.changes?.map((change, changeIndex) => <li key={changeIndex}>{change}</li>)}</ul></>}
              {optimizerAttempt.preservedConstraints?.length ? <><strong>Requirements preserved</strong><ul>{optimizerAttempt.preservedConstraints.map((item, itemIndex) => <li key={itemIndex}>{item}</li>)}</ul></> : null}
            </div>
          ) : <>
            {typeof details.tokensSaved === "number" && <p>
              {details.tokensSaved} tokens saved{typeof details.percentSaved === "number" ? ` (${details.percentSaved.toFixed(1)}%)` : ""}
            </p>}
            {Boolean(details.changes?.length) && <ul>{details.changes?.map((change, index) => <li key={index}>{change}</li>)}</ul>}
          </>}
          {details.needsClarification && <>
            <ul>{details.questions?.map((question, index) => <li key={index}>{question}</li>)}</ul>
          </>}
          {details.promptTypes?.length ? <p>Prompt type: {details.promptTypes.join(", ")}</p> : null}
          <PromptCost target={selectedDetails.target} originalTokens={details.auditResult?.token_count} tokensSaved={details.tokensSaved} />
        </section>}

        {(validationAttempt || details.error) && <section className="details-section details-section-validator">
          <h3>Validator</h3>
          {validationAttempt && (
            <div className="details-attempt">
              <strong>Passed</strong>
              <ValidationScore score={validationAttempt.qualityScore} passed={validationAttempt.passed} promptTypes={details.promptTypes ?? []} />
              <p>{validationAttempt.reasoning}</p>
              {validationAttempt.reactTrace ? <details><summary>Full validation review</summary><p className="details-prompt">{validationAttempt.reactTrace}</p></details> : null}
            </div>
          )}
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
        <h4 className="enter">Enter Prompt</h4>

        <div className="chat-history">
          {turns.map((turn) => (
            <div className="chat-turn" key={turn.id}>
              <div className="chat-message user-message">
                <span className="message-label">You</span>
                <p>{turn.prompt}</p>
                {turn.clarificationAnswers.length > 0 && <details className="clarification-submitted">
                  <summary>Details you provided</summary>
                  <dl className="clarification-answer-summary">
                    {turn.clarificationAnswers.map((answer) => <div key={answer.question}>
                      <dt>{answer.question}</dt><dd>{answer.answer}</dd>
                    </div>)}
                  </dl>
                </details>}
              </div>
              <div className="chat-message result-message">
                <span className="message-label">{turn.mode === "audit" ? "Audit" : "Result"}</span>
                {turn.status === "processing" && (turn.mode === "audit"
                  ? <p className="progress" role="status"><span className="spinner" aria-hidden="true" />Auditing your prompt…</p>
                  : <StageProgress stage={turn.stage} />)}
                {turn.status === "error" && <p>{turn.mode === "audit"
                  ? "Could not audit this prompt. You can try again."
                  : "Could not generate a result. You can try again."}</p>}
                {turn.status === "complete" && turn.mode === "audit" && turn.audit && <>
                  <AuditFindings result={turn.audit} target={turn.target} />
                  <button type="button" className="view-details-button" onClick={() => setSelectedDetails(turn)}>
                    View audit details
                  </button>
                </>}
                {turn.status === "complete" && turn.mode === "optimize" && (
                  <>
                    <p>{turn.result}</p>
                    <PromptCost target={turn.target} originalTokens={turn.details?.auditResult?.token_count} tokensSaved={turn.details?.tokensSaved} />
                    <AuditSummary audit={turn.details?.auditResult} />
                    <small>
                      {turn.clarificationResult ? "Answer the questions below, or skip them to keep your result." : turn.clarificationApplied
                        ? "Optimized with your selected answers"
                        : turn.wasOptimized
                        ? "Optimized prompt ready."
                        : turn.optimizationMessage}
                    </small>
                    {turn.optimizingFurther && <StageProgress stage={turn.stage} />}
                    {turn.clarificationResult && <>
                      <ClarificationForm
                        key={`${turn.id}-${turn.clarificationRounds}`}
                        questions={simplificationQuestions(turn.clarificationResult, turn.prompt, turn.clarificationAnswers, turn.clarificationSkipped)}
                        promptTypes={turn.clarificationResult.promptTypes ?? []}
                        drafts={turn.clarificationDrafts}
                        onDraftChange={(question, value) => setTurns((current) => current.map((item) => item.id === turn.id
                          ? { ...item, clarificationDrafts: { ...item.clarificationDrafts, [question]: value }, clarificationError: null } : item))}
                        disabled={isSending}
                        onSubmit={(answers, skipped) => void submitClarification(turn.id, answers, skipped)}
                      />
                      {turn.clarificationError && <p className="clarification-error" role="alert">{turn.clarificationError}</p>}
                      {turn.clarificationError && <button type="button" className="view-details-button" disabled={isSending} onClick={() => editSubmittedPrompt(turn)}>
                        Edit submitted prompt
                      </button>}
                      <button type="button" className="view-details-button" disabled={isSending}
                        onClick={() => void submitClarification(turn.id, [], simplificationQuestions(turn.clarificationResult!, turn.prompt, turn.clarificationAnswers, turn.clarificationSkipped))}>
                        Skip all questions
                      </button>
                    </>}
                    {turn.furtherMessage && <p role="status">{turn.furtherMessage}</p>}
                    {turn.applyMessage && <p className="auto-apply-message" role="status">{turn.applyMessage}</p>}
                    {turn.details && (
                      <button type="button" className="view-details-button" onClick={() => setSelectedDetails(turn)}>
                        View details
                      </button>
                    )}
                    {turn.furtherDetails && <button type="button" className="view-details-button"
                      onClick={() => setSelectedDetails({ ...turn, details: turn.furtherDetails })}>
                      View follow-up details
                    </button>}
                  </>
                )}
              </div>
            </div>
          ))}
        </div>

        <div className="prompt-input-wrap">
          <textarea
            ref={promptInput}
            className="promptext"
            value={promptValue}
            aria-label="Enter a prompt"
            onChange={(event) => setPromptValue(event.target.value)}
          />
          {!promptValue && (
            <div
              className={`prompt-example${showPromptExample ? "" : " is-fading"}`}
              aria-hidden="true"
            >
              {promptExamples[promptExampleIndex]}
            </div>
          )}
          <button
            type="button"
            className="prompt-send-button"
            onClick={() => void sendPrompt("optimize")}
            disabled={isSending || isTooLong}
            aria-label="Optimize prompt"
            title="Optimize prompt"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M5 12h14M12 5l7 7-7 7" />
            </svg>
          </button>
          {charactersLeft <= SHOW_COUNTER_WITHIN && (
            <span
              className={isTooLong ? "char-counter over-limit" : "char-counter"}
              aria-label={`${charactersLeft} characters left`}
            >
              {charactersLeft.toLocaleString()}
            </span>
          )}
        </div>
        <div className="prompt-audit-actions">
          <button type="button" className="audit-only-button" disabled={isSending || isTooLong || !promptValue.trim()}
            onClick={() => void sendPrompt("audit")}>
            {isSending && turns.some((turn) => turn.mode === "audit" && turn.status === "processing")
              ? "Auditing…" : "Audit only"}
          </button>
          <span>Check this prompt without rewriting it.</span>
        </div>
        {sendMessage && <p role="status">{sendMessage}</p>}
        {sendError && <p role="alert">{sendError}</p>}
      </div>
    </div>
  );
}

export default Chatbox;
