export type UserPreferences = {
  validatorPassScore: number | null;
  maxOptimizationAttempts: number;
  autoApplyOptimizedPrompt: boolean;
};

export const DEFAULT_PREFERENCES: UserPreferences = {
  validatorPassScore: null,
  maxOptimizationAttempts: 2,
  autoApplyOptimizedPrompt: false,
};

export function normalizePreferences(saved: Record<string, unknown>): UserPreferences {
  const score = saved.validatorPassScore;
  const attempts = saved.maxOptimizationAttempts;
  return {
    validatorPassScore: typeof score === "number" && score >= 1 && score <= 10 ? score : null,
    maxOptimizationAttempts: typeof attempts === "number" && attempts >= 1 && attempts <= 5
      ? attempts
      : DEFAULT_PREFERENCES.maxOptimizationAttempts,
    autoApplyOptimizedPrompt: saved.autoApplyOptimizedPrompt === true,
  };
}

export async function loadPreferences(): Promise<UserPreferences> {
  const saved = await chrome.storage.local.get(DEFAULT_PREFERENCES);
  return normalizePreferences(saved);
}

export async function savePreferences(preferences: UserPreferences): Promise<void> {
  await chrome.storage.local.set(normalizePreferences(preferences));
}

// The user's own Anthropic key, which pays for "Make it clearer". Kept only in this browser, never in our database
const API_KEY_STORAGE = "anthropicApiKey";

export async function loadApiKey(): Promise<string> {
  const saved = await chrome.storage.local.get(API_KEY_STORAGE);
  return typeof saved[API_KEY_STORAGE] === "string" ? saved[API_KEY_STORAGE] : "";
}

export async function saveApiKey(key: string): Promise<void> {
  await chrome.storage.local.set({ [API_KEY_STORAGE]: key });
}

export async function removeApiKey(): Promise<void> {
  await chrome.storage.local.remove(API_KEY_STORAGE);
}
