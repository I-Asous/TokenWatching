import { getPromptTarget, type CapturedPrompt, type PromptTarget } from "./promptCapture";
import { loadPreferences } from "./settings";

export type PromptSource = CapturedPrompt & { tabId: number };
type OptimizedResult = { wasOptimized: boolean; finalPrompt: string; error?: string | null; needsClarification?: boolean };

// What reading the active tab's chat box found:
// pulled: the draft, edges trimmed. empty: the chat box has no text.
// unsupported: the active tab isn't ChatGPT or Claude.
// unreachable: it is, but the content script didn't answer (the page was open before the extension loaded, so it
// needs a refresh) or the answer was for another site
export type ChatDraft =
  | { status: "pulled"; target: PromptTarget; promptText: string; model: string | null }
  | { status: "empty"; target: PromptTarget; model: string | null }
  | { status: "unsupported" }
  | { status: "unreachable"; target: PromptTarget };

// Reads whatever the person has typed in the active ChatGPT or Claude tab. Unlike prepareAutoApply it doesn't
// depend on the auto-fill setting: reading the draft into the popup never changes the page
export async function pullChatDraft(): Promise<ChatDraft> {
  let target: PromptTarget | null = null;
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    target = getPromptTarget(tab?.url ?? "");
    if (!tab?.id || !target) return { status: "unsupported" };
    const capture = await chrome.tabs.sendMessage(tab.id, { action: "get_prompt_text" }) as CapturedPrompt | undefined;
    if (!capture || capture.target !== target || typeof capture.promptText !== "string") {
      return { status: "unreachable", target };
    }
    const promptText = capture.promptText.trim();
    const model = typeof capture.model === "string" ? capture.model : null;
    return promptText ? { status: "pulled", target, promptText, model } : { status: "empty", target, model };
  } catch {
    return target ? { status: "unreachable", target } : { status: "unsupported" };
  }
}

export async function prepareAutoApply(target: string | null): Promise<PromptSource | null> {
  try {
    if (!(await loadPreferences()).autoApplyOptimizedPrompt) return null;
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!target || !tab?.id || getPromptTarget(tab.url ?? "") !== target) return null;
    const capture = await chrome.tabs.sendMessage(tab.id, { action: "get_prompt_text" }) as CapturedPrompt | undefined;
    if (!capture || capture.target !== target || typeof capture.promptText !== "string"
      || typeof capture.pageUrl !== "string" || getPromptTarget(capture.pageUrl) !== target) return null;
    return { ...capture, tabId: tab.id };
  } catch {
    return null;
  }
}

export async function autoApplyResult(source: PromptSource | null, result: OptimizedResult, target: string | null) {
  const unchanged = (message: string | null = null) => ({ source, message });
  if (!result.wasOptimized || result.error || result.needsClarification || !result.finalPrompt.trim()) return unchanged();
  try {
    if (!(await loadPreferences()).autoApplyOptimizedPrompt) return unchanged();
    if (!source || source.target !== target) return unchanged("Automatic fill skipped: no matching chat input was captured.");
    const response = await chrome.tabs.sendMessage(source.tabId, {
      action: "set_prompt_text", target: source.target, pageUrl: source.pageUrl,
      promptText: result.finalPrompt, expectedPromptText: source.promptText,
    }) as { applied?: boolean; reason?: string; promptText?: string } | undefined;
    if (response?.applied) return {
      source: { ...source, promptText: response.promptText ?? result.finalPrompt },
      message: `Optimized prompt added to ${target === "claude" ? "Claude" : "ChatGPT"}. Ready for you to review and send.`,
    };
    if (response?.reason === "permission-disabled") return unchanged();
    if (response?.reason === "draft-changed" || response?.reason === "page-changed") {
      return unchanged("Automatic fill skipped because the chat or draft changed. Your result is ready to copy.");
    }
    return unchanged("Could not fill the chat input. Your optimized result is ready to copy.");
  } catch {
    return unchanged("Could not reach the chat input. Refresh the chat page and copy your optimized result.");
  }
}

// Puts text into the active ChatGPT or Claude chat box because the person pressed Insert (or I). Unlike the
// automatic fill this needs no setting: it's their click. Resolves to a message to show, or null when it worked
export async function insertIntoChat(target: string | null, text: string): Promise<string | null> {
  const site = target === "claude" ? "Claude" : target ? "ChatGPT" : "ChatGPT or Claude";
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const tabTarget = getPromptTarget(tab?.url ?? "");
    if (!tab?.id || !tabTarget || (target && tabTarget !== target)) return `Open the ${site} tab to insert this prompt.`;
    const response = await chrome.tabs.sendMessage(tab.id, { action: "insert_prompt_text", target: tabTarget, promptText: text }) as
      { applied?: boolean } | undefined;
    return response?.applied ? null : `Couldn't fill the ${site} chat box. Copy the prompt instead.`;
  } catch {
    return `Couldn't reach the ${site} chat box. Refresh the page and try again.`;
  }
}
