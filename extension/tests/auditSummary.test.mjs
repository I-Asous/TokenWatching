import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/components/AuditSummary.tsx", import.meta.url).pathname],
  bundle: true, platform: "node", format: "cjs", external: ["react", "react-dom"], write: false,
});
const compiled = { exports: {} };
new Function("module", "exports", "require", outputFiles[0].text)(compiled, compiled.exports, createRequire(import.meta.url));
const AuditSummary = compiled.exports.default;
const render = (audit) => renderToStaticMarkup(createElement(AuditSummary, { audit }));

test("shows the returned Auditor issues and token count independently of any rewrite", () => {
  const html = render({ issues: ["Repeated instruction"], severity: "High", token_count: 900 });
  for (const text of ["Auditor findings", "1 flagged", "Repeated instruction", "High", "900 tokens reviewed"]) assert.ok(html.includes(text));
  assert.doesNotMatch(html, /<del|Optimized prompt accepted/);
});

test("distinguishes an empty rule-based audit from AI optimization", () => {
  const html = render({ issues: [], severity: "Low", token_count: 40 });
  assert.ok(html.includes("no rule-based issues"));
  assert.ok(html.includes("The AI Optimizer can still find improvements."));
});

test("missing audit data or issue descriptions are not presented as a clean audit", () => {
  assert.equal(render(undefined), "");
  const html = render({ severity: "Medium", token_count: 500 });
  assert.ok(html.includes("500 tokens reviewed"));
  assert.doesNotMatch(html, /no rule-based issues/i);
});
