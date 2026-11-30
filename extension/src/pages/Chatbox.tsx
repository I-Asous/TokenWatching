import { useEffect, useEffectEvent, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import { runAudit, type AuditResponse } from "../audit";
import { saveAuditHistory } from "../auditHistory";
import { agentMessage, askedClarifications, askedQuestions, canReply, keepsPreviousResult, openClarification, userMessage, MAX_PROMPT_LENGTH, optimizationMessage, type ChatMessage, type Clarification, type OrchestrationResponse } from "../orchestrator";
import { addAttachments, contextName, uploadContextFiles } from "../context";
import type { ContextCreate } from "../contextTypes";
import AttachmentChips, { AttachButton } from "../components/AttachmentPicker";
import ChatReply from "../components/ChatReply";
import QuestionBlanks from "../components/QuestionBlanks";
import { OptimizerDetails, ValidatorDetails } from "../components/PromptAnalysisDetails";
import type { PromptTarget } from "../promptCapture";
import { autoApplyResult, insertIntoChat, prepareAutoApply, pullChatDraft, type PromptSource } from "../autoApply";
import { loadApiKey, loadSkipCleanIntro, saveSkipCleanIntro } from "../settings";
import PipelineTrace from "../components/PipelineTrace";
import { advancePipelineRun, finishPipelineRun, startPipelineRun, type PipelineRun } from "../pipelineTrace";
import DiffText from "../components/DiffText";
import AuditFindings from "../components/AuditFindings";
import RemovedPromptText from "../components/RemovedPromptText";
import { estimateTokens, formatTokens } from "../tokenEstimate";
import { loadSessionTurns, saveSessionTurns } from "../sessionTurns";
import type { PromptActivity } from "../types";
import { hasOpenPopover, isEditing } from "../shortcutKeys";
// The AI pass runs the Optimizer and Validator using the person's Anthropic key.
type Pass = "free" | "ai";

type AuditRun = { id: number; prompt: string; result?: AuditResponse; error?: string; notice?: string };

type OptimizationInput =
  | { kind: "composer" }
  | { kind: "result"; turn: ChatTurn }
  | { kind: "history"; item: PromptActivity };

type ChatTurn = {
  id: number;
  pass: Pass;
  prompt: string;
  submittedPrompt: string;
  target: PromptTarget;
  result: string | null;
  status: "processing" | "complete" | "error";
  wasOptimized: boolean | null;
  optimizationMessage: string | null;
  details: OrchestrationResponse | null;
  optimizingFurther: boolean;
  furtherDetails: OrchestrationResponse | null;
  furtherMessage: string | null;
  promptSource: PromptSource | null;
  applyMessage: string | null;
  // the chat about this prompt after its first result: the agent's replies and questions, and the person's replies
  thread: ChatMessage[];
  // the questions the agent is waiting on, if it asked this round
  questions: string[];
  // the same questions as blanks in the prompt; missing on turns saved before blanks existed
  clarifications?: Clarification[] | undefined;
  context: ContextCreate[];
  traceRuns: PipelineRun[];
  promptId: number | null;
};

function AttachedNames({ context }: { context: ContextCreate[] }) {
  if (!context.length) return null;
  return <p className="turn-attachments">attached: {context.map(contextName).join(", ")}</p>;
}

// The blanks for a turn's open questions: the backend's layout when it pairs up with them, else plain blanks
function clarificationsOf(turn: ChatTurn): Clarification[] {
  return turn.clarifications?.length === turn.questions.length ? turn.clarifications : turn.questions.map(openClarification);
}

// The chat under a result. The agent's first message is left out when it says nothing (a plain result).
// Questions the person has answered aren't listed again: their answer lines say what each was. hideAsked: the
// newest message's questions are on screen as blanks, so they aren't listed either
function ChatThread({ thread, hideAsked = false, showAgentName = true }: {
  thread: ChatMessage[]; hideAsked?: boolean; showAgentName?: boolean;
}) {
  const shown = thread
    .map((message, index) => {
      const answered = thread.slice(index + 1).some((later) => later.role === "user");
      const onScreen = hideAsked && index === thread.length - 1;
      return answered || onScreen ? { ...message, questions: [] } : message;
    })
    .filter((message) => message.content.trim() || message.questions?.length);
  if (!shown.length) return null;
  return <div className="chat-thread" aria-label="Conversation about this prompt">
    {shown.map((message, index) => message.role === "user"
      ? <div className="chat-bubble from-user" key={index}>
          <span className="message-label">you</span><p>{message.content}</p>
        </div>
      : <div className="chat-bubble from-agent" key={index}>
          {showAgentName && <span className="message-label">Token Watching</span>}
          {message.content.trim() && <p>{message.content}</p>}
          {Boolean(message.questions?.length) && <ul>{message.questions?.map((question) => <li key={question}>{question}</li>)}</ul>}
        </div>)}
  </div>;
}

// Network failures (as opposed to an error the backend sent back) mean the server can't be reached
function isUnreachable(error: unknown): boolean {
  if (error instanceof TypeError) return true;
  const message = error instanceof Error ? error.message : "";
  return /failed to fetch|networkerror|websocket|could not reach|connection (?:lost|closed|refused)/i.test(message);
}

function siteName(target: PromptTarget): string {
  return target === "claude" ? "Claude" : "ChatGPT";
}

// active: home is the view on screen. It stays mounted behind the other views, but its keys only work while shown
function Chatbox({ active, historyPrompt, onHistoryPromptStarted, resultsActionTarget, children }: {
  active: boolean;
  historyPrompt?: PromptActivity | undefined;
  onHistoryPromptStarted: () => void;
  resultsActionTarget: HTMLElement | null;
  children?: ReactNode;
}) {
  const { userId } = useAuth();
  const api = useApi();
  const runOrchestrator = useOrchestrator();
  const [promptValue, setPromptValue] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [fileErrors, setFileErrors] = useState<Record<number, string>>({});
  const [fileNotices, setFileNotices] = useState<string[]>([]);
  const [chatTarget, setChatTarget] = useState<PromptTarget | null>(null);
  const [target, setTarget] = useState<PromptTarget>("chatgpt");
  const [isSending, setIsSending] = useState(false);
  const [sendMessage, setSendMessage] = useState("");
  const [sendError, setSendError] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [whyId, setWhyId] = useState<number | null>(null);
  const [auditRun, setAuditRun] = useState<AuditRun | null>(null);
  const [views, setViews] = useState<Record<number, "diff" | "clean">>({});
  const [hasApiKey, setHasApiKey] = useState<boolean | null>(null);
  const [skipCleanIntro, setSkipCleanIntro] = useState(false);
  const [rememberCleanChoice, setRememberCleanChoice] = useState(false);
  const [offline, setOffline] = useState(false);
  const [lastOptimization, setLastOptimization] = useState<{ pass: Pass; input: OptimizationInput }>({
    pass: "free", input: { kind: "composer" },
  });
  const [pendingScrollId, setPendingScrollId] = useState<number | null>(null);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  // answers typed or tapped into a turn's blanks, kept here so a reply that fails doesn't lose them
  const [blankAnswers, setBlankAnswers] = useState<Record<number, (string | null)[]>>({});
  // the turn whose questions are being answered in the free-text box instead of the blanks
  const [typingReply, setTypingReply] = useState<number | null>(null);
  const promptInput = useRef<HTMLTextAreaElement>(null);
  const cleanPopover = useRef<HTMLDivElement>(null);
  // set once the person types in the panel: the chat draft stops overwriting the box until they re-pull
  const edited = useRef(false);
  const cancels = useRef(new Map<number, AbortController>());
  const restored = useRef(false);
  const optimizePass: Pass = hasApiKey === false ? "free" : "ai";

  useEffect(() => {
    void loadSkipCleanIntro().then((skip) => { if (skip) setSkipCleanIntro(true); }).catch(() => {});
  }, []);

  const startHistoryPrompt = useEffectEvent((item: PromptActivity) => {
    onHistoryPromptStarted();
    void sendPrompt("ai", { kind: "history", item });
  });
  useEffect(() => {
    if (active && historyPrompt && !isSending) startHistoryPrompt(historyPrompt);
  }, [active, historyPrompt, isSending]);

  useEffect(() => {
    if (!active || pendingScrollId === null) return;
    document.getElementById(`prompt-result-${pendingScrollId}`)?.scrollIntoView({ block: "start" });
    setPendingScrollId(null);
  }, [active, pendingScrollId]);

  // re-checked whenever home comes back into view, so a key just added in settings counts
  useEffect(() => {
    if (!active) return;
    loadApiKey().then((key) => setHasApiKey(Boolean(key))).catch(() => setHasApiKey(false));
  }, [active]);

  // Link to the chat: pull the draft on open and when the person switches tabs, and follow the chat's draft as they
  // type there (the content script sends it) until they edit the box here
  useEffect(() => {
    function link() {
      void pullChatDraft().then((draft) => {
        if (draft.status === "unsupported") { setChatTarget(null); return; }
        setChatTarget(draft.target);
        setTarget(draft.target);
        if (draft.status === "pulled" && !edited.current) setPromptValue(draft.promptText);
      });
    }
    function onMessage(message: { action?: string; target?: PromptTarget; promptText?: string }, sender?: chrome.runtime.MessageSender) {
      if (message?.action !== "draft_changed" || !message.target || typeof message.promptText !== "string") return;
      if (sender?.tab && !sender.tab.active) return;
      setChatTarget(message.target);
      setTarget(message.target);
      if (!edited.current) setPromptValue(message.promptText.trim());
    }
    link();
    chrome.tabs?.onActivated?.addListener(link);
    chrome.runtime?.onMessage?.addListener(onMessage);
    return () => {
      chrome.tabs?.onActivated?.removeListener(link);
      chrome.runtime?.onMessage?.removeListener(onMessage);
    };
  }, []);

  // Restore this session's results once, then keep them saved as they change
  useEffect(() => {
    if (!userId || restored.current) return;
    restored.current = true;
    void loadSessionTurns<ChatTurn>(userId).then((saved) => {
      if (!saved.length) return;
      setTurns((current) => current.length ? current : saved.map((turn) => turn.status === "processing"
        ? { ...turn, status: turn.result ? "complete" : "error", optimizingFurther: false,
            furtherMessage: "Interrupted when the panel closed." } : turn));
    });
  }, [userId]);
  useEffect(() => {
    if (userId && restored.current) void saveSessionTurns(userId, turns);
  }, [turns, userId]);

  const charactersLeft = MAX_PROMPT_LENGTH - promptValue.length;
  const isTooLong = charactersLeft < 0;
  const estimate = estimateTokens(promptValue);

  // a change to the list clears the backend's refusals: their indexes no longer match the files
  function attachFiles(picked: File[]) {
    const result = addAttachments(files, picked);
    setFiles(result.files);
    setFileNotices(result.notices);
    setFileErrors({});
  }

  // Replaces the panel's text with whatever is typed in the chat right now, and follows the chat again
  async function pullFromChat() {
    if (isSending) return;
    setSendError("");
    setSendMessage("");
    edited.current = false;
    const draft = await pullChatDraft();
    const site = draft.status !== "unsupported" && draft.target === "claude" ? "Claude" : "ChatGPT";
    if (draft.status === "pulled") {
      setTarget(draft.target);
      setPromptValue(draft.promptText);
    } else if (draft.status === "empty") {
      setSendMessage(`The ${site} chat box is empty. Type your prompt there first.`);
    } else if (draft.status === "unreachable") {
      setSendError(`Couldn't read the ${site} chat box. Refresh the page and try again.`);
    } else {
      setChatTarget(null);
      setSendError("Open ChatGPT or Claude to link your draft.");
    }
  }

  // Enter follows the Optimize button. Shift+Enter and IME composition keep their normal behavior.
  function sendOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.altKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    if (!event.repeat && promptValue.trim()) void sendPrompt(optimizePass);
  }

  function removeFile(index: number) {
    setFiles((current) => current.filter((_, i) => i !== index));
    setFileNotices([]);
    setFileErrors({});
  }

  function recordStage(turnId: number, stage: string) {
    setTurns((current) => current.map((turn) => turn.id === turnId
      ? { ...turn, traceRuns: advancePipelineRun(turn.traceRuns, stage) } : turn));
  }

  function failed(error: unknown, fallback: string) {
    if (isUnreachable(error)) setOffline(true);
    setSendError(error instanceof Error ? error.message : fallback);
  }

  function nextRunId() {
    return Math.max(Date.now(), (turns.at(-1)?.id ?? 0) + 1, (auditRun?.id ?? 0) + 1);
  }

  function clearSubmittedDraft() {
    edited.current = true;
    setPromptValue("");
  }

  function restoreDraft(submittedDraft: string | null) {
    if (submittedDraft === null) return;
    edited.current = true;
    setPromptValue((current) => current || submittedDraft);
  }

  async function sendAuditOnly() {
    const submittedDraft = promptValue;
    const prompt = submittedDraft.trim();
    if (isSending || !userId || !prompt || prompt.length > MAX_PROMPT_LENGTH) return;
    clearSubmittedDraft();
    setIsSending(true);
    setSendError("");
    setSendMessage("");
    const id = nextRunId();
    setAuditRun({ id, prompt });
    setPendingScrollId(id);
    try {
      const result = await runAudit(api, { prompt, target });
      try {
        await saveAuditHistory(userId, { prompt, target }, result);
        window.dispatchEvent(new Event("prompt-history-updated"));
        setAuditRun({ id, prompt, result });
      } catch {
        setAuditRun({ id, prompt, result, notice: "Could not save this audit to History." });
      }
    } catch (error) {
      restoreDraft(submittedDraft);
      setAuditRun({ id, prompt, error: error instanceof Error ? error.message : "Could not audit this prompt." });
    } finally {
      setIsSending(false);
    }
  }

  async function sendPrompt(pass: Pass, input: OptimizationInput = { kind: "composer" }) {
    if (isSending) return;
    let txtPrompt = promptValue;
    let promptTarget = target;
    let context: ContextCreate[] = [];
    if (input.kind === "result") {
      txtPrompt = input.turn.result ?? "";
      promptTarget = input.turn.target;
      context = input.turn.context;
    } else if (input.kind === "history") {
      txtPrompt = input.item.org_prompt_txt;
      promptTarget = input.item.target === "claude" ? "claude" : "chatgpt";
    }
    txtPrompt = txtPrompt.trim();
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

    const submittedDraft = input.kind === "composer" ? promptValue : null;
    if (submittedDraft !== null) clearSubmittedDraft();
    setIsSending(true);
    setSendError("");
    setSendMessage("");
    setLastOptimization({ pass, input });
    const turnId = nextRunId();
    setPendingScrollId(turnId);
    const isRerun = input.kind !== "composer";
    const label = pass === "ai" ? (isRerun ? "Reoptimization" : "Optimization") : (isRerun ? "Clean again" : "Cleanup");
    const cancel = new AbortController();
    if (pass === "ai") cancels.current.set(turnId, cancel);
    setTurns((previousTurns) => [
      ...previousTurns,
      { id: turnId, pass, prompt: txtPrompt, submittedPrompt: txtPrompt, target: promptTarget, result: null, status: "processing",
        wasOptimized: null, optimizationMessage: null, details: null,
        optimizingFurther: false, furtherDetails: null, furtherMessage: null,
        promptSource: null, applyMessage: null, thread: [], questions: [], clarifications: [], context,
        traceRuns: [startPipelineRun(label)], promptId: null },
    ]);

    try {
      const promptSource = await prepareAutoApply(promptTarget);
      // files are uploaded once, here, and the same uploads are sent with every later run of this prompt
      if (input.kind === "composer" && files.length) {
        recordStage(turnId, "uploading");
        const outcome = await uploadContextFiles(api, files);
        if ("rejected" in outcome) {
          restoreDraft(submittedDraft);
          setFileErrors(Object.fromEntries(outcome.rejected.map(({ index, error }) => [index, error])));
          setSendError("Some files couldn't be attached. Remove them and send again.");
          setTurns((current) => current.map((turn) => turn.id === turnId
            ? { ...turn, status: "error", traceRuns: finishPipelineRun(turn.traceRuns, "failed") } : turn));
          return;
        }
        context = outcome.context;
        setTurns((current) => current.map((turn) => turn.id === turnId ? { ...turn, context } : turn));
      }
      // Keep a changed cleanup draft available if the person stops the AI pass.
      const result = await runOrchestrator({ prompt: txtPrompt, target: promptTarget, context, optimizeFurther: pass === "ai" },
        (stage) => recordStage(turnId, stage),
        (draft) => {
          if (draft.finalPrompt.trim() === txtPrompt) return;
          setTurns((current) => current.map((turn) => turn.id === turnId && turn.status === "processing"
            ? { ...turn, result: draft.finalPrompt } : turn));
        },
        pass === "ai" ? cancel.signal : undefined);
      const questions = askedQuestions(result);
      setOffline(false);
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
              clarifications: askedClarifications(result),
              thread: [agentMessage(result)],
              promptSource,
              optimizationMessage: optimizationMessage(result),
              traceRuns: finishPipelineRun(turn.traceRuns, result.error ? "failed" : questions.length ? "needs-input" : "complete"),
            }
          : turn,
      ));
      if (input.kind === "composer") {
        setFiles([]);
        setFileErrors({});
        setFileNotices([]);
      }
      setSendMessage(questions.length ? "Answer the questions below, or skip them." : "");
      if (!questions.length) {
        const applied = await autoApplyResult(promptSource, result, promptTarget);
        setTurns((current) => current.map((turn) => turn.id === turnId
          ? { ...turn, promptSource: applied.source, applyMessage: applied.message } : turn));
      }
    } catch (error) {
      restoreDraft(submittedDraft);
      if (cancel.signal.aborted) {
        // Esc: the free result already shown stays as the result
        setTurns((current) => current.map((turn) => turn.id === turnId
          ? { ...turn, status: turn.result ? "complete" : "error", furtherMessage: "Stopped. The free result is kept.",
              traceRuns: finishPipelineRun(turn.traceRuns, "failed") } : turn));
        return;
      }
      failed(error, "Could not reach the backend");
      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId ? { ...turn, status: "error", traceRuns: finishPipelineRun(turn.traceRuns, "failed") } : turn,
      ));
    } finally {
      cancels.current.delete(turnId);
      setIsSending(false);
    }
  }

  // Sends the person's reply with the original prompt and the whole thread so far. The agent replies, asks again or
  // rewrites with the thread as guidance; nothing from the chat is pasted into the prompt. A new rewrite replaces the
  // result only when one was accepted; when it asks again, or nothing better passed, the current result stays.
  // Resolves false when the reply couldn't be sent, so the box gets the draft back
  async function sendReply(turnId: number, text: string): Promise<boolean> {
    if (isSending) return false;
    const turn = turns.at(-1);
    if (!turn || turn.id !== turnId || turn.status !== "complete" || !canReply(turn.thread)) return false;
    const thread = [...turn.thread, userMessage(text)];
    setIsSending(true);
    setSendError("");
    setSendMessage("");
    const cancel = new AbortController();
    cancels.current.set(turnId, cancel);
    setTurns((current) => current.map((item) => item.id === turnId
      ? { ...item, thread, questions: [], clarifications: [], optimizingFurther: true, furtherMessage: null,
        traceRuns: [...item.traceRuns, startPipelineRun("Chat reply")] } : item));
    try {
      const result = await runOrchestrator(
        { prompt: turn.prompt, target: turn.target, conversation: thread, context: turn.context,
          ...(turn.promptId ? { prompt_id: turn.promptId } : {}), optimizeFurther: true },
        (stage) => recordStage(turnId, stage), undefined, cancel.signal);
      setOffline(false);
      window.dispatchEvent(new Event("prompt-history-updated"));
      const questions = askedQuestions(result);
      const replaced = !keepsPreviousResult(result, turn.result);
      setTurns((current) => current.map((item) => item.id !== turnId ? item
        : { ...item, thread: [...thread, agentMessage(result)], questions, clarifications: askedClarifications(result), optimizingFurther: false,
          promptId: result.prompt_id ?? item.promptId,
          ...(replaced ? { result: result.finalPrompt, details: result, wasOptimized: result.wasOptimized, pass: "ai" as const,
            optimizationMessage: optimizationMessage(result), furtherDetails: null }
            : { furtherDetails: result }),
          furtherMessage: result.error ? optimizationMessage(result) : null,
          traceRuns: finishPipelineRun(item.traceRuns, result.error ? "failed" : questions.length ? "needs-input" : "complete") }));
      // the answers were sent: any new questions start with empty blanks
      setBlankAnswers((current) => Object.fromEntries(Object.entries(current).filter(([id]) => Number(id) !== turnId)));
      setTypingReply(null);
      if (replaced && !questions.length) {
        const applied = await autoApplyResult(turn.promptSource, result, turn.target);
        setTurns((current) => current.map((item) => item.id === turnId
          ? { ...item, promptSource: applied.source, applyMessage: applied.message } : item));
      }
      return true;
    } catch (error) {
      const stopped = cancel.signal.aborted;
      if (!stopped) failed(error, "Could not reach the backend.");
      // the reply never reached the agent, so it leaves the thread and goes back in the box
      setTurns((current) => current.map((item) => item.id === turnId
        ? { ...item, thread: turn.thread, questions: turn.questions, clarifications: turn.clarifications, optimizingFurther: false,
          furtherMessage: stopped ? "Stopped. Your current result was kept." : "Your reply couldn't be sent. Your current result was kept.",
          traceRuns: finishPipelineRun(item.traceRuns, "failed") }
        : item));
      return false;
    } finally {
      cancels.current.delete(turnId);
      setIsSending(false);
    }
  }

  async function insert(turn: ChatTurn) {
    if (!turn.result) return;
    const message = await insertIntoChat(turn.target, turn.result);
    setTurns((current) => current.map((item) => item.id === turn.id
      ? { ...item, applyMessage: message ?? `Inserted into ${turn.target === "claude" ? "Claude" : "ChatGPT"}. Review it and send.` } : item));
  }

  async function copy(turn: ChatTurn) {
    if (!turn.result) return;
    try {
      await navigator.clipboard.writeText(turn.result);
      setCopiedId(turn.id);
      setTimeout(() => setCopiedId((current) => current === turn.id ? null : current), 1200);
    } catch {
      setSendError("Couldn't copy. Select the text and copy it instead.");
    }
  }

  // Clear a result you're done with, so the next prompt starts on a clean slate. A run still in progress is
  // stopped first. The run stays saved in Activity; this only removes it from the panel
  function clearTurns(ids: number[]) {
    if (!ids.length) return;
    const gone = new Set(ids);
    for (const id of ids) cancels.current.get(id)?.abort();
    setTurns((current) => current.filter((turn) => !gone.has(turn.id)));
    setWhyId((current) => current !== null && gone.has(current) ? null : current);
    setViews((current) => Object.fromEntries(Object.entries(current).filter(([id]) => !gone.has(Number(id)))));
    setSendMessage("");
    setSendError("");
    // an empty box goes back to following the chat, so the next draft typed there flows straight in
    if (!promptValue.trim()) edited.current = false;
    promptInput.current?.focus();
  }

  const newestTurn = turns.at(-1);
  const latest = turns.findLast((turn) => turn.status === "complete");
  // Highlight the panel edge while the visible conversation is waiting for answers.
  const paused = Boolean(newestTurn?.status === "complete" && newestTurn.questions.length && !newestTurn.optimizingFurther);
  useEffect(() => {
    const root = document.getElementById("root");
    root?.classList.toggle("paused", active && paused);
    return () => root?.classList.remove("paused");
  }, [active, paused]);

  // Single keys act on the newest result when focus isn't in a text field: I insert, C copy, D diff, W why.
  // Esc stops a running AI pass, R retries after a connection failure
  useEffect(() => {
    function onKey(event: globalThis.KeyboardEvent) {
      if (!active || event.defaultPrevented || event.isComposing || event.repeat || hasOpenPopover()) return;
      if (event.key === "Escape") {
        if (cancels.current.size) {
          event.preventDefault();
          for (const controller of cancels.current.values()) controller.abort();
        }
        return;
      }
      if (isEditing(event.target) || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      const key = event.key.toLowerCase();
      if (key === "r" && offline) { event.preventDefault(); void sendPrompt(lastOptimization.pass, lastOptimization.input); return; }
      if (key === "x") {
        const dismissible = turns.findLast((turn) => turn.status !== "processing" && !turn.optimizingFurther);
        if (dismissible) { event.preventDefault(); clearTurns([dismissible.id]); }
        return;
      }
      if (key === "w" && latest?.details) {
        event.preventDefault();
        setWhyId((current) => current === latest.id ? null : latest.id);
        return;
      }
      if (!latest?.result) return;
      if (key === "i") { event.preventDefault(); void insert(latest); }
      else if (key === "c") { event.preventDefault(); void copy(latest); }
      else if (key === "d" && latest.prompt.trim() !== latest.result.trim()) {
        event.preventDefault();
        setViews((current) => ({ ...current, [latest.id]: (current[latest.id] ?? "clean") === "diff" ? "clean" : "diff" }));
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  function renderDetails(turn: ChatTurn, details: OrchestrationResponse, showContext = true) {
    const optimizerAttempt = details.optimizerAttempts?.find((attempt) => attempt.optimizedPrompt === details.finalPrompt);
    const validationAttempt = (details.attempts ?? [])
      .filter((attempt) => attempt.passed && attempt.optimizedPrompt === details.finalPrompt && Number.isFinite(attempt.qualityScore))
      .sort((a, b) => b.qualityScore - a.qualityScore)[0];
    const originalTokens = optimizerAttempt?.originalTokens ?? details.auditResult?.token_count;
    const savedTokens = optimizerAttempt?.tokensSaved ?? details.tokensSaved;
    const optimizedTokens = optimizerAttempt?.optimizedTokens ?? (originalTokens != null && savedTokens != null
      ? Math.max(0, originalTokens - savedTokens) : undefined);
    return <div className="why row" aria-label={showContext ? "Prompt details" : "Follow-up details"}>
      {showContext && turn.thread.some((message) => message.role === "user") &&
        <div><h3>Conversation</h3><ChatThread thread={turn.thread} /></div>}
      {details.wasOptimized && <RemovedPromptText original={details.originalPrompt ?? turn.submittedPrompt} result={details.finalPrompt} />}
      {details.wasOptimized && <OptimizerDetails selected={Boolean(optimizerAttempt)} originalTokens={originalTokens}
        optimizedTokens={optimizedTokens} savedTokens={savedTokens} savedPercent={optimizerAttempt?.percentSaved ?? details.percentSaved}
        changes={optimizerAttempt?.changes ?? details.changes} requirements={optimizerAttempt?.preservedConstraints}
        questions={details.needsClarification ? details.questions : undefined} promptTypes={details.promptTypes} />}
      <ValidatorDetails validations={validationAttempt ? [{
        score: validationAttempt.qualityScore, passed: validationAttempt.passed, reasoning: validationAttempt.reasoning,
      }] : []} error={details.error} promptTypes={details.promptTypes} />
      {!details.wasOptimized && <p className="meta">Original prompt kept.</p>}
    </div>;
  }

  function delta(details: OrchestrationResponse | null): string | null {
    if (!details) return null;
    const attempt = details.optimizerAttempts?.find((item) => item.optimizedPrompt === details.finalPrompt);
    const original = attempt?.originalTokens ?? details.auditResult?.token_count;
    const saved = attempt?.tokensSaved ?? details.tokensSaved;
    const percent = attempt?.percentSaved ?? details.percentSaved;
    if (typeof original !== "number" || typeof saved !== "number") return null;
    return `${formatTokens(original)} → ${formatTokens(Math.max(0, original - saved))} tokens${typeof percent === "number" ? ` · −${Math.round(percent)}%` : ""}`;
  }

  const conversation = auditRun ? [...turns, auditRun].sort((first, second) => first.id - second.id) : turns;
  const hasConversation = conversation.length > 0;
  const cleanPopoverId = useId();
  const canSubmit = !isSending && !isTooLong && Boolean(promptValue.trim());

  function confirmCleanIntro(runClean: boolean) {
    cleanPopover.current?.hidePopover();
    if (rememberCleanChoice) {
      setSkipCleanIntro(true);
      void saveSkipCleanIntro().catch(() => {});
    }
    if (runClean) void sendPrompt("free");
  }

  return (
    <main className="view home optimize-workspace">
      {resultsActionTarget && turns.length > 0 && createPortal(
        <button type="button" className="remove-results-trigger" disabled={isSending}
          title="Remove optimization results from Home" onClick={() => clearTurns(turns.map((turn) => turn.id))}>
          Remove results
        </button>,
        resultsActionTarget,
      )}
      {!hasConversation && !historyPrompt && !promptValue.trim() && children}
      {!hasConversation && <header className="optimize-header">
        <h1>Optimize your prompt</h1>
        <p>Make your prompt shorter while keeping its meaning.</p>
      </header>}

      {offline && <div className="box" role="alert">
        <p className="b">⚠ server unreachable</p>
        <p>Your draft is kept. Both passes need the server, so try again when the connection is back.</p>
        <div className="btns"><button type="button" className="btn" disabled={isSending}
          onClick={() => void sendPrompt(lastOptimization.pass, lastOptimization.input)}>retry <span className="key">R</span></button></div>
      </div>}

      {hasConversation && <section className="prompt-results-section" aria-label="Results">
        {conversation.map((turn) => {
          const resultAnchor = `prompt-result-${turn.id}`;
          if (!("pass" in turn)) {
            return <section className="chat-turn home-audit-turn" aria-label="Audit result" key={turn.id}>
              <div className="row home-user">
                <h3 className="message-label">Your prompt</h3>
                <p className="result-prompt">{turn.prompt}</p>
              </div>
              <div className="row home-audit" id={resultAnchor}>
                <div className="split">
                  <h3 className="message-label">Audit findings</h3>
                  <button type="button" className="icon-btn" aria-label="Close audit" disabled={!turn.result && !turn.error}
                    onClick={() => setAuditRun(null)}>×</button>
                </div>
                {turn.result ? <AuditFindings result={turn.result} />
                  : turn.error ? <p role="alert">{turn.error}</p>
                    : <p role="status" className="working">Auditing your prompt</p>}
                {turn.notice && <p role="status">{turn.notice}</p>}
              </div>
            </section>;
          }
          const processing = turn.status === "processing";
          const view = views[turn.id] ?? "clean";
          const whyDetails = whyId === turn.id ? turn.details : null;
          const tokenSummary = whyDetails?.wasOptimized ? null : delta(turn.details);
          const originalKept = turn.result !== null && turn.result.trim() === turn.prompt.trim();
          return <div className="chat-turn" key={turn.id}>
            <div className="row home-user">
              <span className="message-label">You</span>
              <p className="result-prompt">{turn.prompt}</p>
              <AttachedNames context={turn.context} />
            </div>
            <div className="row home-result" id={resultAnchor}>
              <div className="split">
                <span className="message-label">Results</span>
                {!processing && <span className="split">
                  {tokenSummary && <span className="b num">{tokenSummary}</span>}
                  <button type="button" className="icon-btn" aria-label="Clear this result" title="Clear this result (X)"
                    onClick={() => clearTurns([turn.id])}>×</button>
                </span>}
              </div>
              {!processing && turn.result !== null && !originalKept && <div data-result={turn.result}>
                {turn.status === "complete" && view === "diff" && turn.submittedPrompt !== turn.result
                  ? <DiffText original={turn.submittedPrompt} result={turn.result} />
                  : <p className="result-prompt">{turn.result}</p>}
              </div>}
              {turn.status === "error" && <p>Could not get a result. You can try again.</p>}

              {turn.status === "complete" && <>
                {!turn.wasOptimized && turn.optimizationMessage
                  ? <p className="meta">{turn.optimizationMessage}</p>
                  : originalKept && <p className="meta">Original prompt kept.</p>}
                {(() => {
                  const isNewest = turn.id === newestTurn?.id;
                  const replying = isNewest && hasApiKey !== false && !turn.optimizingFurther && canReply(turn.thread);
                  const blanks = replying && turn.questions.length > 0 && typingReply !== turn.id;
                  const hasAgentMessage = turn.thread.some((message) => message.role === "assistant" && message.content.trim());
                  const recordedChange = turn.details?.changes?.find((change) => change.trim());
                  const skip = () => {
                    setTypingReply(null);
                    setTurns((current) => current.map((item) => item.id === turn.id
                      ? { ...item, questions: [], clarifications: [], furtherMessage: "Questions skipped. Your current result was kept." } : item));
                  };
                  return <section className="follow-up-prompt" aria-label="Token Watching follow-up">
                    <h3 className="follow-up-heading">Token Watching</h3>
                    {!hasAgentMessage && (!isNewest || turn.questions.length === 0) && <p>
                      {recordedChange ?? (turn.wasOptimized ? "Your optimized prompt is ready." : "I kept your original prompt.")}
                    </p>}
                    <ChatThread thread={turn.thread} hideAsked={blanks || !isNewest || turn.questions.length === 0} showAgentName={false} />
                    {blanks && <QuestionBlanks prompt={turn.prompt} clarifications={clarificationsOf(turn)}
                      answers={blankAnswers[turn.id] ?? []} disabled={isSending} shortcutsEnabled={active}
                      onAnswers={(answers) => setBlankAnswers((current) => ({ ...current, [turn.id]: answers }))}
                      onSend={(text) => sendReply(turn.id, text)} onSkip={skip} onTypeInstead={() => setTypingReply(turn.id)} />}
                    {replying && !blanks && <ChatReply disabled={isSending} asking={turn.questions.length > 0}
                      onSend={(text) => sendReply(turn.id, text)} onSkip={skip} />}
                    {turn.furtherMessage && <p role="status">{turn.furtherMessage}</p>}
                  </section>;
                })()}
                {turn.applyMessage && <p role="status" className="note">{turn.applyMessage}</p>}
                <div className="optimize-controls" role="group" aria-label="Result actions">
                  <button type="button" className="compact-control result-quick-action result-copy" disabled={!turn.result?.trim()}
                    onClick={() => void copy(turn)}>{copiedId === turn.id ? "✓ Copied" : "Copy"}</button>
                  <button type="button" className="compact-control result-quick-action result-reoptimize" disabled={isSending || !turn.result?.trim()}
                    title={turn.pass === "ai" ? "Make this result clearer again" : "Clean this result again"}
                    onClick={() => void sendPrompt(turn.pass, { kind: "result", turn })}>Reoptimize</button>
                  {turn.details && <button type="button" className="compact-control result-details-toggle" aria-label="View details" aria-expanded={whyId === turn.id}
                    onClick={() => setWhyId((current) => current === turn.id ? null : turn.id)}>
                    {whyId === turn.id ? "▾" : "▸"} View details
                  </button>}
                </div>
              </>}
              {whyDetails && <>
                {renderDetails(turn, whyDetails)}
                {turn.furtherDetails && <details className="follow-up-details">
                  <summary>Follow-up</summary>
                  {renderDetails(turn, turn.furtherDetails, false)}
                </details>}
              </>}
              <div className="result-trace">
                <PipelineTrace runs={turn.traceRuns} live={processing || turn.optimizingFurther} />
                {(turn.optimizingFurther || (processing && turn.pass === "ai")) && <button type="button"
                  className="compact-control" onClick={() => cancels.current.get(turn.id)?.abort()}>Stop</button>}
              </div>
            </div>
          </div>;
        })}
        {sendMessage && <p className="row" role="status">{sendMessage}</p>}
      </section>}

      <section className="prompt-editor-section" aria-labelledby="prompt-editor-heading">
        <h2 id="prompt-editor-heading">{hasConversation ? "Next prompt" : "Your prompt"}</h2>
        {historyPrompt && isSending && <p className="meta" role="status">The saved prompt will run after the current request.</p>}
        <AttachmentChips files={files} errors={fileErrors} disabled={isSending} onRemove={removeFile} />
        <textarea
          ref={promptInput}
          className="composer-textarea"
          value={promptValue}
          aria-label="Enter a prompt"
          placeholder="Paste or type a prompt…"
          title="Enter to optimize · Shift+Enter for a new line"
          onChange={(event) => { edited.current = true; setPromptValue(event.target.value); }}
          onKeyDown={sendOnEnter}
        />
        <div className="optimize-controls composer-actions">
          <AttachButton disabled={isSending} onPick={attachFiles} />
          {chatTarget && <button type="button" className="compact-control" disabled={isSending}
            title={`Replace this text with what you've typed in ${siteName(chatTarget)}`}
            onClick={() => void pullFromChat()}>Pull from chat</button>}
          <div className="optimize-controls composer-secondary">
            <button type="button" className="compact-control audit-action" aria-label="Audit only" disabled={!canSubmit}
              onClick={() => void sendAuditOnly()}>Audit only</button>
            <button type="button" className="compact-control clean-action" aria-label="Clean prompt"
              aria-haspopup={skipCleanIntro ? undefined : "dialog"}
              popoverTarget={skipCleanIntro ? undefined : cleanPopoverId}
              disabled={skipCleanIntro && !canSubmit}
              onClick={skipCleanIntro ? () => void sendPrompt("free") : undefined}>Clean · free</button>
          </div>
          <button type="button" className="compact-control optimize-send" aria-label="Optimize prompt"
            title={optimizePass === "ai" ? "Optimize with AI (Enter)" : "Optimize with free cleanup (Enter)"}
            disabled={!canSubmit} onClick={() => void sendPrompt(optimizePass)}>Optimize</button>
        </div>
        {!skipCleanIntro && <div ref={cleanPopover} className="clean-popover" id={cleanPopoverId} popover="auto" role="dialog"
          aria-labelledby={`${cleanPopoverId}-title`} onToggle={(event) => {
            if (event.newState === "open") setRememberCleanChoice(false);
          }}>
          <h2 id={`${cleanPopoverId}-title`}>What does Clean do?</h2>
          <p>Clean shortens your prompt by trimming filler and repeated wording while keeping your request.</p>
          <p>It’s free because it uses built-in rules. You can use it without an Anthropic API key.</p>
          {!promptValue.trim() && <p className="meta">Enter a prompt to run Clean.</p>}
          <label className="clean-popover-preference">
            <input type="checkbox" checked={rememberCleanChoice} onChange={(event) => setRememberCleanChoice(event.target.checked)} />
            Don’t show this again
          </label>
          <div className="optimize-controls clean-popover-actions">
            {canSubmit ? <>
              <button type="button" className="compact-control" popoverTarget={cleanPopoverId} popoverTargetAction="hide">Cancel</button>
              <button type="button" className="compact-control clean-action" onClick={() => confirmCleanIntro(true)}>Run Clean</button>
            </> : <button type="button" className="compact-control" onClick={() => confirmCleanIntro(false)}>Done</button>}
          </div>
        </div>}
        {(promptValue.trim() || (chatTarget && !edited.current) || charactersLeft <= 2000) && <div className="optimize-controls composer-extras">
          {promptValue.trim() && <span className="num meta">≈ {formatTokens(estimate)} tokens</span>}
          {chatTarget && !edited.current && <span className="meta"
            title="The panel follows the chat draft until you edit here">{siteName(chatTarget)} linked</span>}
          {charactersLeft <= 2000 && <span className={isTooLong ? "b num" : "num meta"}>{charactersLeft.toLocaleString()} left</span>}
        </div>}
        {hasApiKey === false && <p className="meta">Add your Anthropic API key in Settings for AI optimization.</p>}
        {fileNotices.map((notice) => <p key={notice} className="b" role="alert">{notice}</p>)}
        {sendError && <p className="b" role="alert">{sendError}</p>}
      </section>
    </main>
  );
}

export default Chatbox;
