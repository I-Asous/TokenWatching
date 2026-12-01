export type PromptTarget = "chatgpt" | "claude";

export type CapturedPrompt = {
  promptText: string;
  target: PromptTarget;
  pageUrl: string;
  // the model picked in the site's model menu (modelDetect.ts); null when it couldn't be read. Missing from content
  // scripts loaded before it was added
  model?: string | null;
};

export function getPromptTarget(url: string): PromptTarget | null {
  try {
    const { protocol, hostname } = new URL(url);
    if (protocol !== "https:") return null;
    if (hostname === "claude.ai") return "claude";
    if (hostname === "chatgpt.com" || hostname === "chat.openai.com") return "chatgpt";
  } catch {
    // Browser-internal pages and unavailable URLs are not supported prompt sites.
  }
  return null;
}

export function findPromptBox(doc: Document, target: PromptTarget): HTMLElement | null {
  const selectors = target === "claude"
    ? ['.ProseMirror[contenteditable="true"]', '[contenteditable="true"][role="textbox"]',
      'textarea', '[contenteditable="true"][data-placeholder]']
    : ['#prompt-textarea', 'textarea', '[contenteditable="true"][role="textbox"]'];

  for (const selector of selectors) {
    for (const element of doc.querySelectorAll<HTMLElement>(selector)) {
      if (element.closest('[hidden], [inert], [aria-hidden="true"]')
        || element.matches('[disabled], [readonly]')) continue;
      const style = doc.defaultView?.getComputedStyle(element);
      if (style?.display === "none" || style?.visibility === "hidden") continue;
      return element;
    }
  }
  return null;
}

function editorText(element: HTMLElement): string {
  return element.tagName === "TEXTAREA" ? (element as HTMLTextAreaElement).value
    : element.innerText ?? element.textContent ?? "";
}

export function readPromptText(doc: Document, target: PromptTarget): string {
  const editor = findPromptBox(doc, target);
  return editor ? editorText(editor) : "";
}

export type ReplacePromptResult = {
  applied: boolean;
  reason?: "missing-editor" | "draft-changed" | "unsupported-editor";
  promptText?: string;
};

export function replacePromptText(doc: Document, target: PromptTarget, text: string, expectedText: string): ReplacePromptResult {
  const editor = findPromptBox(doc, target);
  if (!editor) return { applied: false, reason: "missing-editor" };
  if (editorText(editor) !== expectedText) return { applied: false, reason: "draft-changed" };

  if (editor.tagName === "TEXTAREA") {
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
    if (!setter) return { applied: false, reason: "unsupported-editor" };
    setter.call(editor, text);
    editor.dispatchEvent(new InputEvent("input", {
      bubbles: true, composed: true, inputType: "insertReplacementText", data: text,
    }));
  } else {
    // Use the browser's editing operation so rich-text editors update their model and undo history.
    if (typeof doc.execCommand !== "function") return { applied: false, reason: "unsupported-editor" };
    const selection = doc.getSelection();
    if (!selection) return { applied: false, reason: "unsupported-editor" };
    editor.focus();
    const range = doc.createRange();
    range.selectNodeContents(editor);
    selection.removeAllRanges();
    selection.addRange(range);
    if (!doc.execCommand("insertText", false, text)) return { applied: false, reason: "unsupported-editor" };
  }
  return { applied: true, promptText: editorText(editor) };
}
