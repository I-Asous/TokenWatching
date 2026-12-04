import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

async function module(path) {
  const { outputFiles } = buildSync({ entryPoints: [new URL(path, import.meta.url).pathname],
    bundle: true, platform: "node", format: "esm", write: false });
  return import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);
}
const { prepareAutoApply, autoApplyResult, pullChatDraft } = await module("../src/autoApply.ts");
const { replacePromptText } = await module("../src/promptCapture.ts");
const source = { tabId: 12, target: "claude", pageUrl: "https://claude.ai/chat/123", promptText: "Original" };
const accepted = { wasOptimized: true, finalPrompt: "Optimized", error: null };

function chromeMock(enabled, response = { applied: true, promptText: "Optimized" }) {
  const messages = [];
  globalThis.chrome = {
    storage: { local: { get: async () => ({ autoApplyOptimizedPrompt: enabled }) } },
    tabs: {
      query: async () => [{ id: source.tabId, url: source.pageUrl }],
      sendMessage: async (id, message) => {
        messages.push({ id, message });
        return message.action === "get_prompt_text" ? source : response;
      },
    },
  };
  return messages;
}

test("disabled auto-fill does not capture or write any tab", async () => {
  const messages = chromeMock(false);
  assert.equal(await prepareAutoApply("claude"), null);
  assert.equal((await autoApplyResult(source, accepted, "claude")).message, null);
  assert.equal(messages.length, 0);
});

test("only accepted results with no errors can fill a draft", async () => {
  const messages = chromeMock(true);
  for (const result of [{ ...accepted, wasOptimized: false }, { ...accepted, error: "Failed" }, { ...accepted, finalPrompt: " " }]) {
    assert.equal((await autoApplyResult(source, result, "claude")).message, null);
  }
  assert.equal(messages.length, 0);
});

test("a result requiring clarification cannot automatically fill the LLM prompt box", async () => {
  const messages = chromeMock(true);
  assert.equal((await autoApplyResult(source, { ...accepted, needsClarification: true }, "claude")).message, null);
  assert.equal(messages.length, 0);
});

test("fills only the source tab and retains its draft for the optional pass", async () => {
  const messages = chromeMock(true);
  const captured = await prepareAutoApply("claude");
  assert.deepEqual(captured, source);
  const applied = await autoApplyResult(captured, accepted, "claude");
  assert.equal(messages[1].id, source.tabId);
  assert.deepEqual(messages[1].message, { action: "set_prompt_text", target: "claude", pageUrl: source.pageUrl,
    expectedPromptText: "Original", promptText: "Optimized" });
  assert.equal(applied.source.promptText, "Optimized");
  assert.match(applied.message, /review and send/);
});

test("does not write to a different platform or overwrite a changed draft", async () => {
  const messages = chromeMock(true, { applied: false, reason: "draft-changed" });
  assert.equal(await prepareAutoApply("chatgpt"), null);
  assert.match((await autoApplyResult(source, accepted, "chatgpt")).message, /skipped/);
  assert.equal(messages.length, 0);
  const attempted = await autoApplyResult(source, accepted, "claude");
  assert.match(attempted.message, /draft changed/);
  assert.deepEqual(attempted.source, source);
});

test("closed tabs fail without losing the optimized result", async () => {
  chromeMock(true);
  chrome.tabs.sendMessage = async () => { throw new Error("Tab closed"); };
  assert.match((await autoApplyResult(source, accepted, "claude")).message, /ready|copy/);
});

