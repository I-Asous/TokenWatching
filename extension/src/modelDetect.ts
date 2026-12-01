import type { PromptTarget } from "./promptCapture";

// The model picked in the site's model menu, read off the button that opens it. Both sites change their markup, so
// each selector is only a hint: the label must still read as a model name (modelFromLabel), and when nothing does the
// model is null and everything counts and prices by the site alone, as before
const PICKER_SELECTORS: Record<PromptTarget, string[]> = {
  claude: ['[data-testid="model-selector-dropdown"]', 'button[aria-label*="model" i]', 'button[aria-haspopup="menu"]'],
  chatgpt: ['[data-testid="model-switcher-dropdown-button"]', 'button[aria-label*="model" i]', 'button[aria-haspopup="menu"]'],
};

// "Opus 5.5", "Claude Sonnet 5", "Haiku 4.5" -> claude-opus-5-5, claude-sonnet-5, claude-haiku-4-5
const CLAUDE_LABEL = /\b(opus|sonnet|haiku|fable|mythos)\s+(\d+(?:\.\d+)?)\b/i;
// "GPT-5", "ChatGPT 5.1 Thinking", "GPT-4o mini" -> gpt-5, gpt-5.1, gpt-4o-mini. "Auto" or a plain "ChatGPT" says
// nothing about the model, so it's null
const CHATGPT_LABEL = /GPT[-\s]?(\d+(?:\.\d+)?o?)(?:[-\s]+(mini|nano|pro))?\b/i;

export function modelFromLabel(label: string, target: PromptTarget): string | null {
  if (target === "claude") {
    const [, family, version] = CLAUDE_LABEL.exec(label) ?? [];
    return family && version ? `claude-${family.toLowerCase()}-${version.replace(".", "-")}` : null;
  }
  const [, version, size] = CHATGPT_LABEL.exec(label) ?? [];
  return version ? `gpt-${version.toLowerCase()}${size ? `-${size.toLowerCase()}` : ""}` : null;
}

function labelOf(element: Element): string {
  return [element.textContent, element.getAttribute("aria-label")].filter(Boolean).join(" ").replace(/\s+/g, " ").trim();
}

export function readSelectedModel(doc: Document, target: PromptTarget): string | null {
  for (const selector of PICKER_SELECTORS[target]) {
    for (const element of doc.querySelectorAll(selector)) {
      if (element.closest('[hidden], [inert], [aria-hidden="true"]')) continue;
      const model = modelFromLabel(labelOf(element), target);
      if (model) return model;
    }
  }
  return null;
}

// The short name shown next to the token count: claude-opus-5-5 -> "Opus 5.5", gpt-4o-mini -> "GPT-4o mini"
export function modelName(model: string): string {
  const [, family, major, minor] = /^claude-([a-z]+)-(\d+)(?:-(\d+))?$/.exec(model) ?? [];
  if (family && major) return `${family.charAt(0).toUpperCase()}${family.slice(1)} ${major}${minor ? `.${minor}` : ""}`;
  const [, version, size] = /^gpt-([\w.]+?)(?:-(mini|nano|pro))?$/.exec(model) ?? [];
  if (version) return `GPT-${version}${size ? ` ${size}` : ""}`;
  return model;
}
