import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/api.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", write: false,
  define: { "import.meta.env.VITE_API_URL": '"https://example.test"' },
  external: ["react", "@clerk/chrome-extension", "./orchestrator", "./auditIssueStats", "./settings"] });
const require = createRequire(import.meta.url);
const result = { finalPrompt: "Write a story.", wasOptimized: true,
  auditResult: { issues: ["Politeness padding"], severity: "Medium", token_count: 40 } };

function hook({ token = "session-token", deferred = false, apiKey = "example-key", keyError = null } = {}) {
  const captures = [];
  const runs = [];
  const cleanups = [];
  let finish;
  let keyReads = 0;
  let savedKey = apiKey;
  const imports = {
    react: { useCallback: (callback) => callback, useRef: (current) => ({ current }), useEffect: (callback) => cleanups.push(callback()) },
    "@clerk/chrome-extension": { useAuth: () => ({ userId: "account-a", getToken: async () => token }) },
    "./settings": { loadPreferences: async () => ({ inputTokenPrices: { chatgpt: 0.002, claude: 0.003 } }), loadApiKey: async () => {
      keyReads += 1;
      if (keyError) throw keyError;
      return savedKey;
    } },
    "./orchestrator": { runOrchestration: async (...args) => {
      runs.push(args);
      return deferred ? new Promise((resolve) => { finish = resolve; }) : result;
    } },
    "./auditIssueStats": { recordAuditIssues: async (...args) => {
      captures.push(args);
    } },
  };
  const compiled = { exports: {} };
  new Function("module", "exports", "require", outputFiles[0].text)(compiled, compiled.exports, (name) => imports[name] ?? require(name));
  return { run: compiled.exports.useOrchestrator(), captures, runs,
    get keyReads() { return keyReads; }, setKey: (value) => { savedKey = value; },
    unmount: () => cleanups.forEach((cleanup) => cleanup?.()), resolve: (value) => finish(value) };
}

test("completed optimization returns the result without creating a separate statistics observation", async () => {
  const app = hook();
  const body = { prompt: "Please write a story.", target: "chatgpt" };
  assert.deepEqual(await app.run(body, () => {}), result);
  assert.deepEqual(app.captures, []);
  assert.equal(app.runs[0][0], "https://example.test");
  assert.deepEqual(app.runs[0][2], { ...body, inputTokenRate: 0.002 });
  assert.equal(app.keyReads, 0, "Free local cleanup does not retrieve the API key");
});

test("optimization does not read or write local statistics storage", async () => {
  globalThis.chrome = { storage: { local: {
    get: () => { assert.fail("Optimization must not read a separate capture log"); },
    set: () => { assert.fail("Optimization must not create a separate capture log"); },
  } } };
  const app = hook();
  assert.deepEqual(await app.run({ prompt: "Example", target: "claude" }, () => {}), result);
});

test("the full optimization pass and History reruns do not create duplicate capture records", async () => {
  const app = hook();
  const body = { prompt: "Please write a story.", target: "claude", optimizeFurther: true };
  assert.deepEqual(await app.run(body, () => {}), result);
  assert.deepEqual(app.captures, []);
  assert.deepEqual(app.runs[0][2], { ...body, apiKey: "example-key", inputTokenRate: 0.003 });
  assert.equal(app.keyReads, 1);
});

test("rejected authentication produces neither a pipeline run nor a captured audit", async () => {
  const app = hook({ token: null });
  await assert.rejects(app.run({ prompt: "Example", target: "chatgpt" }, () => {}), /Sign in/);
  assert.equal(app.captures.length, 0);
  assert.equal(app.runs.length, 0);
  assert.equal(app.keyReads, 0);
});

test("leaving a screen or account still aborts its in-flight optimization", async () => {
  const app = hook({ deferred: true });
  const pending = app.run({ prompt: "Example", target: "chatgpt" }, () => {});
  await new Promise((resolve) => setImmediate(resolve));
  app.unmount();
  assert.equal(app.runs[0][4].aborted, true);
  app.resolve(result);
  await pending;
  assert.equal(app.captures.length, 0);
});

test("every AI pass uses the current saved key and preserves separate cleanup answers", async () => {
  const app = hook();
  const answers = [{ question: "What can we remove?", answer: "Remove filler; preserve requirements." }];
  const body = { prompt: "Please help me plan my project.", target: "chatgpt", optimizeFurther: true, answers };
  await app.run(body, () => {});
  app.setKey("replacement-example-key");
  await app.run({ ...body, target: "claude" }, () => {});
  assert.equal(app.runs[0][2].apiKey, "example-key");
  assert.equal(app.runs[1][2].apiKey, "replacement-example-key");
  assert.equal(app.runs[0][2].inputTokenRate, 0.002);
  assert.equal(app.runs[1][2].inputTokenRate, 0.003);
  assert.deepEqual(app.runs[1][2].answers, answers);
  assert.equal(app.runs[1][2].prompt, body.prompt);
  assert.equal(body.apiKey, undefined, "Sending does not mutate the caller's request");
});

test("missing or unreadable API keys stop an AI pass before a backend request", async () => {
  for (const config of [{ apiKey: " \n " }, { keyError: new Error("Storage unavailable") }]) {
    const app = hook(config);
    await assert.rejects(app.run({ prompt: "Example", target: "chatgpt", optimizeFurther: true }, () => {}),
      /API key in Settings|Storage unavailable/);
    assert.equal(app.runs.length, 0);
  }
});

test("free cleanup never sends an API key, even if a caller supplied one", async () => {
  const app = hook();
  const body = { prompt: "Example", target: "chatgpt", optimizeFurther: false, apiKey: "caller-example-key" };
  await app.run(body, () => {});
  assert.equal(app.runs[0][2].apiKey, undefined);
  assert.equal(app.keyReads, 0);
  assert.equal(body.apiKey, "caller-example-key");
});
