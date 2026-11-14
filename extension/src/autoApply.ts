import { getPromptTarget, type CapturedPrompt } from "./promptCapture";
import { loadPreferences } from "./settings";

export type PromptSource = CapturedPrompt & { tabId: number };
type OptimizedResult = { wasOptimized: boolean; finalPrompt: string; error?: string | null; needsClarification?: boolean };

export async function prepareAutoApply(target: string): Promise<PromptSource | null> {
  try {
    if (!(await loadPreferences()).autoApplyOptimizedPrompt) return null;
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id || getPromptTarget(tab.url ?? "") !== target) return null;
    const capture = await chrome.tabs.sendMessage(tab.id, { action: "get_prompt_text" }) as CapturedPrompt | undefined;
    if (!capture || capture.target !== target || typeof capture.promptText !== "string"
      || typeof capture.pageUrl !== "string" || getPromptTarget(capture.pageUrl) !== target) return null;
    return { ...capture, tabId: tab.id };
  } catch {
    return null;
  }
}

export async function autoApplyResult(source: PromptSource | null, result: OptimizedResult, target: string) {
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
