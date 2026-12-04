export type UserPreferences = {
  validatorPassScore: number | null;
  maxOptimizationAttempts: number;
  autoApplyOptimizedPrompt: boolean;
  // the token chip on ChatGPT and Claude's own chat box
  showTokenChip: boolean;
};

export const DEFAULT_PREFERENCES: UserPreferences = {
  validatorPassScore: null,
  maxOptimizationAttempts: 2,
  autoApplyOptimizedPrompt: false,
  showTokenChip: true,
};

// Rewrite strictness as words. Each word stands for a validator pass score; "auto" lets the prompt type decide
export type Strictness = "auto" | "lenient" | "standard" | "strict";
export const STRICTNESS_SCORES: Record<Strictness, number | null> = { auto: null, lenient: 5, standard: 6, strict: 8 };

// The word for a saved score, choosing the nearest one for scores saved before the words existed
export function strictnessFor(score: number | null): Strictness {
  if (score === null) return "auto";
  if (score <= 5) return "lenient";
  if (score <= 7) return "standard";
  return "strict";
}

export function normalizePreferences(saved: Record<string, unknown>): UserPreferences {
  const score = saved.validatorPassScore;
  const attempts = saved.maxOptimizationAttempts;
  return {
    validatorPassScore: typeof score === "number" && score >= 1 && score <= 10 ? score : null,
    maxOptimizationAttempts: typeof attempts === "number" && attempts >= 1 && attempts <= 5
      ? attempts
      : DEFAULT_PREFERENCES.maxOptimizationAttempts,
    autoApplyOptimizedPrompt: saved.autoApplyOptimizedPrompt === true,
    showTokenChip: saved.showTokenChip !== false,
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

const CLEAN_INTRO_STORAGE = "skipCleanIntro";

export async function loadSkipCleanIntro(): Promise<boolean> {
  const saved = await chrome.storage.local.get(CLEAN_INTRO_STORAGE);
  return saved[CLEAN_INTRO_STORAGE] === true;
}

export async function saveSkipCleanIntro(): Promise<void> {
  await chrome.storage.local.set({ [CLEAN_INTRO_STORAGE]: true });
}
