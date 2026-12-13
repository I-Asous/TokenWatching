export const cleanHistoryPrefix = (userId: string) => `cleanHistory:v1:${userId}:`;

export async function markCleanPrompt(userId: string | null | undefined, promptId: number | undefined): Promise<void> {
  if (!userId || typeof promptId !== "number") return;
  await chrome.storage.local.set({ [`${cleanHistoryPrefix(userId)}${promptId}`]: true });
}

export async function loadCleanPromptIds(userId: string, promptIds: readonly number[]): Promise<Set<number>> {
  if (promptIds.length === 0) return new Set();
  const prefix = cleanHistoryPrefix(userId);
  const flags = await chrome.storage.local.get(promptIds.map((id) => `${prefix}${id}`));
  return new Set(promptIds.filter((id) => flags[`${prefix}${id}`] === true));
}

export async function removeCleanPromptIds(userId: string, promptIds: ReadonlySet<number>): Promise<void> {
  if (promptIds.size === 0) return;
  const prefix = cleanHistoryPrefix(userId);
  await chrome.storage.local.remove([...promptIds].map((id) => `${prefix}${id}`));
}
