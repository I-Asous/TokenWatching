// The token chip on ChatGPT and Claude's own chat box (frames 13–14). It lives in a Shadow DOM so the site's styles
// can't reach it, sits just above the chat box's top-right corner so it never covers the site's own buttons, and
// shows a live token estimate with Clean (the free cleanup, in place, with Undo) and ✦ (opens the side panel)
import { findPromptBox, readPromptText, replacePromptText, type PromptTarget } from "./promptCapture";
import { estimateTokens, formatTokens } from "./tokenEstimate";

type CleanResult =
  | { ok: true; finalPrompt: string; wasOptimized: boolean; originalTokens: number | null; tokensSaved: number | null; percentSaved: number | null }
  | { ok: false; reason: "signed-out" | "unreachable" | "failed"; message?: string };

const UNDO_MS = 5000;
const VIEWPORT_MARGIN = 8;
const EDITOR_GAP = 6;

const STYLE = `
:host { all: initial; }
[hidden] { display: none !important; }
.wrap { position: fixed; z-index: 2147483000; display: flex; flex-direction: column; align-items: flex-end; gap: 6px;
  width: max-content; max-width: calc(100vw - 16px); font: 14px/1.35 "Helvetica Neue", Helvetica, Arial, sans-serif;
  -webkit-font-smoothing: antialiased; pointer-events: none; }
.chip, .toast { pointer-events: auto; }
.chip { display: flex; align-items: center; gap: 8px; padding: 4px 4px 4px 14px; background: #FFFFFF; color: #0A0A0A;
  border: 1px solid #0A0A0A; border-radius: 999px; opacity: .6; transition: opacity .12s; font-variant-numeric: tabular-nums; }
.chip.focused, .chip:hover, .chip:focus-within { opacity: 1; }
.chip button { all: unset; cursor: pointer; min-height: 28px; display: inline-flex; align-items: center; padding: 2px 14px; border-radius: 999px; background: #0A0A0A; color: #FFFFFF; }
.chip button:focus-visible { outline: 2px solid #0A0A0A; outline-offset: 2px; }
.chip button:disabled { cursor: default; opacity: .6; }
.toast { display: flex; gap: 16px; align-items: center; padding: 10px 14px; background: #FFFFFF; color: #0A0A0A; border: 1px solid #0A0A0A; }
.toast button { all: unset; cursor: pointer; font-weight: 700; border-bottom: 1px solid #0A0A0A; }
}`;

export type Chip = { clean: () => Promise<void>; setVisible: (visible: boolean) => void; destroy: () => void };

