import type { PromptActivity } from "./types";

type Redactions = Record<string, string>;

const storageKey = (promptId: number) => `redactions:${promptId}`;

export async function saveRedactions(promptId: number, redactions: Redactions): Promise<void> {
  if (!Object.keys(redactions).length) return;
  const key = storageKey(promptId);
  const saved = (await chrome.storage.local.get(key))[key] as Redactions | undefined;
  await chrome.storage.local.set({ [key]: { ...saved, ...redactions } });
}

function restore(text: string, redactions: Redactions): string {
  return text.replace(/\[[A-Z_]+_\d+\]/g, (placeholder) => redactions[placeholder] ?? placeholder);
}

export async function restoreRecords(records: PromptActivity[]): Promise<PromptActivity[]> {
  const saved = await chrome.storage.local.get(records.map((record) => storageKey(record.org_prompt_id)));
  return records.map((record) => {
    const redactions = saved[storageKey(record.org_prompt_id)] as Redactions | undefined;
    if (!redactions) return record;
    return { ...record, org_prompt_txt: restore(record.org_prompt_txt, redactions),
      optimized_prompt_txt: record.optimized_prompt_txt && restore(record.optimized_prompt_txt, redactions) };
  });
}
