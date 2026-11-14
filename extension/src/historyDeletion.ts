export type HistoryDeleteTarget =
  | { kind: "prompt"; id: string; promptId: number }
  | { kind: "audit"; id: string; auditId: string };

type HistoryApi = (path: string, init?: RequestInit) => Promise<unknown>;
type RemoveAudits = (ids: readonly string[]) => Promise<readonly string[]>;

export async function deleteSelectedHistory(
  targets: readonly HistoryDeleteTarget[],
  api: HistoryApi,
  removeAudits: RemoveAudits,
): Promise<{ deletedIds: string[]; failedIds: string[] }> {
  const prompts = new Map<number, Set<string>>();
  const audits = new Map<string, Set<string>>();
  for (const target of targets) {
    if (target.kind === "prompt") {
      const ids = prompts.get(target.promptId) ?? new Set<string>();
      ids.add(target.id);
      prompts.set(target.promptId, ids);
    } else {
      const ids = audits.get(target.auditId) ?? new Set<string>();
      ids.add(target.id);
      audits.set(target.auditId, ids);
    }
  }

  const deleted = new Set<string>();
  const failed = new Set<string>();
  const requests: Promise<void>[] = [];
  for (const [promptId, ids] of prompts) {
    requests.push((async () => {
      try {
        await api(`/prompts/${promptId}`, { method: "DELETE" });
        ids.forEach((id) => deleted.add(id));
      } catch {
        ids.forEach((id) => failed.add(id));
      }
    })());
  }
  if (audits.size > 0) {
    const ids = [...audits.values()].flatMap((group) => [...group]);
    requests.push((async () => {
      try {
        await removeAudits([...audits.keys()]);
        // A successful removal also confirms previously removed audits are absent.
        ids.forEach((id) => deleted.add(id));
      } catch {
        ids.forEach((id) => failed.add(id));
      }
    })());
  }
  await Promise.all(requests);

  const ids = [...new Set(targets.map((target) => target.id))];
  return {
    deletedIds: ids.filter((id) => deleted.has(id) && !failed.has(id)),
    failedIds: ids.filter((id) => failed.has(id)),
  };
}
