import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { buildSync } from "esbuild";

function bundle(path) {
  const { outputFiles } = buildSync({
    entryPoints: [new URL(path, import.meta.url).pathname],
    bundle: true, platform: "node", format: "esm", write: false,
  });
  return `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`;
}
const { getPromptTarget, readPromptText } = await import(bundle("../src/promptCapture.ts"));

function editor(text, options = {}) {
  return {
    tagName: "DIV", innerText: text, textContent: text,
    closest: () => options.hidden ? {} : null,
    matches: () => Boolean(options.disabled),
    ...options,
  };
}
function page(elements) {
  return { querySelectorAll: (selector) => elements[selector] ?? [] };
}

test("supported HTTPS hosts match the content-script manifest", () => {
  const manifest = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url)));
  for (const [host, target] of [["claude.ai", "claude"], ["chatgpt.com", "chatgpt"], ["chat.openai.com", "chatgpt"]]) {
    assert.equal(getPromptTarget(`https://${host}/chat/123`), target);
    assert.ok(manifest.content_scripts.some((script) => script.matches.includes(`https://${host}/*`)));
  }
  for (const url of ["https://example.com", "https://claude.ai.example.com", "http://claude.ai", "chrome://extensions", ""]) {
    assert.equal(getPromptTarget(url), null);
  }
});

test("Claude rich-text composer preserves paragraph breaks", () => {
  const doc = page({ '.ProseMirror[contenteditable="true"]': [editor("First paragraph\n\nSecond paragraph")] });
  assert.equal(readPromptText(doc, "claude"), "First paragraph\n\nSecond paragraph");
});

test("Claude textbox fallback reads the draft", () => {
  const doc = page({ '[contenteditable="true"][role="textbox"]': [editor("Claude draft")] });
  assert.equal(readPromptText(doc, "claude"), "Claude draft");
});

test("ChatGPT keeps its specific prompt composer", () => {
  const doc = page({ '#prompt-textarea': [editor("ChatGPT draft")], textarea: [editor("Other text")] });
  assert.equal(readPromptText(doc, "chatgpt"), "ChatGPT draft");
});

test("textareas use current value instead of initial textContent", () => {
  const doc = page({ textarea: [editor("Initial text", { tagName: "TEXTAREA", value: "Edited draft" })] });
  assert.equal(readPromptText(doc, "claude"), "Edited draft");
  assert.equal(readPromptText(doc, "chatgpt"), "Edited draft");
});

test("hidden and disabled editors are skipped; empty composers stay empty", () => {
  const doc = page({ '.ProseMirror[contenteditable="true"]': [editor("Hidden", { hidden: true }),
    editor("Disabled", { disabled: true }), editor("")], textarea: [editor("Unrelated draft")] });
  assert.equal(readPromptText(doc, "claude"), "");
  assert.equal(readPromptText(page({}), "claude"), "");
});

test("content script handles both the generic and legacy capture actions", async () => {
  let listener;
  globalThis.chrome = { runtime: { onMessage: { addListener(callback) { listener = callback; } } } };
  globalThis.window = { location: { href: "https://claude.ai/new" } };
  globalThis.document = page({ '.ProseMirror[contenteditable="true"]': [editor("Claude draft")] });
  await import(bundle("../src/content.ts"));
  for (const action of ["get_prompt_text", "get_chatgpt_text"]) {
    let response;
    listener({ action }, {}, (value) => { response = value; });
    assert.deepEqual(response, { promptText: "Claude draft", target: "claude", pageUrl: "https://claude.ai/new" });
  }
  let responded = false;
  listener({ action: "unrelated" }, {}, () => { responded = true; });
  assert.equal(responded, false);
});

