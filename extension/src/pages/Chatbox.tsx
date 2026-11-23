import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import { runAudit, type AuditResponse } from "../audit";
import AuditFindings from "../components/AuditFindings";
import AuditSummary from "../components/AuditSummary";
import { saveAuditHistory } from "../auditHistory";
import { clarifyingQuestions, mergeAnswers, MAX_PROMPT_LENGTH, optimizationMessage, STAGE_MESSAGES, type ClarifyingAnswer, type OrchestrationResponse } from "../orchestrator";
import { addAttachments, contextName, uploadContextFiles } from "../context";
import type { ContextCreate } from "../contextTypes";
import AttachmentChips, { AttachButton } from "../components/AttachmentPicker";
import ClarifyingQuestions from "../components/ClarifyingQuestions";
import ValidationScore from "../components/ValidationScore";
import RemovedPromptText from "../components/RemovedPromptText";
import DetailsHeader from "../components/DetailsHeader";
import type { PromptTarget } from "../promptCapture";
import { autoApplyResult, prepareAutoApply, pullChatDraft, type PromptSource } from "../autoApply";
import { loadApiKey } from "../settings";
import PipelineTrace from "../components/PipelineTrace";
import { advancePipelineRun, finishPipelineRun, startPipelineRun, pipelineStageLabel, type PipelineRun } from "../pipelineTrace";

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
  answers: ClarifyingAnswer[];
  questions: string[];
  context: ContextCreate[];
  traceRuns: PipelineRun[];
  promptId: number | null;

};

function AttachedNames({ context }: { context: ContextCreate[] }) {
  if (!context.length) return null;
  return <p className="turn-attachments">Attached: {context.map(contextName).join(", ")}</p>;
}

const SHOW_COUNTER_WITHIN = 10000;

