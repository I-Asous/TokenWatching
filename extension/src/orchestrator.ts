import type { ContextCreate } from "./contextTypes";

// An answer to a clarifying question, sent back with the same prompt so the pipeline can work it in
export type ClarifyingAnswer = { question: string; answer: string };

export type OrchestrationRequest = {
  prompt: string;
  target: string;
  // every answer so far, sent with the original prompt (the backend adds them to it)
  answers?: ClarifyingAnswer[];
  optimizeFurther?: boolean;
  // USD per 1,000 input tokens set in Settings for this target, so the cost the backend saves matches PromptCost
  inputTokenRate?: number | null;
  // the user's own Anthropic key, only sent with optimizeFurther
  apiKey?: string;
  // files already uploaded for this prompt (context.ts), sent with every run of it: each run is saved on its own
  // and the pipeline is told their names, so "this" or "the file" isn't read as missing material
  context?: ContextCreate[];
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
  // Only an explicit server confirmation means the supplied answers were used.
  answersApplied?: boolean;
  questions?: string[];
  // Free ambiguity findings; optional for older saved responses.
  vagueness?: { level?: string; score?: number; questions?: string[] };
};

// Most questions answered for one prompt, the same as MAX_ANSWERED_QUESTIONS in agents/orchestrator.py: past it the
// person isn't asked again, so they can't be kept in a loop
export const MAX_ANSWERS = 4;
// Most answers one request may carry (OrchestrationRequest.answers in backend/schema/orchestration.py)
const MAX_SENT_ANSWERS = 10;

const sameQuestion = (question: string) => question.trim().toLowerCase();

// The questions to ask under a result: the AI rewrite's when it chose to ask, else the free ones for a vague prompt,
// minus any already answered
export function clarifyingQuestions(result: OrchestrationResponse, answered: ClarifyingAnswer[] = []): string[] {
  if (answered.length >= MAX_ANSWERS) return [];
  const questions = result.needsClarification ? result.questions ?? []
    : result.vagueness && result.vagueness.level !== "clear" ? result.vagueness.questions ?? [] : [];
  const done = new Set(answered.map((item) => sameQuestion(item.question)));
  return questions.filter((question) => question.trim() && !done.has(sameQuestion(question)));
}

// Every answer so far: blank ones dropped, a newer answer to the same question replacing the older one
export function mergeAnswers(previous: ClarifyingAnswer[], added: ClarifyingAnswer[]): ClarifyingAnswer[] {
  const merged = new Map<string, ClarifyingAnswer>();
  for (const item of [...previous, ...added]) {
    const question = item.question.trim();
    const answer = item.answer.trim();
    if (!question || !answer) continue;
    merged.delete(sameQuestion(question));
    merged.set(sameQuestion(question), { question, answer });
  }
  return [...merged.values()].slice(-MAX_SENT_ANSWERS);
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
  if (result.needsClarification) return "Answer the questions below to get a clearer prompt.";
  if (result.canOptimizeFurther) return "Free cleanup complete. An optional rewrite may make this clearer.";
  if (result.attempts?.some((attempt) => !attempt.passed)) return "No rewrite passed validation; original kept.";
  return "Original prompt kept; no further changes needed.";
}

// An optional rewrite replaces the previous result only when one was accepted and it differs from what the person
// already has: with no better rewrite, the backend falls back to the same free cleanup they were shown first
export function keepsPreviousResult(result: OrchestrationResponse, previousPrompt?: string | null): boolean {
  return Boolean(result.error) || !result.wasOptimized || result.finalPrompt === previousPrompt;
}

export function runOrchestration(
  apiBaseUrl: string,
  token: string,
  body: OrchestrationRequest,
  onStage: (stage: string) => void,
  signal: AbortSignal,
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
    const timer = setTimeout(() => finish(new Error("Optimization timed out. Please try again.")), 180_000);
    const abort = () => finish(new Error("Optimization cancelled."));

    function finish(error: Error | null, result?: OrchestrationResponse) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null;
      ws.close();
      if (error) reject(error);
      else resolve(result!);
    }

    signal.addEventListener("abort", abort, { once: true });
    ws.onopen = () => ws.send(JSON.stringify({ ...body, token }));
    ws.onmessage = (event) => {
      try {
        const message = JSON.parse(event.data);
        if (message?.stage === "done") {
          const result = message.result;
          if (!result || typeof result.finalPrompt !== "string" || typeof result.wasOptimized !== "boolean"
            || (result.attempts !== undefined && !Array.isArray(result.attempts))) {
            throw new Error("Invalid result");
          }
          finish(null, result as OrchestrationResponse);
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