test("the token chip follows saved visibility and counts even short drafts on an open chat", async () => {
  const elements = new Map([".wrap", ".chip", ".count", ".clean", ".toast", ".toast-text", ".undo", ".panel"]
    .map((selector) => [selector, Object.assign(new EventTarget(), {
      hidden: true, style: {}, offsetWidth: 200, offsetHeight: 36, classList: { toggle() {} },
    })]));
  const box = editor("", {
    isConnected: true, contains: () => false,
    getBoundingClientRect: () => ({ top: 24, right: 350, bottom: 84, left: 20, width: 330, height: 60 }),
  });
  let onStorageChange;
  let finishLoad;
  let mounted = false;
  globalThis.chrome = {
    runtime: { onMessage: { addListener() {} } },
    storage: {
      local: { get: () => new Promise((resolve) => { finishLoad = resolve; }) },
      onChanged: { addListener: (callback) => { onStorageChange = callback; } },
    },
  };
  globalThis.window = Object.assign(new EventTarget(), {
    location: { href: "https://chatgpt.com/" }, innerWidth: 400, innerHeight: 600,
  });
  globalThis.ResizeObserver = class { observe() {} disconnect() {} };
  globalThis.document = Object.assign(new EventTarget(), page({ "#prompt-textarea": [box] }), {
    documentElement: { appendChild: () => { mounted = true; } },
    createElement: () => ({
      setAttribute() {}, attachShadow: () => ({ querySelector: (selector) => elements.get(selector) }),
      remove: () => { mounted = false; },
    }),
  });
  const setVisible = (visible) => onStorageChange({ showTokenChip: { newValue: visible } }, "local");
  try {
    await import(`${bundle("../src/content.ts")}#token-chip`);
    setVisible(false);
    finishLoad({ showTokenChip: true });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(mounted, false, "a stale startup read cannot undo a saved switch change");

    setVisible(true);
    assert.equal(mounted, true);
    assert.equal(elements.get(".wrap").hidden, false);
    assert.equal(elements.get(".wrap").style.top, "90px", "the chip fits below an editor near the top");
    assert.equal(elements.get(".count").textContent, "≈ 0 tokens");
    assert.equal(elements.get(".clean").disabled, true);

    box.innerText = "Hi";
    document.dispatchEvent(new Event("focusin"));
    assert.equal(elements.get(".count").textContent, "≈ 1 token");
    assert.equal(elements.get(".clean").disabled, false);
  } finally {
    setVisible(false);
  }
  assert.equal(mounted, false);
});

test("insertion is rejected when auto-fill is disabled or the conversation changed", async () => {
  let listener;
  let enabled = false;
  globalThis.chrome = { runtime: { onMessage: { addListener(callback) { listener = callback; } } },
    storage: { local: { get: async () => ({ autoApplyOptimizedPrompt: enabled }) } } };
  globalThis.window = { location: { href: "https://claude.ai/chat/new-chat" } };
  // A unique module URL registers this listener independently of the earlier capture test.
  await import(`${bundle("../src/content.ts")}#insertion`);
  const request = { action: "set_prompt_text", target: "claude", pageUrl: "https://claude.ai/chat/old-chat",
    promptText: "Optimized", expectedPromptText: "Original" };
  function send() { return new Promise((resolve) => assert.equal(listener(request, {}, resolve), true)); }
  assert.equal((await send()).reason, "permission-disabled");
  enabled = true;
  assert.equal((await send()).reason, "page-changed");
});

test("Insert into chat is the person's own click: no auto-fill setting is read, and other sites are refused", async () => {
  let listener;
  // no chrome.storage here: reading the auto-fill preference would throw
  globalThis.chrome = { runtime: { onMessage: { addListener(callback) { listener = callback; } } } };
  globalThis.window = { location: { href: "https://claude.ai/chat/1" } };
  globalThis.document = page({ '.ProseMirror[contenteditable="true"]': [editor("Draft")] });
  await import(`${bundle("../src/content.ts")}#insert`);
  const send = (request) => { let response; listener(request, {}, (value) => { response = value; }); return response; };
  assert.equal(send({ action: "insert_prompt_text", target: "chatgpt", promptText: "Shorter" }).reason, "page-changed");
  assert.equal(send({ action: "insert_prompt_text", target: "claude", promptText: "  " }).reason, "page-changed");
  // this stand-in editor can't be edited, which shows the replacement was attempted without a preference check
  assert.equal(send({ action: "insert_prompt_text", target: "claude", promptText: "Shorter" }).reason, "unsupported-editor");
});

test("Chrome commands open the panel in the supplied window and clean the active tab when the event omits it", async () => {
  let onCommand;
  const opened = [];
  const sent = [];
  globalThis.chrome = {
    commands: { onCommand: { addListener: (callback) => { onCommand = callback; } } },
    runtime: { onMessage: { addListener() {} } },
    sidePanel: { setPanelBehavior: async () => {}, open: async (options) => { opened.push(options); } },
    tabs: { query: async (query) => {
      assert.deepEqual(query, { active: true, lastFocusedWindow: true });
      return [{ id: 42 }];
    }, sendMessage: async (id, message) => { sent.push([id, message]); } },
  };
  const { outputFiles } = buildSync({
    entryPoints: [new URL("../src/background.ts", import.meta.url).pathname],
    bundle: true, format: "cjs", write: false,
    external: ["@clerk/chrome-extension/client", "./orchestrator"],
    define: { "import.meta.env.VITE_CLERK_PUBLISHABLE_KEY": '""', "import.meta.env.VITE_API_URL": '""' },
  });
  new Function("module", "require", outputFiles[0].text)({ exports: {} }, () => ({}));
  onCommand("open-panel", { id: 7, windowId: 2 });
  onCommand("open-panel", { id: 7 });
  assert.deepEqual(opened, [{ windowId: 2 }, { tabId: 7 }]);
  onCommand("clean-draft", { id: 7 });
  onCommand("clean-draft");
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(sent, [[7, { action: "clean_now" }], [42, { action: "clean_now" }]]);
});
