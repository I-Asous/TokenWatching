import type { ContextCreate } from "./contextTypes";
import { saveRedactions } from "./redactions";

// One message in the chat about a prompt (ChatMessage in backend/schema/orchestration.py). "user": the person's
// reply, an answer or what to change. "assistant": the agent's reply from a result, with the questions it asked and
// the rewrite it showed. The whole thread is sent with the original prompt each round; it only guides the rewrite
// and is never pasted into the prompt
export type ChatMessage = { role: "user" | "assistant"; content: string; questions?: string[]; prompt?: string };

export const MAX_PROMPT_LENGTH = 20_000;

export type OrchestrationRequest = {
  prompt: string;
  target: string | null;
  // the model picked in the chat's model menu (modelDetect.ts), which the backend prices the prompt at and, for
  // Claude, counts its tokens with; null or missing when it couldn't be read
  model?: string | null;
  // the chat so far, sent with the original prompt
  conversation?: ChatMessage[];
  optimizeFurther?: boolean;
  // the user's own Anthropic key, only sent with optimizeFurther
  apiKey?: string;
  // files already uploaded for this prompt (context.ts), sent with every run of it: each run is saved on its own
  // and the pipeline is told their names, so "this" or "the file" isn't read as missing material
  context?: ContextCreate[];
  prompt_id?: number;
};

export type OptimizationAttempt = {
  originalTokens: number;
  optimizedTokens: number;
  tokensSaved: number;
  percentSaved: number;
  optimizedPrompt: string;
  changes?: string[];
  preservedConstraints?: string[];
};

// One asked question as a blank in the prompt (Clarification in agents/analysis/vagueness.py). start/end: the
// words it's about in the prompt, or null when they aren't in it (the blank goes after the prompt). label names
// the answer ("for", "length"); empty for a question the agent worded itself
export type Clarification = {
  question: string;
  label: string;
  options: string[];
  start: number | null;
  end: number | null;
};

export type OrchestrationResponse = {
  originalPrompt?: string;
  finalPrompt: string;
  wasOptimized: boolean;
  error?: string | null;
  tokensSaved?: number;
  percentSaved?: number;
  changes?: string[];
  promptTypes?: string[];
  auditResult?: { issues?: string[]; severity?: string; token_count?: number };
  optimizerAttempts?: OptimizationAttempt[];
  attempts?: Array<{
    passed: boolean;
    qualityScore: number;
    reasoning: string;
    optimizedPrompt?: string;
    reactTrace?: string;
  }>;
  canOptimizeFurther?: boolean;
  needsClarification?: boolean;
  questions?: string[];
  // the same questions laid out as blanks in the prompt (vagueness.clarificationsFor), one per question in order;
  // missing from older backends
  clarifications?: Clarification[];
  // What the agent says in the chat this round; empty outside a conversation
  reply?: string;
  // Free ambiguity findings; optional for older saved responses.
  vagueness?: { level?: string; score?: number; questions?: string[] };
  prompt_id?: number;
  redactions?: Record<string, string>;

};

// Most messages one request may carry (MAX_CONVERSATION_MESSAGES in backend/schema/orchestration.py). The reply box
// closes once a thread is this long, so a request never has to drop the start of the chat
export const MAX_CONVERSATION_MESSAGES = 20;
const MAX_MESSAGE_LENGTH = 2000;

// The questions the agent asked this round, to answer in the chat
export function askedQuestions(result: OrchestrationResponse): string[] {
  return result.needsClarification ? (result.questions ?? []).filter((question) => question.trim()) : [];
}

// A question with nothing known about it: typed answer only, placed after the prompt
export function openClarification(question: string): Clarification {
  return { question, label: "", options: [], start: null, end: null };
}

const MAX_OPTIONS = 4;

// One blank per asked question, in order. The backend's layout is used when it pairs up with the questions and
// reads right; otherwise (an older backend, a broken entry) each question gets a plain blank
export function askedClarifications(result: OrchestrationResponse): Clarification[] {
  const questions = askedQuestions(result);
  const given = Array.isArray(result.clarifications) && result.clarifications.length === questions.length
    ? result.clarifications : [];
  return questions.map((question, index) => {
    const item = given[index];
    if (!item || typeof item.question !== "string" || !item.question.trim()) return openClarification(question);
    const place = Number.isInteger(item.start) && Number.isInteger(item.end) && item.start! < item.end!;
    return {
      question: item.question,
      label: typeof item.label === "string" ? item.label : "",
      options: Array.isArray(item.options)
        ? item.options.filter((option) => typeof option === "string" && option.trim()).slice(0, MAX_OPTIONS) : [],
      start: place ? item.start : null,
      end: place ? item.end : null,
    };
  });
}

// The questions to list under a result where there's no chat (History): the agent's when it asked, else the free
// ones for a vague prompt
export function clarifyingQuestions(result: OrchestrationResponse): string[] {
  const asked = askedQuestions(result);
  if (asked.length || result.needsClarification) return asked;
  return result.vagueness && result.vagueness.level !== "clear"
    ? (result.vagueness.questions ?? []).filter((question) => question.trim()) : [];
}

