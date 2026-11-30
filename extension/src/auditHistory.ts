import { isAuditResponse, type AuditRequest, type AuditResponse } from "./audit";

export type SavedAudit = AuditRequest & {
  id: string;
  ownerId: string;
  createdAt: string;
  result: AuditResponse;
};

export const MAX_SAVED_AUDITS = 100;
const pendingWrites = new Map<string, Promise<void>>();

function queueWrite<T>(key: string, write: () => Promise<T>): Promise<T> {
  const operation = (pendingWrites.get(key) ?? Promise.resolve()).then(write);
  const settled = operation.then(() => {}, () => {});
  pendingWrites.set(key, settled);
  void settled.then(() => {
    if (pendingWrites.get(key) === settled) pendingWrites.delete(key);
  });
  return operation;
}

export function auditHistoryStorageKey(userId: string): string {
  if (!userId.trim()) throw new Error("Sign in to save audit history.");
  return `auditHistory:${userId}`;
}

function isSavedAudit(value: unknown): value is SavedAudit {
  if (!value || typeof value !== "object") return false;
  const record = value as Partial<SavedAudit>;
  return typeof record.id === "string" && Boolean(record.id)
    && typeof record.ownerId === "string"
    && typeof record.createdAt === "string" && Number.isFinite(Date.parse(record.createdAt))
    && typeof record.prompt === "string" && Boolean(record.prompt.trim())
    && (record.target === "chatgpt" || record.target === "claude")
    && isAuditResponse(record.result);
}

export async function loadAuditHistory(userId: string): Promise<SavedAudit[]> {
  const key = auditHistoryStorageKey(userId);
  const stored = (await chrome.storage.local.get(key))[key] as unknown;
  if (!Array.isArray(stored)) return [];
  return stored.filter(isSavedAudit).filter((record) => record.ownerId === userId)
    .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt))
    .slice(0, MAX_SAVED_AUDITS);
}

export async function saveAuditHistory(userId: string, request: AuditRequest, result: AuditResponse): Promise<SavedAudit> {
  const key = auditHistoryStorageKey(userId);
  if (!isAuditResponse(result)) throw new Error("Only completed audits can be saved.");
  return queueWrite(key, async () => {
    const record: SavedAudit = { ...request, result, ownerId: userId, id: crypto.randomUUID(), createdAt: new Date().toISOString() };
    const records = await loadAuditHistory(userId);
    await chrome.storage.local.set({ [key]: [record, ...records].slice(0, MAX_SAVED_AUDITS) });
    return record;
  });
}

export async function clearAuditHistory(userId: string): Promise<void> {
  const key = auditHistoryStorageKey(userId);
  await queueWrite(key, () => chrome.storage.local.remove(key));
}

export async function removeAuditHistory(userId: string, auditIds: readonly string[]): Promise<string[]> {
  const selected = new Set(auditIds);
  if (selected.size === 0) return [];
  const key = auditHistoryStorageKey(userId);
  return queueWrite(key, async () => {
    const stored = (await chrome.storage.local.get(key))[key] as unknown;
    if (!Array.isArray(stored)) return [];

    const removed = new Set<string>();
    const remaining = stored.filter((record) => {
      if (isSavedAudit(record) && record.ownerId === userId && selected.has(record.id)) {
        removed.add(record.id);
        return false;
      }
      return true;
    });
    if (removed.size === 0) return [];
    await chrome.storage.local.set({ [key]: remaining });
    return [...removed];
  });
}