export function mountChip(target: PromptTarget, visible = true): Chip {
  const host = document.createElement("div");
  host.setAttribute("data-token-watching", "chip");
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `<style>${STYLE}</style>
    <div class="wrap" hidden>
      <div class="toast" role="status" hidden><span class="toast-text"></span><button type="button" class="undo">undo ⌘Z</button></div>
      <div class="chip" role="group" aria-label="Token Watching">
        <span class="count" aria-live="polite"></span>
        <button type="button" class="clean" title="Clean this draft for free (⌥⇧K)" disabled>clean</button>
        <button type="button" class="panel" title="Open Token Watching (⌥⇧O)" aria-label="Open Token Watching">✦</button>
      </div>
    </div>`;
  document.documentElement.appendChild(host);
  const wrap = root.querySelector<HTMLElement>(".wrap")!;
  const chip = root.querySelector<HTMLElement>(".chip")!;
  const count = root.querySelector<HTMLElement>(".count")!;
  const cleanButton = root.querySelector<HTMLButtonElement>(".clean")!;
  const toast = root.querySelector<HTMLElement>(".toast")!;
  const toastText = root.querySelector<HTMLElement>(".toast-text")!;
  const undoButton = root.querySelector<HTMLButtonElement>(".undo")!;

  let editor: HTMLElement | null = null;
  let observer: ResizeObserver | null = null;
  let undoState: { previous: string; replaced: string } | null = null;
  let toastTimer: ReturnType<typeof setTimeout> | undefined;
  let busy = false;

  function place() {
    if (!editor || !editor.isConnected) { wrap.hidden = true; return; }
    const rect = editor.getBoundingClientRect();
    const { innerWidth, innerHeight } = window;
    if (rect.width <= 0 || rect.height <= 0 || rect.bottom <= 0 || rect.top >= innerHeight
      || rect.right <= 0 || rect.left >= innerWidth) { wrap.hidden = true; return; }

    const tokens = estimateTokens(readPromptText(document, target));
    const showChip = busy || visible;
    chip.hidden = !showChip;
    wrap.hidden = !showChip && toast.hidden;
    if (wrap.hidden) return;
    count.textContent = busy ? "cleaning…" : `≈ ${formatTokens(tokens)} ${tokens === 1 ? "token" : "tokens"}`;
    cleanButton.disabled = busy || tokens === 0;
    const above = rect.top - EDITOR_GAP - wrap.offsetHeight;
    const below = rect.bottom + EDITOR_GAP;
    const maxTop = innerHeight - wrap.offsetHeight - VIEWPORT_MARGIN;
    const top = above >= VIEWPORT_MARGIN ? above : Math.min(below, maxTop);
    wrap.style.top = `${Math.max(VIEWPORT_MARGIN, top)}px`;
    wrap.style.right = `${Math.max(VIEWPORT_MARGIN, Math.min(innerWidth - rect.right,
      innerWidth - wrap.offsetWidth - VIEWPORT_MARGIN))}px`;
    chip.classList.toggle("focused", editor.contains(document.activeElement));
  }

  // The chat box is replaced as the site navigates between chats, so look for it again regularly
  function track() {
    const found = findPromptBox(document, target);
    if (found !== editor) {
      observer?.disconnect();
      editor = found;
      if (editor) {
        observer = new ResizeObserver(place);
        observer.observe(editor);
      }
    }
    place();
  }

  function showToast(text: string, undo: boolean) {
    toastText.textContent = text;
    undoButton.hidden = !undo;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; undoState = null; place(); }, UNDO_MS);
    place();
  }

  function undo() {
    if (!undoState) return;
    const { previous, replaced } = undoState;
    undoState = null;
    // only when the draft is still exactly what Clean put there; anything typed since is never overwritten
    const outcome = replacePromptText(document, target, previous, replaced);
    toast.hidden = true;
    clearTimeout(toastTimer);
    if (!outcome.applied) showToast("Couldn't undo: the draft changed.", false);
    place();
  }

  async function clean() {
    const original = readPromptText(document, target);
    if (busy || !original.trim()) return;
    busy = true;
    place();
    try {
      const result = await chrome.runtime.sendMessage({ action: "chip_clean", prompt: original.trim(), target }) as CleanResult | undefined;
      if (!result) showToast("Token Watching isn't ready. Reload the page.", false);
      else if (!result.ok) {
        showToast(result.reason === "signed-out" ? "Sign in from the Token Watching panel first."
          : result.reason === "unreachable" ? "Couldn't reach Token Watching. Try again." : "Couldn't clean this draft.", false);
      } else if (!result.wasOptimized || result.finalPrompt.trim() === original.trim()) {
        showToast("Nothing to cut. Your draft is already lean.", false);
      } else if (readPromptText(document, target) !== original) {
        showToast("You kept typing, so the draft wasn't replaced.", false);
      } else {
        const outcome = replacePromptText(document, target, result.finalPrompt, original);
        if (!outcome.applied) showToast("Couldn't replace the draft. Open the panel to copy it.", false);
        else {
          undoState = { previous: original, replaced: outcome.promptText ?? result.finalPrompt };
          const saved = result.tokensSaved ?? 0;
          showToast(`cleaned ${formatTokens(saved)} tokens${result.percentSaved ? ` · −${Math.round(result.percentSaved)}%` : ""}`, true);
        }
      }
    } catch {
      showToast("Token Watching was updated. Reload the page.", false);
    } finally {
      busy = false;
      place();
    }
  }

  // ⌘Z / Ctrl+Z right after a clean undoes it, instead of the editor's own undo
  function onKey(event: KeyboardEvent) {
    if (!undoState || toast.hidden || !(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "z" || event.shiftKey) return;
    event.preventDefault();
    event.stopPropagation();
    undo();
  }

  cleanButton.addEventListener("click", () => void clean());
  undoButton.addEventListener("click", undo);
  root.querySelector(".panel")!.addEventListener("click", () => {
    void chrome.runtime.sendMessage({ action: "open_panel" }).then((response: { opened?: boolean } | undefined) => {
      if (!response?.opened) showToast("Press ⌥⇧O or the toolbar icon to open the panel.", false);
    }).catch(() => {});
  });
  document.addEventListener("input", place, true);
  document.addEventListener("focusin", place, true);
  document.addEventListener("focusout", place, true);
  document.addEventListener("keydown", onKey, true);
  window.addEventListener("resize", place);
  window.addEventListener("scroll", place, true);
  const poll = setInterval(track, 1000);
  track();

  return {
    clean,
    setVisible(next) {
      visible = next;
      place();
    },
    destroy() {
      clearInterval(poll);
      clearTimeout(toastTimer);
      observer?.disconnect();
      document.removeEventListener("input", place, true);
      document.removeEventListener("focusin", place, true);
      document.removeEventListener("focusout", place, true);
      document.removeEventListener("keydown", onKey, true);
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
      host.remove();
    },
  };
}
