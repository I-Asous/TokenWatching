import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/components/AuditFindings.tsx", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", external: ["react", "react-dom"], write: false,
});
const compiled = { exports: {} };
new Function("module", "exports", "require", outputFiles[0].text)(compiled, compiled.exports, createRequire(import.meta.url));
const AuditFindings = compiled.exports.default;

test("audit results show findings without suggesting a rewrite or validation ran", () => {
  const result = {
    auditResult: { token_count: 25, estimatedCost: 0.000075, severity: "Medium", issues: ["Removable filler"] },
    promptTypes: ["code"],
  };
  const html = renderToStaticMarkup(createElement(AuditFindings, { result, target: "chatgpt" }));
  for (const text of ["Medium", "25", "Removable filler", "code", "Your prompt has not been changed", "stored locally in this browser"]) {
    assert.ok(html.includes(text));
  }
  assert.doesNotMatch(html, /Optimizer|Validator|tokens saved|Make it clearer/i);
});

test("an empty issue list is reported as no issues flagged", () => {
  const result = {
    auditResult: { token_count: 2, estimatedCost: 0.000006, severity: "Low", issues: [] },
    promptTypes: [],
  };
  const html = renderToStaticMarkup(createElement(AuditFindings, { result, target: "claude" }));
  assert.ok(html.includes("No issues flagged by the Auditor."));
});
