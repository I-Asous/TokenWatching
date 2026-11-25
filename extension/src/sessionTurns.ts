// Keeps the home view's results for this browser session, so closing and reopening the side panel loses nothing.
// chrome.storage.session is cleared when the browser closes and is only readable by the extension's own pages
const KEY = "homeTurns";

export async function loadSessionTurns<T>(userId: string): Promise<T[]> {
  try {
    const saved = await chrome.storage.session.get(KEY);
    const value = saved[KEY] as { userId?: string; turns?: unknown } | undefined;
    return value?.userId === userId && Array.isArray(value.turns) ? value.turns as T[] : [];
  } catch {
    return [];
  }
}

export async function saveSessionTurns<T>(userId: string, turns: T[]): Promise<void> {
  try {
    await chrome.storage.session.set({ [KEY]: { userId, turns } });
  } catch {
    // too large or unavailable: the panel still works, it just won't restore this session
  }
}
