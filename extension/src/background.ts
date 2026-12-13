// The extension's service worker: opens the side panel, runs the two keyboard commands, and cleans prompts for the
// in-page token chip (a content script can't hold the Clerk session, so the chip asks here)
import { createClerkClient } from '@clerk/chrome-extension/client';
import { runOrchestration } from './orchestrator';
import { markCleanPrompt } from './cleanHistory';

const PUBLISHABLE_KEY = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY as string;
const API_BASE_URL = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');

// The toolbar icon opens the side panel instead of a popup
void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});

export type ChipCleanResult =
  | { ok: true; finalPrompt: string; wasOptimized: boolean; originalTokens: number | null; tokensSaved: number | null; percentSaved: number | null }
  | { ok: false; reason: 'signed-out' | 'unreachable' | 'failed'; message?: string };

async function activeSession(): Promise<{ token: string; userId: string } | null> {
  try {
    const clerk = await createClerkClient({ publishableKey: PUBLISHABLE_KEY, background: true });
    const session = clerk.session;
    const token = await session?.getToken();
    return session && token ? { token, userId: session.user.id } : null;
  } catch {
    return null;
  }
}

// The free cleanup only: no LLM call and no API key. The run is saved to History like any other
async function cleanForChip(prompt: string, target: string, model: string | null): Promise<ChipCleanResult> {
  const session = await activeSession();
  if (!session) return { ok: false, reason: 'signed-out' };
  try {
    const result = await runOrchestration(API_BASE_URL, session.token, { prompt, target, model, optimizeFurther: false },
      () => {}, new AbortController().signal, {
        onSaved: () => { void chrome.runtime.sendMessage({ action: 'prompt-history-updated' }).catch(() => {}); },
      });
    if (result.error) return { ok: false, reason: 'failed', message: result.error };
    await markCleanPrompt(session.userId, result.prompt_id).catch(() => {});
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
  if (command === 'open-panel' && tab?.windowId !== undefined) {
    // must run synchronously inside the shortcut's user gesture
    void chrome.sidePanel.open({ windowId: tab.windowId }).catch(() => {});
  } else if (command === 'clean-draft' && tab?.id !== undefined) {
    void chrome.tabs.sendMessage(tab.id, { action: 'clean_now' }).catch(() => {});
  }
});

chrome.runtime.onMessage.addListener((message: { action?: string; prompt?: string; target?: string; model?: string | null }, sender, sendResponse) => {
  if (message?.action === 'chip_clean' && typeof message.prompt === 'string' && typeof message.target === 'string') {
    void cleanForChip(message.prompt, message.target, typeof message.model === 'string' ? message.model : null).then(sendResponse);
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
