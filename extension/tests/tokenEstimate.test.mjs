import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/tokenEstimate.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { estimateTokens, formatTokens } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

test("the live estimate is about four characters a token, zero for blank text and at least one otherwise", () => {
  assert.equal(estimateTokens(""), 0);
  assert.equal(estimateTokens("   \n "), 0);
  assert.equal(estimateTokens("hi"), 1);
  assert.equal(estimateTokens("a".repeat(400)), 100);
  assert.equal(estimateTokens(`  ${"word ".repeat(20)}  `), 25);
});

test("token counts use grouped digits", () => {
  assert.equal(formatTokens(1204), "1,204");
  assert.equal(formatTokens(0), "0");
});
