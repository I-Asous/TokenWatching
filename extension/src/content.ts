import { getPromptTarget, readPromptText, replacePromptText } from "./promptCapture";
import { loadPreferences } from "./settings";
import { mountChip, type Chip } from "./chip";
import { readSelectedModel } from "./modelDetect";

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
    void (chip ?? ensureChip(true))?.clean();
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
  if (target) sendResponse({ promptText: readPromptText(document, target), target, pageUrl: window.location.href,
    model: readSelectedModel(document, target) });
});

// ---- the token chip, and the live draft for the side panel ----
const pageTarget = getPromptTarget(window.location.href);
let chip: Chip | null = null;

// force: ⌥⇧K works even with the chip hidden in settings, so the chip is created just to clean
function ensureChip(force = false): Chip | null {
  if (!pageTarget) return null;
  if (!chip && force) chip = mountChip(pageTarget);
  return chip;
}

// Only on a real page (a stripped-down test document has no events or storage)
if (pageTarget && typeof document.addEventListener === "function" && chrome.storage?.onChanged) {
  void loadPreferences().then((preferences) => { if (preferences.showTokenChip) chip = mountChip(pageTarget); }).catch(() => {});
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local" || !("showTokenChip" in changes)) return;
    if (changes.showTokenChip?.newValue === false) { chip?.destroy(); chip = null; }
    else if (!chip) chip = mountChip(pageTarget);
  });

  // The side panel follows what's typed here, and the model picked, so it opens on the same draft without "pull
  // from chat". Picking a model is clicks, not typing, so a click checks again too
  let lastSent = "";
  let lastModel: string | null = null;
  let draftTimer: ReturnType<typeof setTimeout> | undefined;
  const sendDraft = () => {
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => {
      if (document.visibilityState !== "visible") return;
      const promptText = readPromptText(document, pageTarget);
      const model = readSelectedModel(document, pageTarget);
      if (promptText === lastSent && model === lastModel) return;
      lastSent = promptText;
      lastModel = model;
      // nobody listening (panel closed) is fine
      void chrome.runtime.sendMessage({ action: "draft_changed", target: pageTarget, promptText, model }).catch(() => {});
    }, 400);
  };
  document.addEventListener("input", sendDraft, true);
  document.addEventListener("click", sendDraft, true);
}
