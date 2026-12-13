import type { PromptActivity } from "./types";

const snapshots = new Map<string, PromptActivity[]>();
const cacheKey = (userId: string) => `promptHistory:v1:${userId}`;

export function peekActivityHistory(userId: string): PromptActivity[] | null {
  return snapshots.get(userId) ?? null;
}

export async function loadActivityHistory(userId: string): Promise<PromptActivity[] | null> {
  const current = peekActivityHistory(userId);
  if (current !== null) return current;
  try {
    const key = cacheKey(userId);
    const stored = await chrome.storage.session?.get(key);
    const latest = peekActivityHistory(userId);
    if (latest !== null) return latest;
    const cached = stored?.[key];
    if (!Array.isArray(cached)) return null;
    const records = cached.filter((record) => record && typeof record.org_prompt_id === "number"
      && (record.user_id === undefined || record.user_id === userId)) as PromptActivity[];
    snapshots.set(userId, records);
    return records;
  } catch {
    return null;
  }
}

export function cacheActivityHistory(userId: string, records: PromptActivity[]): void {
  snapshots.set(userId, records);
  void persistActivityHistory(userId, records);
}

async function persistActivityHistory(userId: string, records: PromptActivity[]): Promise<void> {
  const session = globalThis.chrome?.storage?.session;
  if (!session) return;
  const key = cacheKey(userId);
  try {
    await session.set({ [key]: records });
  } catch {
    // If the snapshot exceeds storage capacity, avoid restoring an older copy on the next panel open.
    if (peekActivityHistory(userId) === records) await session.remove(key).catch(() => {});
  }
}

export async function removeCachedActivityPrompts(userId: string, promptIds: ReadonlySet<number>): Promise<void> {
  if (promptIds.size === 0) return;
  await loadActivityHistory(userId);
  const current = peekActivityHistory(userId);
  if (current?.some((record) => promptIds.has(record.org_prompt_id))) {
    cacheActivityHistory(userId, current.filter((record) => !promptIds.has(record.org_prompt_id)));
  }
}
