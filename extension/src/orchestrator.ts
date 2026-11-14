export type OrchestrationRequest = {
  prompt: string;
  target: string;
  optimizeFurther?: boolean;
  // The user's own Anthropic key, only sent with the AI pass.
  apiKey?: string;
  answers?: Array<{ question: string; answer: string }>;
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
  vagueness?: { level?: string; questions?: string[] };
};

export const STAGE_MESSAGES: Record<string, string> = {
  auditing: "Auditing your prompt",
  optimizing: "Optimizing prompt",
  validating: "Checking the meaning stayed the same",
};

export function optimizationMessage(result: OrchestrationResponse): string {
  if (result.error?.includes("authentication_error")) return "Your Anthropic API key was rejected. Check it in Settings.";
  if (result.error) return `Optimization failed: ${result.error}`;
  if (result.needsClarification) return "The optional rewrite needs more detail. Your current prompt was kept.";
  if (result.canOptimizeFurther) return "Free cleanup complete. An optional rewrite may make this clearer.";
  if (result.attempts?.some((attempt) => !attempt.passed)) return "No rewrite passed validation; original kept.";
  return "Original prompt kept; no further changes needed.";
}

export function keepsPreviousResult(result: OrchestrationResponse): boolean {
  return Boolean(result.error) || !result.wasOptimized;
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
