import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({ entryPoints: [new URL("../src/auditIssueStats.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false });
const { auditIssueCategory } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);
test("real Auditor descriptions map to readable categories rather than quoted prompt fragments", () => {
  const examples = [
    ['About 32 of 100 tokens are politeness, hedging or filler that can be cut: "repeat this"', "politeness"],
    ["About 5 tokens are wordy phrases with a shorter form: 'in order to' -> 'to'", "wordiness"],
    ["High token to word ratio. Perhaps too verbose?", "wordiness"],
    ["Long sentences (about 50 words each on average). Splitting or trimming them usually cuts words", "wordiness"],
    ["3 sentences each ask for the same length in different words (short, brief); say it once", "repetition"],
    ["2 sentence(s) repeat something already said earlier in the prompt", "repetition"],
    ["Dense, complex wording (Flesch reading ease 20). Plainer, shorter words usually take fewer tokens", "complexity"],
    ["Lots of adverbs (6 of 20 words), most can be cut without changing the meaning", "adverbs"],
    ["Unnecessary blank lines and or whitespace added", "whitespace"],
    ["A future check with no known category", "other"],
  ];
  for (const [issue, category] of examples) assert.equal(auditIssueCategory(issue), category);
});

