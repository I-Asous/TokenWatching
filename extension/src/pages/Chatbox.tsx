import { useEffect, useEffectEvent, useId, useRef, useState, type KeyboardEvent } from "react";
import { useAuth } from "@clerk/chrome-extension";
import { useApi, useOrchestrator } from "../api";
import { agentMessage, askedClarifications, askedQuestions, canReply, keepsPreviousResult, openClarification, userMessage, MAX_PROMPT_LENGTH, optimizationMessage, STAGE_MESSAGES, type ChatMessage, type Clarification, type OrchestrationRequest, type OrchestrationResponse } from "../orchestrator";
import { addAttachments, contextName, uploadContextFiles } from "../context";
import type { ContextCreate } from "../contextTypes";
import AttachmentChips, { AttachButton } from "../components/AttachmentPicker";
import ChatReply from "../components/ChatReply";
import QuestionBlanks from "../components/QuestionBlanks";
import ValidationScore from "../components/ValidationScore";
import type { PromptTarget } from "../promptCapture";
import { modelName } from "../modelDetect";
import { autoApplyResult, insertIntoChat, prepareAutoApply, pullChatDraft, type PromptSource } from "../autoApply";
import { loadApiKey, loadSkipCleanIntro, saveSkipCleanIntro } from "../settings";
import PipelineTrace from "../components/PipelineTrace";
import { advancePipelineRun, finishPipelineRun, startPipelineRun, pipelineStageLabel, type PipelineRun } from "../pipelineTrace";
import DiffText from "../components/DiffText";
import { estimateTokens, formatTokens } from "../tokenEstimate";
import { loadSessionTurns, saveSessionTurns } from "../sessionTurns";
import type { PromptActivity } from "../types";
import { rerunHistoryPrompt } from "../historyRerun";

// "free": the local cleanup (Clean, Enter). "ai": the Optimizer and Validator (Optimize, ⌘Enter), paid with the
// person's own Anthropic key
type Pass = "free" | "ai";
type PromptInput = { kind: "composer" } | { kind: "result"; turn: ChatTurn } | { kind: "history"; item: PromptActivity };

type ChatTurn = {
  id: number;
  pass: Pass;
  prompt: string;
  submittedPrompt: string;
  fromHistory?: boolean;
  target: PromptTarget | null;
  // the model picked in the chat when this prompt was sent; missing on turns saved before it was read
  model?: string | null;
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
  // the same questions as blanks in the prompt; missing on turns saved before blanks existed
  clarifications?: Clarification[] | undefined;
  context: ContextCreate[];
  traceRuns: PipelineRun[];
  promptId: number | null;
  startedAt: number;
};

type WhyTarget = { id: number; followUp: boolean };

function AttachedNames({ context }: { context: ContextCreate[] }) {
  if (!context.length) return null;
  return <p className="turn-attachments">Attached: {context.map(contextName).join(", ")}</p>;
}

// The blanks for a turn's open questions: the backend's layout when it pairs up with them, else plain blanks
function clarificationsOf(turn: ChatTurn): Clarification[] {
  return turn.clarifications?.length === turn.questions.length ? turn.clarifications : turn.questions.map(openClarification);
}

// The chat under a result. The agent's first message is left out when it says nothing (a plain result).
// Questions the person has answered aren't listed again: their answer lines say what each was. hideAsked: the
// newest message's questions are on screen as blanks, so they aren't listed either
function ChatThread({ thread, hideAsked = false }: { thread: ChatMessage[]; hideAsked?: boolean }) {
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
          <span className="message-label">You</span><p>{message.content}</p>
        </div>
      : <div className="chat-bubble from-agent" key={index}>
          <span className="message-label">Token Watching</span>
          {message.content.trim() && <p>{message.content}</p>}
          {Boolean(message.questions?.length) && <ul>{message.questions?.map((question) => <li key={question}>{question}</li>)}</ul>}
        </div>)}
  </div>;
}

// The live stages of a run as a ruled list: done ✓, current ●
function StageList({ runs }: { runs: PipelineRun[] }) {
  const steps = runs.at(-1)?.steps ?? [];
  if (!steps.length) return null;
  return <ol className="stage-list" aria-label="Stages">
    {steps.map((step, index) => {
      const current = index === steps.length - 1;
      return <li className="li" key={index}>
        <span className="li-text">{current ? "●" : "✓"} {pipelineStageLabel(step.stage, steps[index - 1]?.stage)}</span>
        <span className="li-v num">{step.endedAt !== undefined ? `${((step.endedAt - step.startedAt) / 1000).toFixed(1)}s` : current ? "…" : ""}</span>
      </li>;
    })}
  </ol>;
}

