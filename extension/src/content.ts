import { getPromptTarget, readPromptText, replacePromptText } from "./promptCapture";
import { loadPreferences } from "./settings";

type PromptRequest = { action?: string; target?: string; pageUrl?: string; promptText?: string; expectedPromptText?: string };

chrome.runtime.onMessage.addListener((request: PromptRequest, _sender, sendResponse) => {
  if (!request) return;
  if (request.action === "set_prompt_text") {
    // Re-check the opt-in here as well, including if it was turned off during optimization.
    void loadPreferences().then((preferences) => {
      const target = getPromptTarget(window.location.href);
      if (!preferences.autoApplyOptimizedPrompt) {
        sendResponse({ applied: false, reason: "permission-disabled" });
      } else if (!target || target !== request.target || window.location.href !== request.pageUrl) {
        sendResponse({ applied: false, reason: "page-changed" });
      } else if (typeof request.promptText !== "string" || !request.promptText.trim()
        || typeof request.expectedPromptText !== "string") {
        sendResponse({ applied: false, reason: "invalid-request" });
      } else {
        sendResponse(replacePromptText(document, target, request.promptText, request.expectedPromptText));
      }
    }).catch(() => sendResponse({ applied: false, reason: "update-failed" }));
    return true;
  }
  // Keep the old action working while existing popup/content-script versions reload.
  if (request.action !== "get_prompt_text" && request.action !== "get_chatgpt_text") return;
  const target = getPromptTarget(window.location.href);
  if (target) sendResponse({ promptText: readPromptText(document, target), target, pageUrl: window.location.href });
});