// The agent's side of a round, for the thread: its reply, the questions it asked and the rewrite it showed
export function agentMessage(result: OrchestrationResponse): ChatMessage {
  return {
    role: "assistant",
    content: (result.reply ?? "").trim().slice(0, MAX_MESSAGE_LENGTH),
    questions: askedQuestions(result),
    prompt: result.wasOptimized && !result.error ? result.finalPrompt : "",
  };
}

// The person's reply, trimmed to what the backend accepts
export function userMessage(text: string): ChatMessage {
  return { role: "user", content: text.trim().slice(0, MAX_MESSAGE_LENGTH) };
}

// Whether the person can still reply in this thread (one more message and the agent's answer must fit)
export function canReply(thread: ChatMessage[]): boolean {
  return thread.length + 2 <= MAX_CONVERSATION_MESSAGES;
}

export const STAGE_MESSAGES: Record<string, string> = {
  uploading: "Uploading files",
  auditing: "Auditing your prompt",
  optimizing: "Optimizing prompt",
  validating: "Checking the meaning stayed the same",
};

export function optimizationMessage(result: OrchestrationResponse): string {
  if (result.error?.includes("authentication_error")) return "Your Anthropic API key was rejected. Check it in Settings.";
  if (result.error) return `Optimization failed: ${result.error}`;
  if (result.needsClarification) return "Answer below to get a clearer prompt.";
  if (result.canOptimizeFurther) return "Free cleanup complete. An optional rewrite may make this clearer.";
  if (result.attempts?.some((attempt) => !attempt.passed)) return "No rewrite passed validation; original kept.";
  return "Original prompt kept; no further changes needed.";
}

// An optional rewrite replaces the previous result only when one was accepted and it differs from what the person
// already has: with no better rewrite, the backend falls back to the same free cleanup they were shown first
export function keepsPreviousResult(result: OrchestrationResponse, previousPrompt?: string | null): boolean {
  return Boolean(result.error) || !result.wasOptimized || result.finalPrompt === previousPrompt;
}

// Whether a "done" or "draft" message carries a result the extension can show
function isResult(result: unknown): result is OrchestrationResponse {
  const candidate = result as Partial<OrchestrationResponse> | null;
  return Boolean(candidate) && typeof candidate!.finalPrompt === "string" && typeof candidate!.wasOptimized === "boolean"
    && (candidate!.attempts === undefined || Array.isArray(candidate!.attempts));
}

// How long the socket stays open after the result, waiting for the backend to say the run's history is saved
export const SAVED_WAIT_MS = 30_000;

export type OrchestrationEvents = {
  // the free result, sent while the AI rewrite is still running (backend "draft" message)
  onDraft?: (draft: OrchestrationResponse) => void;
  // the run's history is saved (backend "saved" message, after the result): reload History now to see this run.
  // Without it the socket closes as soon as the result arrives
  onSaved?: () => void;
};

export function runOrchestration(
  apiBaseUrl: string,
  token: string,
  body: OrchestrationRequest,
  onStage: (stage: string) => void,
  signal: AbortSignal,
  events: OrchestrationEvents = {},
): Promise<OrchestrationResponse> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new Error("Optimization cancelled."));
      return;
    }
    const url = new URL(`${apiBaseUrl.replace(/\/$/, "")}/orchestrator/ws`);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(url);
    let settled = false;
    let savedTimer: ReturnType<typeof setTimeout> | undefined;
    const timer = setTimeout(() => finish(new Error("Optimization timed out. Please try again.")), 180_000);
    const abort = () => finish(new Error("Optimization cancelled."));

    function close() {
      clearTimeout(savedTimer);
      ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null;
      ws.close();
    }

    function finish(error: Error | null, result?: OrchestrationResponse) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      if (error || !events.onSaved) {
        close();
      } else {
        // the result is in; the socket stays open for the "saved" message, or closes quietly without it
        ws.onerror = ws.onclose = () => close();
        savedTimer = setTimeout(close, SAVED_WAIT_MS);
      }
      if (error) reject(error);
      else resolve(result!);
    }

    signal.addEventListener("abort", abort, { once: true });
    ws.onopen = () => ws.send(JSON.stringify({ ...body, token }));
    ws.onmessage = (event) => {
      if (settled) {
        // after the result only "saved" matters; anything else is ignored
        try {
          if (JSON.parse(event.data)?.stage === "saved") {
            close();
            events.onSaved?.();
          }
        } catch {
          close();
        }
        return;
      }
      try {
        const message = JSON.parse(event.data);
        if (message?.stage === "done") {
          const result = message.result;
          if (!isResult(result)) {
            throw new Error("Invalid result");
          }
          if (result.prompt_id && result.redactions) void saveRedactions(result.prompt_id, result.redactions);
          finish(null, result);
        } else if (message?.stage === "draft") {
          // a draft that can't be read is skipped: the final result still comes
          if (isResult(message.result)) events.onDraft?.(message.result);
        } else if (message?.stage === "failed") {
          finish(new Error("Optimization failed. Please try again."));
        } else if (typeof message?.stage === "string") {
          onStage(message.stage);
        } else {
          throw new Error("Invalid stage");
        }
      } catch {
        finish(new Error("Could not read the optimization response. Please try again."));
      }
    };
    ws.onerror = () => finish(new Error("Could not connect to the backend. Please try again."));
    ws.onclose = (event) => finish(new Error(event.code === 1008
      ? "Your session or request was rejected. Sign in again and retry."
      : "Lost connection to the backend. Please try again."));
  });
}
