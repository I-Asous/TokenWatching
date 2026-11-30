// The extension's service worker: opens the side panel, runs the two keyboard commands, and cleans prompts for the
// in-page token chip (a content script can't hold the Clerk session, so the chip asks here)
import { createClerkClient } from '@clerk/chrome-extension/client';
import { runOrchestration } from './orchestrator';

const PUBLISHABLE_KEY = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY as string;
const API_BASE_URL = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');

// The toolbar icon opens the side panel instead of a popup
void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});

export type ChipCleanResult =
  | { ok: true; finalPrompt: string; wasOptimized: boolean; originalTokens: number | null; tokensSaved: number | null; percentSaved: number | null }
  | { ok: false; reason: 'signed-out' | 'unreachable' | 'failed'; message?: string };

async function sessionToken(): Promise<string | null> {
  try {
    const clerk = await createClerkClient({ publishableKey: PUBLISHABLE_KEY, background: true });
    return (await clerk.session?.getToken()) ?? null;
  } catch {
    return null;
  }
}

// The free cleanup only: no LLM call and no API key. The run is saved to History like any other
async function cleanForChip(prompt: string, target: string): Promise<ChipCleanResult> {
  const token = await sessionToken();
  if (!token) return { ok: false, reason: 'signed-out' };
  try {
    const result = await runOrchestration(API_BASE_URL, token, { prompt, target, optimizeFurther: false },
      () => {}, new AbortController().signal);
    if (result.error) return { ok: false, reason: 'failed', message: result.error };
    return { ok: true, finalPrompt: result.finalPrompt, wasOptimized: result.wasOptimized,
      originalTokens: result.auditResult?.token_count ?? null, tokensSaved: result.tokensSaved ?? null,
      percentSaved: result.percentSaved ?? null };
  } catch (error) {
    const message = error instanceof Error ? error.message : '';
    const unreachable = error instanceof TypeError || /websocket|failed to fetch|connection/i.test(message);
    return { ok: false, reason: unreachable ? 'unreachable' : 'failed', message };
  }
}

// ⌥⇧O opens the panel; ⌥⇧K cleans the draft in the active chat tab with no UI
chrome.commands.onCommand.addListener((command, tab) => {
  if (command === 'open-panel') {
    // must run synchronously inside the shortcut's user gesture
    if (tab?.windowId !== undefined) void chrome.sidePanel.open({ windowId: tab.windowId }).catch(() => {});
    else if (tab?.id !== undefined) void chrome.sidePanel.open({ tabId: tab.id }).catch(() => {});
  } else if (command === 'clean-draft') {
    void (async () => {
      const id = tab?.id ?? (await chrome.tabs.query({ active: true, lastFocusedWindow: true }))[0]?.id;
      if (id !== undefined) await chrome.tabs.sendMessage(id, { action: 'clean_now' });
    })().catch(() => {});
  }
});

chrome.runtime.onMessage.addListener((message: { action?: string; prompt?: string; target?: string }, sender, sendResponse) => {
  if (message?.action === 'chip_clean' && typeof message.prompt === 'string' && typeof message.target === 'string') {
    void cleanForChip(message.prompt, message.target).then(sendResponse);
    return true;
  }
  if (message?.action === 'open_panel' && sender.tab?.windowId !== undefined) {
    chrome.sidePanel.open({ windowId: sender.tab.windowId })
      .then(() => sendResponse({ opened: true }))
      .catch(() => sendResponse({ opened: false }));
    return true;
  }
  return undefined;
});
