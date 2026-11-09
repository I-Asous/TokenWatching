import type { PromptTarget } from "./promptCapture";

export type UserPreferences = {
  validatorPassScore: number | null;
  maxOptimizationAttempts: number;
  autoApplyOptimizedPrompt: boolean;
  inputTokenPrices: Record<PromptTarget, number | null>;
};

export const DEFAULT_PREFERENCES: UserPreferences = {
  validatorPassScore: null,
  maxOptimizationAttempts: 2,
  autoApplyOptimizedPrompt: false,
  inputTokenPrices: { chatgpt: null, claude: null },
};

export function normalizePreferences(saved: Record<string, unknown>): UserPreferences {
  const score = saved.validatorPassScore;
  const attempts = saved.maxOptimizationAttempts;
  const prices = saved.inputTokenPrices && typeof saved.inputTokenPrices === "object"
    ? saved.inputTokenPrices as Record<string, unknown> : {};
  const price = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
  return {
    validatorPassScore: typeof score === "number" && score >= 1 && score <= 10 ? score : null,
    maxOptimizationAttempts: typeof attempts === "number" && attempts >= 1 && attempts <= 5
      ? attempts
      : DEFAULT_PREFERENCES.maxOptimizationAttempts,
    autoApplyOptimizedPrompt: saved.autoApplyOptimizedPrompt === true,
    inputTokenPrices: { chatgpt: price(prices.chatgpt), claude: price(prices.claude) },
  };
}

export async function loadPreferences(): Promise<UserPreferences> {
  return normalizePreferences(await chrome.storage.local.get(DEFAULT_PREFERENCES));
}

export async function savePreferences(preferences: UserPreferences): Promise<void> {
  await chrome.storage.local.set(normalizePreferences(preferences));
}