// Network failures (as opposed to an error the backend sent back) mean the server can't be reached
function isUnreachable(error: unknown): boolean {
  if (error instanceof TypeError) return true;
  const message = error instanceof Error ? error.message : "";
  return /failed to fetch|networkerror|websocket|could not reach|connection (?:lost|closed|refused)/i.test(message);
}

function weekStart(): number {
  const start = new Date();
  start.setHours(0, 0, 0, 0);
  start.setDate(start.getDate() - start.getDay());
  return start.getTime();
}

function siteName(target: PromptTarget): string {
  return target === "claude" ? "CLAUDE" : "CHATGPT";
}

function isTyping(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return Boolean(element && (element.tagName === "TEXTAREA" || element.tagName === "INPUT" || element.isContentEditable));
}

// active: home is the view on screen. It stays mounted behind the other views, but its keys only work while shown
function Chatbox({ active = true, historyPrompt, onHistoryPromptStarted }: {
  active?: boolean;
  historyPrompt?: PromptActivity | undefined;
  onHistoryPromptStarted?: () => void;
} = {}) {
  const { userId } = useAuth();
  const api = useApi();
  const runOrchestrator = useOrchestrator();
  const [promptValue, setPromptValue] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [fileErrors, setFileErrors] = useState<Record<number, string>>({});
  const [fileNotices, setFileNotices] = useState<string[]>([]);
  const [chatTarget, setChatTarget] = useState<PromptTarget | null>(null);
  const [target, setTarget] = useState<PromptTarget | null>(null);
  // the model picked in the linked chat's model menu, null when it can't be read or nothing is linked
  const [model, setModel] = useState<string | null>(null);
  const [isSending, setIsSending] = useState(false);
  const [sendMessage, setSendMessage] = useState("");
  const [sendError, setSendError] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [why, setWhy] = useState<WhyTarget | null>(null);
  const [views, setViews] = useState<Record<number, "diff" | "clean">>({});
  const [hasApiKey, setHasApiKey] = useState<boolean | null>(null);
  const [skipCleanIntro, setSkipCleanIntro] = useState(false);
  const [rememberCleanChoice, setRememberCleanChoice] = useState(false);
  const [offline, setOffline] = useState(false);
  const [lastRun, setLastRun] = useState<{ pass: Pass; input: PromptInput }>({ pass: "free", input: { kind: "composer" } });
  const [historyResultId, setHistoryResultId] = useState<number | null>(null);
  const [weekSaved, setWeekSaved] = useState<number | null>(null);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [, setTick] = useState(0);
  // answers typed or tapped into a turn's blanks, kept here so a reply that fails doesn't lose them
  const [blankAnswers, setBlankAnswers] = useState<Record<number, (string | null)[]>>({});
  // the turn whose questions are being answered in the free-text box instead of the blanks
  const [typingReply, setTypingReply] = useState<number | null>(null);
  const promptInput = useRef<HTMLTextAreaElement>(null);
  const cleanPopover = useRef<HTMLDivElement>(null);
  const cleanPopoverId = useId();
  const startedHistoryPrompt = useRef<PromptActivity | null>(null);
  const pastedHistory = useRef<string | null>(null);
  // set once the person types in the panel: the chat draft stops overwriting the box until they re-pull
  const edited = useRef(false);
  const cancels = useRef(new Map<number, AbortController>());
  const restored = useRef(false);

  useEffect(() => {
    void loadSkipCleanIntro().then((skip) => { if (skip) setSkipCleanIntro(true); }).catch(() => {});
  }, []);

  const startHistoryPrompt = useEffectEvent((item: PromptActivity) => {
    onHistoryPromptStarted?.();
    void sendPrompt("ai", { kind: "history", item });
  });
  useEffect(() => {
    if (!active || isSending || !historyPrompt || startedHistoryPrompt.current === historyPrompt) return;
    startedHistoryPrompt.current = historyPrompt;
    startHistoryPrompt(historyPrompt);
  }, [active, historyPrompt, isSending]);

  useEffect(() => {
    if (!active || historyResultId === null) return;
    document.getElementById(`history-result-${historyResultId}`)?.scrollIntoView({ block: "start" });
    setHistoryResultId(null);
  }, [active, historyResultId]);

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
        if (draft.status === "unsupported") { setChatTarget(null); setModel(null); return; }
        setChatTarget(draft.target);
        setTarget(draft.target);
        if (draft.status !== "unreachable") setModel(draft.model);
        if (draft.status === "pulled" && !edited.current) setPromptValue(draft.promptText);
      });
    }
    function onMessage(message: { action?: string; target?: PromptTarget; promptText?: string; model?: string | null }, sender?: chrome.runtime.MessageSender) {
      if (message?.action !== "draft_changed" || !message.target || typeof message.promptText !== "string") return;
      if (sender?.tab && !sender.tab.active) return;
      setChatTarget(message.target);
      setTarget(message.target);
      setModel(typeof message.model === "string" ? message.model : null);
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

  // This week's saving, for the one big number on an empty home
  useEffect(() => {
    if (!userId) return;
    let active = true;
    function refresh() {
      api("/prompt-w-optimized").then((data: PromptActivity[]) => {
        if (!active) return;
        const start = weekStart();
        setWeekSaved(data.filter((record) => (record.user_id === undefined || record.user_id === userId)
          && Date.parse(record.org_prompt_input_time) >= start)
          .reduce((sum, record) => sum + Math.max(0, record.tokens_saved ?? 0), 0));
      }).catch(() => { if (active) setWeekSaved(null); });
    }
    refresh();
    window.addEventListener("prompt-history-updated", refresh);
    return () => { active = false; window.removeEventListener("prompt-history-updated", refresh); };
  }, [api, userId]);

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

  // Elapsed time on a running AI pass
  const aiRunning = turns.some((turn) => turn.pass === "ai" && (turn.status === "processing" || turn.optimizingFurther));
  useEffect(() => {
    if (!aiRunning) return;
    const timer = window.setInterval(() => setTick((value) => value + 1), 100);
    return () => window.clearInterval(timer);
  }, [aiRunning]);

  const charactersLeft = MAX_PROMPT_LENGTH - promptValue.length;
  const isTooLong = charactersLeft < 0;
  const canRunClean = !isSending && !isTooLong && Boolean(promptValue.trim());
  const estimate = estimateTokens(promptValue);

  function closeCleanIntro(runClean = false) {
    cleanPopover.current?.hidePopover();
    if (rememberCleanChoice) {
      setSkipCleanIntro(true);
      void saveSkipCleanIntro().catch(() => {});
    }
    if (runClean && canRunClean) void sendPrompt("free");
  }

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
    const site = siteName(draft.status === "unsupported" ? "chatgpt" : draft.target);
    if (draft.status === "pulled" || draft.status === "empty") setModel(draft.model);
    if (draft.status === "pulled") {
      setTarget(draft.target);
      setPromptValue(draft.promptText);
    } else if (draft.status === "empty") {
      setSendMessage(`The ${site} chat box is empty. Type your prompt there first.`);
    } else if (draft.status === "unreachable") {
      setSendError(`Couldn't read the ${site} chat box. Refresh the page and try again.`);
    } else {
      setChatTarget(null);
      setModel(null);
      setSendError("Open CHATGPT or CLAUDE to link your draft.");
    }
  }

  // Enter cleans for free, ⌘/Ctrl+Enter optimizes, Shift+Enter starts a new line. An Enter that confirms an
  // IME composition (Japanese, Chinese...) only ends the composition
  function sendOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void sendPrompt(event.metaKey || event.ctrlKey ? "ai" : "free");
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

  function failed(error: unknown, fallback: string) {
    if (isUnreachable(error)) setOffline(true);
    setSendError(error instanceof Error ? error.message : fallback);
  }

  async function sendPrompt(pass: Pass = "free", input: PromptInput = { kind: "composer" }) {
    if (isSending) return;
    const previousTurn = input.kind === "result" ? input.turn : null;
    const saved = input.kind === "history" ? input.item : null;
    const txtPrompt = (saved?.org_prompt_txt ?? previousTurn?.result ?? promptValue).trim();
    const promptTarget = saved ? (saved.target === "claude" ? "claude" : saved.target === "chatgpt" ? "chatgpt" : null)
      : previousTurn ? previousTurn.target : target;
    // a rerun keeps the model its prompt was sent for; a typed prompt only takes the chat's model for the chat's site
    const promptModel = saved ? null : previousTurn ? previousTurn.model ?? null : chatTarget === promptTarget ? model : null;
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
    const pastedHistoryPrompt = Boolean(saved && files.length === 0
      && (!promptValue.trim() || (pastedHistory.current === txtPrompt && promptValue.trim() === txtPrompt)));
    if (pastedHistoryPrompt) {
      pastedHistory.current = txtPrompt;
      edited.current = true;
      setPromptValue(txtPrompt);
    }

    setIsSending(true);
    setSendError("");
    setSendMessage("");
    setLastRun({ pass, input });
    const turnId = Math.max(Date.now(), (turns.at(-1)?.id ?? 0) + 1);
    if (saved) setHistoryResultId(turnId);
    const label = pass === "ai" ? (input.kind === "composer" ? "Optimization" : "Reoptimization") : (previousTurn ? "Clean again" : "Cleanup");
    const cancel = new AbortController();
    if (pass === "ai") cancels.current.set(turnId, cancel);
    setTurns((previousTurns) => [
      ...previousTurns,
      { id: turnId, pass, prompt: txtPrompt, submittedPrompt: txtPrompt, target: promptTarget, model: promptModel, result: null, status: "processing",
        wasOptimized: null, optimizationMessage: null, details: null, stage: null,
        optimizingFurther: false, furtherDetails: null, furtherMessage: null,
        promptSource: null, applyMessage: null, thread: [], questions: [], clarifications: [], context: previousTurn?.context ?? [],
        traceRuns: [startPipelineRun(label)], promptId: null, startedAt: Date.now(), fromHistory: Boolean(saved) },
    ]);

    try {
      const promptSource = saved ? null : await prepareAutoApply(promptTarget);
      // files are uploaded once, here, and the same uploads are sent with every later run of this prompt
      let context: ContextCreate[] = previousTurn?.context ?? [];
      if (input.kind === "composer" && files.length) {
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
      const onStage = (stage: string) => recordStage(turnId, stage);
      const run = (request: OrchestrationRequest, stage: (stage: string) => void) => runOrchestrator(request, stage,
        (draft) => {
          if (saved && draft.finalPrompt.trim() === txtPrompt) return;
          setTurns((current) => current.map((turn) => turn.id === turnId && turn.status === "processing"
            ? { ...turn, result: draft.finalPrompt } : turn));
        },
        pass === "ai" ? cancel.signal : undefined);
      const result = saved
        ? await rerunHistoryPrompt({ org_prompt_txt: txtPrompt, target: promptTarget }, run, onStage)
        : await run({ prompt: txtPrompt, target: promptTarget, model: promptModel, context, optimizeFurther: pass === "ai" }, onStage);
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
      if (input.kind === "composer" || pastedHistoryPrompt) {
        setPromptValue((current) => current.trim() === txtPrompt ? "" : current);
        pastedHistory.current = null;
      }
      if (input.kind === "composer") {
        setFiles([]);
        setFileErrors({});
        setFileNotices([]);
        edited.current = true;
      }
      setSendMessage(questions.length ? "Answer the questions below, or skip them." : "");
      if (!saved && !questions.length) {
        const applied = await autoApplyResult(promptSource, result, promptTarget);
        setTurns((current) => current.map((turn) => turn.id === turnId
          ? { ...turn, promptSource: applied.source, applyMessage: applied.message } : turn));
      }
    } catch (error) {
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
    const turn = turns.find((item) => item.id === turnId);
    if (!turn || !canReply(turn.thread)) return false;
    const thread = [...turn.thread, userMessage(text)];
    setIsSending(true);
    setSendError("");
    setSendMessage("");
    const cancel = new AbortController();
    cancels.current.set(turnId, cancel);
    setTurns((current) => current.map((item) => item.id === turnId
      ? { ...item, thread, questions: [], clarifications: [], optimizingFurther: true, stage: null, furtherMessage: null, startedAt: Date.now(),
        traceRuns: [...item.traceRuns, startPipelineRun("Chat reply")] } : item));
    try {
      const result = await runOrchestrator(
        { prompt: turn.prompt, target: turn.target, model: turn.model ?? null, conversation: thread, context: turn.context,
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
    if (!turn.result?.trim()) return;
    const message = await insertIntoChat(turn.target, turn.result);
    setTurns((current) => current.map((item) => item.id === turn.id
      ? { ...item, applyMessage: message ?? `Inserted into ${turn.target ? siteName(turn.target) : "the chat"}. Review it and send.` } : item));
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
    setWhy((current) => current && gone.has(current.id) ? null : current);
    setViews((current) => Object.fromEntries(Object.entries(current).filter(([id]) => !gone.has(Number(id)))));
    setSendMessage("");
    setSendError("");
    // an empty box goes back to following the chat, so the next draft typed there flows straight in
    if (!promptValue.trim()) edited.current = false;
    promptInput.current?.focus();
  }

  // only the newest result takes chat replies; an older one is finished
  const latestId = turns.filter((turn) => turn.status === "complete").at(-1)?.id;
  const latest = turns.find((turn) => turn.id === latestId);
  // the agent is waiting on the newest result's questions: the panel's edge turns yellow until they're answered or skipped
  const paused = Boolean(latest?.questions.length && !latest.optimizingFurther);
  useEffect(() => {
    document.getElementById("root")?.classList.toggle("paused", paused);
  }, [paused]);

  // Single keys act on the newest result when focus isn't in a text field: I insert, C copy, D diff, W why.
  // Esc stops a running AI pass, R retries after a connection failure
  useEffect(() => {
    function onKey(event: globalThis.KeyboardEvent) {
      if (!active || event.defaultPrevented || cleanPopover.current?.matches(":popover-open")) return;
      if (event.key === "Escape") {
        for (const controller of cancels.current.values()) controller.abort();
        return;
      }
      if (isTyping(event.target) || event.metaKey || event.ctrlKey || event.altKey) return;
      const key = event.key.toLowerCase();
      if (key === "r" && offline) { event.preventDefault(); void sendPrompt(lastRun.pass, lastRun.input); return; }
      if (!latest?.result) return;
      if (key === "i") { event.preventDefault(); void insert(latest); }
      else if (key === "c") { event.preventDefault(); void copy(latest); }
      else if (key === "d") setViews((current) => ({ ...current, [latest.id]: (current[latest.id] ?? "diff") === "diff" ? "clean" : "diff" }));
      else if (key === "x") { event.preventDefault(); clearTurns([latest.id]); }
      else if (key === "w" && latest.details) setWhy((current) => current?.id === latest.id ? null : { id: latest.id, followUp: false });
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // Why this result: inline under the turn (not a separate page), from the run's own response
  function renderWhy(turn: ChatTurn, details: OrchestrationResponse) {
    const optimizerAttempt = details.optimizerAttempts?.find((attempt) => attempt.optimizedPrompt === details.finalPrompt);
    const validationAttempt = (details.attempts ?? [])
      .filter((attempt) => attempt.passed && attempt.optimizedPrompt === details.finalPrompt && Number.isFinite(attempt.qualityScore))
      .sort((a, b) => b.qualityScore - a.qualityScore)[0];
    const changes = optimizerAttempt?.changes ?? details.changes ?? [];
    const audit = details.auditResult;
    return <div className="why row" aria-label="Why this result">
      <div><h3>Your prompt</h3><p className="why-prompt">{turn.submittedPrompt}</p><AttachedNames context={turn.context} /></div>
      {turn.thread.some((message) => message.role === "user") && <div><h3>Conversation</h3><ChatThread thread={turn.thread} /></div>}
      {(audit?.severity || Boolean(audit?.issues?.length)) && <div>
        <h3>Auditor{audit?.severity ? ` · ${audit.severity.toLowerCase()}` : ""}</h3>
        {Boolean(audit?.issues?.length) && <ul>{audit?.issues?.map((issue, index) => <li key={index}>{issue}</li>)}</ul>}
      </div>}
      {(optimizerAttempt || changes.length > 0 || Boolean(details.promptTypes?.length)) && <div>
        <h3>Optimizer{optimizerAttempt ? " · Selected result" : ""}</h3>
        {changes.length > 0 && <ul>{changes.map((change, index) => <li key={index}>{change}</li>)}</ul>}
        {Boolean(optimizerAttempt?.preservedConstraints?.length) && <>
          <h3>Requirements kept</h3>
          <ul>{optimizerAttempt?.preservedConstraints?.map((item, index) => <li key={index}>{item}</li>)}</ul>
        </>}
        {details.needsClarification && Boolean(details.questions?.length) && <>
          <h3>Clarification needed</h3>
          <ul>{details.questions?.map((question, index) => <li key={index}>{question}</li>)}</ul>
        </>}
        {Boolean(details.promptTypes?.length) && <div className="pills">
          {details.promptTypes?.map((type, index) => <span className="pill pill-o" key={index}>{type}</span>)}
        </div>}
      </div>}
      {(validationAttempt || details.error) && <div>
        <h3>Validator</h3>
        {validationAttempt && <>
          <ValidationScore score={validationAttempt.qualityScore} passed={validationAttempt.passed} />
          <p>{validationAttempt.reasoning}</p>
          {validationAttempt.reactTrace ? <details><summary className="link">Full review</summary><p className="why-prompt">{validationAttempt.reactTrace}</p></details> : null}
        </>}
        {details.error ? <p role="alert" className="b">{details.error}</p> : null}
      </div>}
      <div><h3>Result</h3><p className="why-prompt">{details.finalPrompt}</p></div>
      <p className="meta">{details.wasOptimized ? "Optimized prompt accepted." : "Original prompt kept."}</p>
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

  return (
    <main className="view home">
      {chatTarget
        ? <div className="row"><div className="split">
            <span>● {siteName(chatTarget)}{model ? ` · ${modelName(model)}` : ""}</span>
            <button type="button" className="link" disabled={isSending} onClick={() => void pullFromChat()}
              title={`Replace this text with what you've typed in ${siteName(chatTarget)}`}>
              {edited.current ? "Re-pull ⟲" : "Linked ⟲"}
            </button>
          </div></div>
        : <div className="row row-grey"><p className="b">○ No chat detected</p><p>Open CHATGPT or CLAUDE to link the draft automatically.</p></div>}

      {offline && <div className="box" role="alert">
        <p className="b">⚠ Server unreachable</p>
        <p>Your draft is kept. Both passes need the server, so try again when the connection is back.</p>
        <div className="btns"><button type="button" className="btn" disabled={isSending}
          onClick={() => void sendPrompt(lastRun.pass, lastRun.input)}>Retry <span className="key">R</span></button></div>
      </div>}

      {turns.length === 0 && weekSaved !== null && <div className="row">
        <p className="cap">This week</p>
        <p className="big">{formatTokens(weekSaved)}</p>
        <p>Tokens saved</p>
      </div>}

      {turns.length > 0 && <section className="prompt-results-section" aria-label="Results">
        {turns.length > 1 && <div className="row row-grey"><div className="split">
          <span className="cap">{turns.length} results</span>
          <button type="button" className="link" disabled={isSending} onClick={() => clearTurns(turns.map((turn) => turn.id))}>Clear all</button>
        </div></div>}
        {turns.map((turn) => {
          const view = views[turn.id] ?? "diff";
          const running = turn.status === "processing";
          const aiActive = turn.pass === "ai" && (running || turn.optimizingFurther);
          const elapsed = ((Date.now() - turn.startedAt) / 1000).toFixed(1);
          const whyDetails = why?.id === turn.id ? (why.followUp ? turn.furtherDetails : turn.details) : null;
          return <div className="chat-turn" key={turn.id} id={turn.fromHistory ? `history-result-${turn.id}` : undefined}>
            <div className="row">
              <div className="split">
                <span className="b">{running ? (turn.result ? "Free cleanup ready" : turn.pass === "ai" ? "Optimizing" : "Cleaning") : turn.status === "error" ? "No result" : "Result"}</span>
                <span className="split">
                  {delta(turn.details) && <span className="b num">{delta(turn.details)}</span>}
                  <button type="button" className="icon-btn" aria-label="Clear this result" title="Clear this result (X)"
                    onClick={() => clearTurns([turn.id])}>×</button>
                </span>
              </div>
              {turn.fromHistory && running && promptValue.trim() !== turn.submittedPrompt && <p className="result-prompt">{turn.submittedPrompt}</p>}
              {turn.status === "complete" && turn.result && turn.submittedPrompt !== turn.result && <div className="seg" role="group" aria-label="Result view">
                <button type="button" aria-pressed={view === "diff"} onClick={() => setViews((current) => ({ ...current, [turn.id]: "diff" }))}>Diff</button>
                <button type="button" aria-pressed={view === "clean"} onClick={() => setViews((current) => ({ ...current, [turn.id]: "clean" }))}>Clean</button>
              </div>}
              {turn.result !== null && <div data-result={turn.result}>
                {turn.status === "complete" && view === "diff" && turn.submittedPrompt !== turn.result
                  ? <DiffText original={turn.submittedPrompt} result={turn.result} />
                  : <p className="result-prompt">{turn.result}</p>}
              </div>}
              {running && !turn.result && turn.pass === "free" && <p className="working">{STAGE_MESSAGES[turn.stage ?? ""] ?? "Cleaning"}</p>}
              {turn.status === "error" && <p>Could not get a result. You can try again.</p>}
              <AttachedNames context={turn.context} />
              {turn.status === "complete" && Boolean(turn.details?.auditResult?.issues?.length) && <ul className="findings" aria-label="Findings">
                {turn.details?.auditResult?.issues?.slice(0, 3).map((issue, index) => <li key={index}><span>—</span><span>{issue}</span></li>)}
              </ul>}
            </div>

            {aiActive && <>
              <div className="row row-inv"><div className="split"><span className="b working">✦ Optimizing</span><span className="num">{elapsed}s · Esc</span></div></div>
              <StageList runs={turn.traceRuns} />
            </>}

            {turn.status === "complete" && <div className="row">
              {turn.optimizationMessage && !turn.wasOptimized && <p className="meta">{turn.optimizationMessage}</p>}
              {(() => {
                const replying = turn.id === latestId && hasApiKey !== false && !turn.optimizingFurther && canReply(turn.thread);
                const blanks = replying && turn.questions.length > 0 && typingReply !== turn.id;
                const skip = () => {
                  setTypingReply(null);
                  setTurns((current) => current.map((item) => item.id === turn.id
                    ? { ...item, questions: [], clarifications: [], furtherMessage: "Questions skipped. Your current result was kept." } : item));
                };
                return <>
                  <ChatThread thread={turn.thread} hideAsked={blanks} />
                  {blanks && <QuestionBlanks prompt={turn.prompt} clarifications={clarificationsOf(turn)}
                    answers={blankAnswers[turn.id] ?? []} disabled={isSending}
                    onAnswers={(answers) => setBlankAnswers((current) => ({ ...current, [turn.id]: answers }))}
                    onSend={(text) => sendReply(turn.id, text)} onSkip={skip} onTypeInstead={() => setTypingReply(turn.id)} />}
                  {replying && !blanks && <ChatReply disabled={isSending} asking={turn.questions.length > 0}
                    onSend={(text) => sendReply(turn.id, text)} onSkip={skip} />}
                </>;
              })()}
              {turn.furtherMessage && <p role="status" className="note">{turn.furtherMessage}</p>}
              {turn.applyMessage && <p role="status" className="note">{turn.applyMessage}</p>}
              <div className="actions" role="group" aria-label="Result actions">
                <button type="button" className="action action-primary" disabled={!turn.result?.trim()} onClick={() => void insert(turn)}>
                  Insert into chat <span className="key">I</span>
                </button>
                <button type="button" className="action" disabled={!turn.result?.trim()} onClick={() => void copy(turn)}>
                  {copiedId === turn.id ? "✓ Copied" : <>Copy <span className="key">C</span></>}
                </button>
                <button type="button" className="action" disabled={isSending || !turn.result?.trim()}
                  title={turn.pass === "ai" ? "Optimize this result again" : "Clean this result again"}
                  onClick={() => void sendPrompt(turn.pass, { kind: "result", turn })}>Rerun</button>
              </div>
              <div className="btns">
                {turn.details && <button type="button" className="link" aria-label="Show why" aria-expanded={why?.id === turn.id && !why.followUp}
                  onClick={() => setWhy((current) => current?.id === turn.id && !current.followUp ? null : { id: turn.id, followUp: false })}>
                  {why?.id === turn.id && !why.followUp ? "▾" : "▸"} Why
                </button>}
                {turn.furtherDetails && <button type="button" className="link" aria-label="Show follow-up why" aria-expanded={why?.id === turn.id && why.followUp}
                  onClick={() => setWhy((current) => current?.id === turn.id && current.followUp ? null : { id: turn.id, followUp: true })}>
                  {why?.id === turn.id && why.followUp ? "▾" : "▸"} Follow-up why
                </button>}
              </div>
            </div>}
            {whyDetails && renderWhy(turn, whyDetails)}
            <div className="row"><PipelineTrace runs={turn.traceRuns} /></div>
          </div>;
        })}
        {sendMessage && <p className="row" role="status">{sendMessage}</p>}
      </section>}

      <section className="prompt-editor-section" aria-label={turns.length > 0 ? "Next prompt" : "Your prompt"}>
        <div className="row">
          <p className="cap">{turns.length > 0 ? "Next prompt" : "Prompt"}</p>
          <AttachmentChips files={files} errors={fileErrors} disabled={isSending} onRemove={removeFile} />
          <textarea
            ref={promptInput}
            className="composer-textarea"
            value={promptValue}
            aria-label="Enter a prompt"
            placeholder={chatTarget ? `Start typing in ${siteName(chatTarget)}, or here.` : "Paste or type a prompt…"}
            title="Enter cleans · ⌘Enter optimizes · Shift+Enter adds a line"
            onChange={(event) => { edited.current = true; pastedHistory.current = null; setPromptValue(event.target.value); }}
            onKeyDown={sendOnEnter}
          />
          {fileNotices.map((notice) => <p key={notice} className="b" role="alert">{notice}</p>)}
        </div>
        <div className="row"><div className="split">
          <span className={estimate ? "b num" : "num"} aria-live="polite">≈ {formatTokens(estimate)} tokens</span>
          <span className="split">
            {charactersLeft <= 2000 && <span className={isTooLong ? "b num" : "num meta"}>{charactersLeft.toLocaleString()} left</span>}
            <AttachButton disabled={isSending} onPick={attachFiles} />
          </span>
        </div></div>
        <div className="row">
          {hasApiKey === false && <p className="meta">Add your Anthropic API key in Settings to use Optimize.</p>}
          <div className="btns">
            <button type="button" className="btn btn-fill" aria-label="Clean prompt"
              disabled={!canRunClean} aria-haspopup={skipCleanIntro ? undefined : "dialog"}
              title={skipCleanIntro ? "Free local cleanup" : "About free cleanup"}
              popoverTarget={skipCleanIntro ? undefined : cleanPopoverId}
              onClick={skipCleanIntro ? () => void sendPrompt("free") : undefined}>
              Clean · free <span className="key">↵</span>
            </button>
            <button type="button" className="btn" aria-label="Optimize prompt" title="AI rewrite with your API key (⌘Enter)"
              disabled={isSending || isTooLong || !promptValue.trim() || hasApiKey === false} onClick={() => void sendPrompt("ai")}>
              ✦ Optimize <span className="key">⌘↵</span>
            </button>
          </div>
          {active && !skipCleanIntro && <div className="clean-intro" ref={cleanPopover} id={cleanPopoverId} popover="auto" role="dialog"
            aria-labelledby={`${cleanPopoverId}-title`} onToggle={(event) => {
              if (event.newState === "open") setRememberCleanChoice(false);
            }}>
            <h2 id={`${cleanPopoverId}-title`}>What does Clean do?</h2>
            <p>Clean shortens your prompt by removing filler and repeated wording while keeping your request.</p>
            <p>It uses built-in rules and is free to run without an API key.</p>
            <label className="clean-intro-preference">
              <input type="checkbox" checked={rememberCleanChoice} onChange={(event) => setRememberCleanChoice(event.target.checked)} />
              Don’t show this again
            </label>
            <div className="btns">
              <button type="button" className="btn" onClick={() => closeCleanIntro()}>Close</button>
              <button type="button" className="btn btn-fill" disabled={!canRunClean}
                onClick={() => closeCleanIntro(true)}>Run Clean</button>
            </div>
          </div>}
          {sendError && <p className="b" role="alert">{sendError}</p>}
        </div>
      </section>
      <p className="row row-end meta">↵ Cleans · ⌘↵ Optimizes · ? Shortcuts</p>
    </main>
  );
}

export default Chatbox;
