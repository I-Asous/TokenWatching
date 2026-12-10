export type DetailsValidation = {
  validation_id: number;
  score: number;
  passed: boolean;
  reasoning: string;
  react_trace: string;
};

export type DetailsAttempt = {
  optimized_prompt_id: number;
  llm_call_id: number | null;
  txt_prompt: string;
  tokens: number;
  tokens_saved: number;
  percent_saved: number;
  unchanged: boolean;
  changes: string[];
  preserved_constraints: string[];
  created_at: string;
  is_final: boolean;
  validation: DetailsValidation | null;
};

export type DetailsCall = {
  call_id: number;
  agent: string;
  model: string;
  input_tokens: number | null;
  output_tokens: number | null;
  cache_read_tokens: number | null;
  cache_write_tokens: number | null;
  cost: number | null;
  latency_ms: number | null;
  succeeded: boolean;
  error_message: string | null;
  created_at: string;
};

export type DetailsQuestion = {
  question_id: number;
  question: string;
  answer: string | null;
  asked_at: string;
  answered_at: string | null;
};

export type DetailsAudit = {
  audit_id: number;
  token_count: number;
  estimated_cost: number;
  severity: string;
  issues: { issue_id: number; issue_type: string }[];
};

export type DetailsVagueness = {
  vagueness_id: number;
  level: string;
  score: number;
  signals: { signal_id: number; kind: string; phrase: string; points: number; question: string }[];
};

export type DetailsRun = {
  run_id: number;
  status: string;
  final_optimized_prompt_id: number | null;
  error_stage: string | null;
  error_message: string | null;
  reply: string | null;
  ai_pass: boolean | null;
  optimizer_skipped: string | null;
  started_at: string;
  finished_at: string | null;
  questions: DetailsQuestion[];
  audit: DetailsAudit | null;
  attempts: DetailsAttempt[];
  llm_calls: DetailsCall[];
  vagueness: DetailsVagueness | null;
};

export type DetailsContext = {
  context_id: number;
  type: string;
  metadata: Record<string, unknown> | null;
  file_link: string | null;
  context_tokens: number | null;
};

export type PromptDetails = {
  prompt_id: number;
  txt_prompt: string;
  target: string | null;
  inputted_at: string;
  prompt_types: string[];
  context: DetailsContext[];
  runs: DetailsRun[];
};

const cache = new Map<number, PromptDetails>();
window.addEventListener("prompt-history-updated", () => cache.clear());

export async function loadPromptDetails(api: (path: string) => Promise<PromptDetails>, promptId: number): Promise<PromptDetails> {
  const saved = cache.get(promptId);
  if (saved) return saved;
  const details = await api(`/prompts/${promptId}/details`);
  cache.set(promptId, details);
  return details;
}
