import { getPromptTarget, readPromptText, replacePromptText, type PromptTarget } from "./promptCapture";
import { loadPreferences } from "./settings";
import { mountChip, type Chip } from "./chip";

type PromptRequest = { action?: string; target?: string; pageUrl?: string; promptText?: string; expectedPromptText?: string };

chrome.runtime.onMessage.addListener((request: PromptRequest, _sender, sendResponse) => {
  if (!request) return;
  // Insert into chat: the person pressed Insert (or I) in the panel, so no auto-fill setting is involved. Whatever is
  // in the chat box is replaced; the chat's own undo brings it back
  if (request.action === "insert_prompt_text") {
    const target = getPromptTarget(window.location.href);
    if (!target || target !== request.target || typeof request.promptText !== "string" || !request.promptText.trim()) {
      sendResponse({ applied: false, reason: "page-changed" });
    } else {
      sendResponse(replacePromptText(document, target, request.promptText, readPromptText(document, target)));
    }
    return;
  }
  // ⌥⇧K: clean the draft in place, the same as the chip's Clean button
  if (request.action === "clean_now") {
    if (pageTarget) {
      chip ??= mountChip(pageTarget, false);
      void chip.clean();
    }
    return;
  }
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

// ---- the token chip, and the live draft for the side panel ----
const pageTarget = getPromptTarget(window.location.href);
let chip: Chip | null = null;

// Only on a real page (a stripped-down test document has no events or storage)
if (pageTarget && typeof document.addEventListener === "function" && chrome.storage?.onChanged) {
  function setTokenChipVisible(target: PromptTarget, visible: boolean) {
    if (!visible) {
      chip?.destroy();
      chip = null;
    } else {
      chip ??= mountChip(target);
      chip.setVisible(true);
    }
  }

  let tokenChipSettingChanged = false;
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local" || !("showTokenChip" in changes)) return;
    tokenChipSettingChanged = true;
    setTokenChipVisible(pageTarget, changes.showTokenChip?.newValue !== false);
  });
  void loadPreferences().then((preferences) => {
    if (!tokenChipSettingChanged) setTokenChipVisible(pageTarget, preferences.showTokenChip);
  }).catch(() => {});

  // The side panel follows what's typed here, so it opens on the same draft without "pull from chat"
  let lastSent = "";
  let draftTimer: ReturnType<typeof setTimeout> | undefined;
  document.addEventListener("input", () => {
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => {
      if (document.visibilityState !== "visible") return;
      const promptText = readPromptText(document, pageTarget);
      if (promptText === lastSent) return;
      lastSent = promptText;
      // nobody listening (panel closed) is fine
      void chrome.runtime.sendMessage({ action: "draft_changed", target: pageTarget, promptText }).catch(() => {});
    }, 400);
  }, true);
}