function StageProgress({ stage, runs }: { stage: string | null; runs: PipelineRun[] }) {
  const steps = runs.at(-1)?.steps ?? [];
  const resumedOptimizer = stage === "optimizing" && steps.at(-2)?.stage === "validating";
  return <p className="progress" role="status"><span className="spinner" aria-hidden="true" />
    {resumedOptimizer ? pipelineStageLabel("optimizing", "validating") : STAGE_MESSAGES[stage ?? ""] ?? "Working on your prompt…"}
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
  const [files, setFiles] = useState<File[]>([]);
  const [fileErrors, setFileErrors] = useState<Record<number, string>>({});
  const [fileNotices, setFileNotices] = useState<string[]>([]);
  const [chatTarget, setChatTarget] = useState<PromptTarget | null>(null);
  const [target, setTarget] = useState<PromptTarget>("chatgpt");
  const [promptExampleIndex, setPromptExampleIndex] = useState(0);
  const [showPromptExample, setShowPromptExample] = useState(true);
  const [isSending, setIsSending] = useState(false);
  const [sendMessage, setSendMessage] = useState("");
  const [sendError, setSendError] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [selectedDetails, setSelectedDetails] = useState<ChatTurn | null>(null);
  const promptInput = useRef<HTMLTextAreaElement>(null);
  const conversationPanel = useRef<HTMLElement>(null);
  const previousTurnCount = useRef(0);
  const followLatest = useRef(true);
  const [hasApiKey, setHasApiKey] = useState<boolean | null>(null);

  useEffect(() => {
    const panel = conversationPanel.current;
    if (!panel) return;
    if (turns.length > previousTurnCount.current || followLatest.current) {
      panel.scrollTop = panel.scrollHeight;
    }
    previousTurnCount.current = turns.length;
  }, [turns, selectedDetails]);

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
    if (turns.length > 0) return;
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
  }, [promptValue, turns.length]);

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

  function recordStage(turnId: number, stage: string) {
    setTurns((current) => current.map((turn) => turn.id === turnId
      ? { ...turn, stage, traceRuns: advancePipelineRun(turn.traceRuns, stage) } : turn));
  }

  async function sendPrompt(mode: "optimize" | "audit" = "optimize", previousTurn?: ChatTurn) {
    if (isSending) return;
    const txtPrompt = (previousTurn?.result ?? promptValue).trim();
    const promptTarget = previousTurn?.target ?? target;
    if (!txtPrompt) {
      setSendError("Enter a prompt first.");
      setSendMessage("");
      return;
    }
    if (txtPrompt.length > MAX_PROMPT_LENGTH) {
      setSendError(`Prompts can be up to ${MAX_PROMPT_LENGTH.toLocaleString()} characters.`);
      setSendMessage("");
      return;
    }

    setIsSending(true);
    setSendError("");
    setSendMessage("");
    const turnId = Math.max(Date.now(), (turns.at(-1)?.id ?? 0) + 1);
    setTurns((previousTurns) => [
      ...previousTurns,
      { id: turnId, mode, audit: null, prompt: txtPrompt, submittedPrompt: txtPrompt, target: promptTarget, result: null, status: "processing", wasOptimized: null,
        optimizationMessage: null, details: null, stage: null,
        optimizingFurther: false, furtherDetails: null, furtherMessage: null,
        promptSource: null, applyMessage: null, answers: [], questions: [], context: previousTurn?.context ?? [],
        traceRuns: [startPipelineRun(mode === "audit" ? "Audit" : previousTurn ? "Reoptimization" : "Optimization")], promptId: null },

    ]);

    try {
      if (mode === "audit") {
        recordStage(turnId, "audit-request");
        const audit = await runAudit(api, { prompt: txtPrompt, target });
        setTurns((current) => current.map((turn) => turn.id === turnId
          ? { ...turn, status: "complete", audit, traceRuns: finishPipelineRun(turn.traceRuns, "complete") } : turn));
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
      const promptSource = await prepareAutoApply(promptTarget);
      // files are uploaded once, here, and the same uploads are sent with every later run of this prompt
      let context: ContextCreate[] = previousTurn?.context ?? [];
      if (!previousTurn && files.length) {
        recordStage(turnId, "uploading");
        const outcome = await uploadContextFiles(api, files);
        if ("rejected" in outcome) {
          // nothing was uploaded: the prompt and files stay in the input so the person can fix them and resend
          setFileErrors(Object.fromEntries(outcome.rejected.map(({ index, error }) => [index, error])));
          setSendError("Some files couldn't be attached. Remove them and send again.");
          setTurns((current) => current.map((turn) => turn.id === turnId
            ? { ...turn, status: "error", traceRuns: finishPipelineRun(turn.traceRuns, "failed") } : turn));
          return;
        }
        context = outcome.context;
        setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, context } : turn));
      }
      const result = await runOrchestrator({ prompt: txtPrompt, target: promptTarget, context, optimizeFurther: true },
        (stage) => recordStage(turnId, stage));
      const questions = clarifyingQuestions(result);
      window.dispatchEvent(new Event("prompt-history-updated"));

      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId
          ? {
              ...turn,
              result: result.finalPrompt,
              status: "complete",
              wasOptimized: result.wasOptimized,
              details: result,
              promptId: result.prompt_id ?? null,
              questions,
              promptSource,
              optimizationMessage: optimizationMessage(result),
              traceRuns: finishPipelineRun(turn.traceRuns, result.error ? "failed" : questions.length ? "needs-input" : "complete"),

            }
          : turn,
      ));
      if (!previousTurn) {
        setPromptValue((current) => current.trim() === txtPrompt ? "" : current);
        setFiles([]);
        setFileErrors({});
        setFileNotices([]);
      }
      setSendMessage(questions.length ? "Answer or skip the clarification questions." : "Result ready.");
      if (!questions.length) {
        const applied = await autoApplyResult(promptSource, result, promptTarget);
        setTurns((current) => current.map((turn) => turn.id === turnId
          ? { ...turn, promptSource: applied.source, applyMessage: applied.message } : turn));
      }
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend");
      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId ? { ...turn, status: "error", traceRuns: finishPipelineRun(turn.traceRuns, "failed") } : turn,
      ));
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
      ? { ...item, optimizingFurther: true, stage: null, furtherMessage: null,
        traceRuns: [...item.traceRuns, startPipelineRun("Clarification rerun")] } : item));
    try {
      const result = await runOrchestrator(
        { prompt: turn.prompt, target: turn.target, answers, context: turn.context,
          ...(turn.promptId ? { prompt_id: turn.promptId } : {}),
          ...(apiKey ? { optimizeFurther: true, apiKey } : {}) },
        (stage) => recordStage(turnId, stage));
      window.dispatchEvent(new Event("prompt-history-updated"));
      const rewritten = Boolean(apiKey && result.wasOptimized && !result.error);
      setTurns((current) => current.map((item) => item.id !== turnId ? item
        : { ...item, result: result.finalPrompt, details: result, wasOptimized: result.wasOptimized,
          optimizationMessage: optimizationMessage(result), optimizingFurther: false, answers,
          questions: clarifyingQuestions(result, answers),
          submittedPrompt: result.originalPrompt ?? item.prompt, promptId: result.prompt_id ?? item.promptId, furtherDetails: null,
          traceRuns: finishPipelineRun(item.traceRuns, result.error ? "failed" : clarifyingQuestions(result, answers).length ? "needs-input" : "complete"),
          furtherMessage: result.needsClarification ? optimizationMessage(result)
            : rewritten ? "Your answers were worked into the prompt." : "Your answers were added to the prompt." }));
      const applied = clarifyingQuestions(result, answers).length ? { source: turn.promptSource, message: null }
        : await autoApplyResult(turn.promptSource, result, turn.target);
      setTurns((current) => current.map((item) => item.id === turnId
        ? { ...item, promptSource: applied.source, applyMessage: applied.message } : item));
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend.");
      setTurns((current) => current.map((item) => item.id === turnId
        ? { ...item, optimizingFurther: false, furtherMessage: "Your answers couldn't be added. Your previous result was kept.",
          traceRuns: finishPipelineRun(item.traceRuns, "failed") }
        : item));
    } finally {
      setIsSending(false);
    }
  }

  const selectedTraceRuns = selectedDetails
    ? turns.find((turn) => turn.id === selectedDetails.id)?.traceRuns ?? selectedDetails.traceRuns : [];

  if (selectedDetails?.mode === "audit" && selectedDetails.audit) {
    return <div className="Board1 optimization-details">
      <DetailsHeader title="Audit details" onBack={() => setSelectedDetails(null)} />
      <PipelineTrace runs={selectedTraceRuns} />
      <section className="details-section details-section-original">
        <h3>Your prompt</h3>
        <p className="details-prompt">{selectedDetails.prompt}</p>
          <AttachedNames context={selectedDetails.context} />
      </section>
      <section className="details-section details-section-auditor">
        <h3>Auditor</h3>
        <AuditFindings result={selectedDetails.audit} />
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
    const originalTokens = optimizerAttempt?.originalTokens ?? details.auditResult?.token_count;
    const savedTokens = optimizerAttempt?.tokensSaved ?? details.tokensSaved;
    const optimizedTokens = optimizerAttempt?.optimizedTokens ?? (originalTokens != null && savedTokens != null
      ? Math.max(0, originalTokens - savedTokens) : undefined);
    const savedPercent = optimizerAttempt?.percentSaved ?? details.percentSaved;
    const optimizerChanges = optimizerAttempt?.changes ?? details.changes ?? [];
    const hasOptimizerData = Boolean(optimizerAttempt || details.changes?.length || details.promptTypes?.length
      || details.questions?.length || typeof details.tokensSaved === "number");

    return (
      <div className="Board1 optimization-details">
        <DetailsHeader title="Prompt details" onBack={() => setSelectedDetails(null)} />
        <PipelineTrace runs={selectedTraceRuns} />
        <section className="details-section details-section-original">
          <h3>Your prompt</h3>
          <p className="details-prompt">{selectedDetails.prompt}</p>
          <AttachedNames context={selectedDetails.context} />
        </section>

        {selectedDetails.answers.length > 0 && <section className="details-section details-section-original">
          <h3>Clarification answers</h3>
          <dl className="clarification-answer-summary">
            {selectedDetails.answers.map((answer) => <div key={answer.question}>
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
          <div className="optimizer-section-heading">
            <h3>Optimizer</h3>
            {optimizerAttempt && <span className="optimizer-selection">Selected result</span>}
          </div>
          {typeof savedTokens === "number" && <div className="optimizer-savings">
            <div><span>Tokens saved</span><strong>{savedTokens.toLocaleString()}</strong></div>
            {typeof savedPercent === "number" && <span className="optimizer-reduction">{savedPercent.toFixed(1)}% reduction</span>}
          </div>}
          {(typeof originalTokens === "number" || typeof optimizedTokens === "number") && <div className="optimizer-token-comparison" role="group" aria-label="Token comparison">
            {typeof originalTokens === "number" && <dl><dt>Original</dt><dd>{originalTokens.toLocaleString()} <small>tokens</small></dd></dl>}
            {typeof originalTokens === "number" && typeof optimizedTokens === "number" && <span aria-hidden="true">→</span>}
            {typeof optimizedTokens === "number" && <dl><dt>Optimized</dt><dd>{optimizedTokens.toLocaleString()} <small>tokens</small></dd></dl>}
          </div>}
          {optimizerChanges.length > 0 && <div className="optimizer-notes">
            <h4>Changes made</h4>
            <ul>{optimizerChanges.map((change, index) => <li key={index}>{change}</li>)}</ul>
          </div>}
          {Boolean(optimizerAttempt?.preservedConstraints?.length) && <div className="optimizer-notes">
            <h4>Requirements preserved</h4>
            <ul>{optimizerAttempt?.preservedConstraints?.map((item, index) => <li key={index}>{item}</li>)}</ul>
          </div>}
          {details.needsClarification && Boolean(details.questions?.length) && <div className="optimizer-notes">
            <h4>Clarification needed</h4>
            <ul>{details.questions?.map((question, index) => <li key={index}>{question}</li>)}</ul>
          </div>}
          {Boolean(details.promptTypes?.length) && <div className="optimizer-types" aria-label="Prompt types">
            <span>Prompt type</span>{details.promptTypes?.map((type, index) => <span className="optimizer-type" key={index}>{type}</span>)}
          </div>}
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
    <main className={`Board1 optimize-workspace${turns.length > 0 ? " has-conversation" : ""}`}>
      <header className="optimize-header">
        <h2 className="composer-heading">Optimize your prompt</h2>
        <p>Make your prompt shorter while keeping its meaning.</p>
      </header>
      {turns.length > 0 && <section className="prompt-results-section" aria-labelledby="prompt-results-heading" ref={conversationPanel}
        onScroll={(event) => {
          const panel = event.currentTarget;
          followLatest.current = panel.scrollHeight - panel.clientHeight - panel.scrollTop < 60;
        }}>
        <h3 id="prompt-results-heading">Results <span>{turns.length}</span></h3>
        <div className="chat-history">
          {turns.map((turn) => (
            <div className={`chat-turn${turn.mode === "audit" ? " chat-turn-audit" : ""}`} key={turn.id}>
              <div className="chat-message user-message">
                <span className="message-label">You</span>
                <p>{turn.prompt}</p>
                <AttachedNames context={turn.context} />
                {turn.answers.length > 0 && <details className="clarification-submitted">
                  <summary>Details you provided</summary>
                  <dl className="clarification-answer-summary">
                    {turn.answers.map((answer) => <div key={answer.question}>
                      <dt>{answer.question}</dt><dd>{answer.answer}</dd>
                    </div>)}
                  </dl>
                </details>}
              </div>
              <div className="chat-message result-message">
                <span className="message-label">{turn.mode === "audit" ? "Audit" : "Result"}</span>
                {turn.status === "processing" && (turn.mode === "audit"
                  ? <p className="progress" role="status"><span className="spinner" aria-hidden="true" />Auditing your prompt…</p>
                  : <StageProgress stage={turn.stage} runs={turn.traceRuns} />)}
                {turn.status === "error" && <p>{turn.mode === "audit"
                  ? "Could not audit this prompt. You can try again."
                  : "Could not generate a result. You can try again."}</p>}
                {turn.status === "complete" && turn.mode === "audit" && turn.audit && <>
                  <AuditFindings result={turn.audit} />
                  <button type="button" className="view-details-button" onClick={() => setSelectedDetails(turn)}>
                    View audit details
                  </button>
                </>}
                {turn.status === "complete" && turn.mode === "optimize" && (
                  <>
                    <p className="result-prompt">{turn.result}</p>
                    <AuditSummary audit={turn.details?.auditResult} />
                    <small>
                      {turn.wasOptimized ? "Optimized prompt ready." : turn.optimizationMessage}
                    </small>
                    {turn.optimizingFurther && <StageProgress stage={turn.stage} runs={turn.traceRuns} />}
                    {turn.questions.length > 0 && !turn.optimizingFurther && <>
                      <ClarifyingQuestions key={turn.questions.join("\n")} questions={turn.questions} disabled={isSending}
                        aiRewrite={Boolean(hasApiKey)} onSubmit={(answers) => void answerQuestions(turn.id, answers)} />
                      <button type="button" className="view-details-button" disabled={isSending}
                        onClick={() => setTurns((current) => current.map((item) => item.id === turn.id
                          ? { ...item, questions: [], furtherMessage: "Questions skipped. Your current result was kept." } : item))}>
                        Skip clarification questions
                      </button>
                    </>}
                    {turn.furtherMessage && <p role="status">{turn.furtherMessage}</p>}
                    {turn.applyMessage && <p className="auto-apply-message" role="status">{turn.applyMessage}</p>}
                    <div className="chat-result-actions">
                      <button type="button" className="turn-reoptimize-button" disabled={isSending || !turn.result?.trim()}
                        title="Run this result through optimization again" onClick={() => void sendPrompt("optimize", turn)}>
                        Reoptimize
                      </button>
                      {turn.details && (
                        <button type="button" className="view-details-button" onClick={() => setSelectedDetails(turn)}>
                          View details
                        </button>
                      )}
                      {turn.furtherDetails && <button type="button" className="view-details-button"
                        onClick={() => setSelectedDetails({ ...turn, details: turn.furtherDetails })}>
                        View follow-up details
                      </button>}
                    </div>

                  </>
                )}
              </div>
              <div className="chat-turn-trace"><PipelineTrace runs={turn.traceRuns} /></div>
            </div>
          ))}
        </div>
        {sendMessage && <p className="prompt-feedback" role="status">{sendMessage}</p>}
      </section>}
      <section className="prompt-editor-section" aria-labelledby="prompt-editor-heading">
        <h3 id="prompt-editor-heading">{turns.length > 0 ? "Next prompt" : "Your prompt"}</h3>
        {hasApiKey === false && <p className="api-key-missing">Enter Anthropic API key in Settings for AI rewrite.</p>}
        <div className="composer">
          <AttachmentChips files={files} errors={fileErrors} disabled={isSending} onRemove={removeFile} />
          <div className="composer-input">
            <textarea
              ref={promptInput}
              className="composer-textarea"
              value={promptValue}
              aria-label="Enter a prompt"
              title="Enter to send · Shift+Enter for new line"
              onChange={(event) => setPromptValue(event.target.value)}
              onKeyDown={sendOnEnter}
            />
            {!promptValue && (
              <div
                className={`prompt-example${showPromptExample ? "" : " is-fading"}`}
                aria-hidden="true"
              >
                {turns.length > 0 ? "Write your next prompt…" : promptExamples[promptExampleIndex]}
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
            <button type="button" className="audit-only-button" title="Check this prompt without rewriting it" disabled={isSending || isTooLong || !promptValue.trim()}
              onClick={() => void sendPrompt("audit")}>
              {isSending && turns.some((turn) => turn.mode === "audit" && turn.status === "processing")
                ? "Auditing…" : "Audit only"}
            </button>
            <button
              type="button"
              className="composer-send"
              onClick={() => void sendPrompt("optimize")}
              disabled={isSending || isTooLong || !promptValue.trim()}
              aria-label="Optimize prompt"
              title={isSending ? "Sending..." : "Optimize prompt"}
            >
              <span>Optimize</span>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 12h14M12 5l7 7-7 7" />
              </svg>
            </button>
          </div>
          {(turns.length === 0 || charactersLeft <= SHOW_COUNTER_WITHIN) && <span className="composer-hint" title="Shift+Enter for new line">
            {charactersLeft <= SHOW_COUNTER_WITHIN && (
              <span className={isTooLong ? "char-counter over-limit" : "char-counter"}
                aria-label={`${charactersLeft} characters left`}>
                {charactersLeft.toLocaleString()} left ·{" "}
              </span>
            )}
            {turns.length === 0 && (chatTarget ? "Enter to send" : "Enter to send · Shift+Enter for new line")}
          </span>}
        </div>
        {fileNotices.map((notice) => <p key={notice} className="attachment-notice" role="alert">{notice}</p>)}
        {sendError && <p className="prompt-feedback" role="alert">{sendError}</p>}
      </section>
    </main>
  );
}

export default Chatbox;