test("native textarea setter updates the framework value and emits input without submission", () => {
  class Textarea {
    constructor() { this.tagName = "TEXTAREA"; this.current = "Original"; this.events = []; }
    get value() { return this.current; }
    set value(value) { this.current = value; }
    closest() { return null; }
    matches() { return false; }
    dispatchEvent(event) { this.events.push(event); }
  }
  globalThis.HTMLTextAreaElement = Textarea;
  globalThis.InputEvent = class { constructor(type, options) { this.type = type; Object.assign(this, options); } };
  const box = new Textarea();
  const doc = { querySelectorAll: (selector) => selector === "textarea" ? [box] : [] };
  assert.equal(replacePromptText(doc, "chatgpt", "Optimized", "Original").applied, true);
  assert.equal(box.value, "Optimized");
  assert.equal(box.events.length, 1);
  assert.equal(box.events[0].type, "input");
  assert.equal(box.events[0].bubbles, true);
  assert.equal(replacePromptText(doc, "chatgpt", "Another", "Original").reason, "draft-changed");
  assert.equal(box.value, "Optimized");
});

test("rich-text replacement uses a range inside the composer and a native edit", () => {
  const box = { tagName: "DIV", innerText: "Original", closest: () => null, matches: () => false, focus: () => {} };
  let selected;
  const commands = [];
  const doc = {
    querySelectorAll: (selector) => selector === '.ProseMirror[contenteditable="true"]' ? [box] : [],
    getSelection: () => ({ removeAllRanges() {}, addRange() {} }),
    createRange: () => ({ selectNodeContents(element) { selected = element; } }),
    execCommand(command, ui, text) { commands.push(command); box.innerText = text; return true; },
  };
  assert.equal(replacePromptText(doc, "claude", "Optimized\nSecond line", "Original").applied, true);
  assert.equal(selected, box);
  assert.equal(box.innerText, "Optimized\nSecond line");
  assert.deepEqual(commands, ["insertText"]);
});

// "Pull from chat": the active tab is the given url, and its content script answers with capture, or throws when
// capture is an Error (no content script on a page opened before the extension loaded)
function draftMock(url, capture) {
  const messages = [];
  globalThis.chrome = {
    storage: { local: { get: async () => ({ autoApplyOptimizedPrompt: false }) } },
    tabs: {
      query: async () => [{ id: 7, url }],
      sendMessage: async (id, message) => {
        messages.push({ id, message });
        if (capture instanceof Error) throw capture;
        return capture;
      },
    },
  };
  return messages;
}

test("pulling reads the chat draft even with auto-fill off, trimmed", async () => {
  const messages = draftMock("https://chatgpt.com/c/1",
    { target: "chatgpt", pageUrl: "https://chatgpt.com/c/1", promptText: "\n  Summarize these notes \n", model: "gpt-5" });
  assert.deepEqual(await pullChatDraft(),
    { status: "pulled", target: "chatgpt", promptText: "Summarize these notes", model: "gpt-5" });
  assert.deepEqual(messages, [{ id: 7, message: { action: "get_prompt_text" } }]);
});

// a content script loaded before the model was read sends none: null
test("an empty chat box is reported as empty", async () => {
  draftMock("https://claude.ai/new", { target: "claude", pageUrl: "https://claude.ai/new", promptText: "  \n" });
  assert.deepEqual(await pullChatDraft(), { status: "empty", target: "claude", model: null });
});

test("a tab that isn't ChatGPT or Claude is never messaged", async () => {
  const messages = draftMock("https://example.com/", null);
  assert.deepEqual(await pullChatDraft(), { status: "unsupported" });
  assert.equal(messages.length, 0);
});

test("a chat page without the content script, or answering for another site, is unreachable", async () => {
  draftMock("https://claude.ai/chat/2", new Error("Could not establish connection. Receiving end does not exist."));
  assert.deepEqual(await pullChatDraft(), { status: "unreachable", target: "claude" });
  draftMock("https://claude.ai/chat/2", { target: "chatgpt", pageUrl: "https://chatgpt.com/", promptText: "Hi" });
  assert.deepEqual(await pullChatDraft(), { status: "unreachable", target: "claude" });
  draftMock("https://claude.ai/chat/2", undefined);
  assert.deepEqual(await pullChatDraft(), { status: "unreachable", target: "claude" });
});
