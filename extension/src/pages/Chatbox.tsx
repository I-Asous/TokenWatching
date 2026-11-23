import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import { runAudit, type AuditResponse } from "../audit";
import AuditFindings from "../components/AuditFindings";
import AuditSummary from "../components/AuditSummary";
import { saveAuditHistory } from "../auditHistory";
import { agentMessage, askedQuestions, canReply, keepsPreviousResult, userMessage, MAX_PROMPT_LENGTH, optimizationMessage, STAGE_MESSAGES, type ChatMessage, type OrchestrationResponse } from "../orchestrator";
import { addAttachments, contextName, uploadContextFiles } from "../context";
import type { ContextCreate } from "../contextTypes";
import AttachmentChips, { AttachButton } from "../components/AttachmentPicker";
import ChatReply from "../components/ChatReply";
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
  // the chat about this prompt after its first result: the agent's replies and questions, and the person's replies
  thread: ChatMessage[];
  // the questions the agent is waiting on, if it asked this round
  questions: string[];
  context: ContextCreate[];
  traceRuns: PipelineRun[];
  promptId: number | null;

};

function AttachedNames({ context }: { context: ContextCreate[] }) {
  if (!context.length) return null;
  return <p className="turn-attachments">Attached: {context.map(contextName).join(", ")}</p>;
}

// The chat under a result. The agent's first message is left out when it says nothing (a plain result)
function ChatThread({ thread }: { thread: ChatMessage[] }) {
  const shown = thread.filter((message) => message.content.trim() || message.questions?.length);
  if (!shown.length) return null;
  return <div className="chat-thread" aria-label="Conversation about this prompt">
    {shown.map((message, index) => message.role === "user"
      ? <div className="chat-bubble from-user" key={index}>
          <span className="message-label">You</span><p>{message.content}</p>
        </div>
      : <div className="chat-bubble from-agent" key={index}>
          <span className="message-label">Token Watching</span>
          {message.content.trim() && <p>{message.content}</p>}
          {Boolean(message.questions?.length) && <ul>{message.questions?.map((question) => <li key={question}>{question}</li>)}</ul>}
        </div>)}
  </div>;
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
        promptSource: null, applyMessage: null, thread: [], questions: [], context: previousTurn?.context ?? [],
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
      // the free cleanup is shown as soon as the backend has it, while the AI rewrite still runs
      const result = await runOrchestrator({ prompt: txtPrompt, target: promptTarget, context, optimizeFurther: true },
        (stage) => recordStage(turnId, stage),
        (draft) => setTurns((current) => current.map((turn) => turn.id === turnId && turn.status === "processing"
          ? { ...turn, result: draft.finalPrompt } : turn)));
      const questions = askedQuestions(result);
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
              thread: [agentMessage(result)],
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
      setSendMessage(questions.length ? "Answer the questions below, or skip them." : "Result ready.");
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

  // Sends the person's reply with the original prompt and the whole thread so far. The agent replies, asks again or
  // rewrites with the thread as guidance; nothing from the chat is pasted into the prompt. A new rewrite replaces the
  // result only when one was accepted; when it asks again, or nothing better passed, the current result stays.
  // Resolves false when the reply couldn't be sent, so the box gets the draft back
  async function sendReply(turnId: number, text: string): Promise<boolean> {
    if (isSending) return false;
    const turn = turns.find((item) => item.id === turnId);
    if (!turn || !canReply(turn.thread)) return false;
    const thread = [...turn.thread, userMessage(text)];
    setIsSending(true);
    setSendError("");
    setSendMessage("");
    setTurns((current) => current.map((item) => item.id === turnId
      ? { ...item, thread, questions: [], optimizingFurther: true, stage: null, furtherMessage: null,
        traceRuns: [...item.traceRuns, startPipelineRun("Chat reply")] } : item));
    try {
      const result = await runOrchestrator(
        { prompt: turn.prompt, target: turn.target, conversation: thread, context: turn.context,
          ...(turn.promptId ? { prompt_id: turn.promptId } : {}), optimizeFurther: true },
        (stage) => recordStage(turnId, stage));
      window.dispatchEvent(new Event("prompt-history-updated"));
      const questions = askedQuestions(result);
      const replaced = !keepsPreviousResult(result, turn.result);
      setTurns((current) => current.map((item) => item.id !== turnId ? item
        : { ...item, thread: [...thread, agentMessage(result)], questions, optimizingFurther: false,
          promptId: result.prompt_id ?? item.promptId,
          ...(replaced ? { result: result.finalPrompt, details: result, wasOptimized: result.wasOptimized,
            optimizationMessage: optimizationMessage(result), furtherDetails: null }
            : { furtherDetails: result }),
          furtherMessage: result.error ? optimizationMessage(result) : null,
          traceRuns: finishPipelineRun(item.traceRuns, result.error ? "failed" : questions.length ? "needs-input" : "complete") }));
      if (replaced && !questions.length) {
        const applied = await autoApplyResult(turn.promptSource, result, turn.target);
        setTurns((current) => current.map((item) => item.id === turnId
          ? { ...item, promptSource: applied.source, applyMessage: applied.message } : item));
      }
      return true;
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend.");
      // the reply never reached the agent, so it leaves the thread and goes back in the box
      setTurns((current) => current.map((item) => item.id === turnId
        ? { ...item, thread: turn.thread, questions: turn.questions, optimizingFurther: false,
          furtherMessage: "Your reply couldn't be sent. Your current result was kept.",
          traceRuns: finishPipelineRun(item.traceRuns, "failed") }
        : item));
      return false;
    } finally {
      setIsSending(false);
    }
  }

  // only the newest optimized prompt takes chat replies; an older one is finished
  const latestOptimizeId = turns.filter((turn) => turn.mode === "optimize" && turn.status === "complete").at(-1)?.id;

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

        {selectedDetails.thread.some((message) => message.role === "user") && <section className="details-section details-section-original">
          <h3>Conversation</h3>
          <ChatThread thread={selectedDetails.thread} />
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
              </div>
              <div className="chat-message result-message">
                <span className="message-label">{turn.mode === "audit" ? "Audit" : "Result"}</span>
                {turn.status === "processing" && turn.mode === "optimize" && turn.result && <>
                  <p className="result-prompt draft-prompt">{turn.result}</p>
                  <small>Free cleanup ready. Checking whether an AI rewrite can do more…</small>
                </>}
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
                    <ChatThread thread={turn.thread} />
                    {turn.optimizingFurther && <StageProgress stage={turn.stage} runs={turn.traceRuns} />}
                    {turn.id === latestOptimizeId && hasApiKey !== false && !turn.optimizingFurther && canReply(turn.thread) &&
                      <ChatReply disabled={isSending} asking={turn.questions.length > 0}
                        onSend={(text) => sendReply(turn.id, text)}
                        onSkip={() => setTurns((current) => current.map((item) => item.id === turn.id
                          ? { ...item, questions: [], furtherMessage: "Questions skipped. Your current result was kept." } : item))} />}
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
