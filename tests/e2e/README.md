# End-to-end test

Sends prompts from `evals/prompts.jsonl` through the extension's own client code (`runOrchestration` from
`extension/src/orchestrator.ts`, `useApi` from `extension/src/api.ts`) to a local backend, the agents and Supabase,
as one real test user through RLS. It checks the stack, not how good the agents' answers are.

## Checks for each prompt

1. **transport**: no connection error, no `failed` stage, no 1008 close, no 180s timeout
2. **result**: the `done` result passed the extension's `isResult` and validates against `OrchestrationResult`
3. **saved** / **history**: the `saved` message arrived, and `GET /prompt-w-optimized` lists the prompt
4. **display**: the result renders in the components the extension uses (`DiffText`, `QuestionBlanks` or
   `ChatReply`, `ValidationScore`, `PipelineTrace`, and the History row), and an asked question is shown
5. **deleted**: `DELETE /prompts/{id}` returned 2xx, so the test user's history ends up empty
6. **redacted** (only when the result has `redactions`): none of the private values are in the History row as
   saved, and `restoreRecords` turns the row back into the original prompt, the way Activity shows it. Node has
   no `chrome`, so run.ts keeps `chrome.storage.local` in memory. This check isn't in `passRate`, but a failure
   still shows under `errors` and fails the run

The run passes when every check passes for every prompt, and the backend is still running at the end with no
tracebacks and no 5xx responses in its log.

`diffHidesText` in the summary is reported but doesn't fail the run. It lists results whose diff view doesn't read as
the final prompt, because `DiffText` only marks what was cut from the original and never shows words that were added.

## Token

Clerk session tokens last 60 seconds, so the test uses a JWT template.

1. In the Clerk dashboard (dev instance), go to **JWT templates**, choose **New template**, and name it `e2e`.
   Set the lifetime to `10800` (3 hours) and the claims to `{"role": "authenticated"}`. Supabase needs that claim.
2. Sign up one test user through the extension, so the webhook creates its `users` row. Use it only for this test:
   the run deletes every prompt it makes.
3. Sign in to the extension as that user, open its devtools console, and run
   `await window.Clerk.session.getToken({ template: "e2e" })`.
4. `export E2E_TOKEN=<the token>`

The harness exits right away if the token has already expired, and prints when it expires.

## Run

```sh
export E2E_TOKEN=...
export ANTHROPIC_API_KEY=...
tests/e2e/run.sh --limit 20
tests/e2e/run.sh
```

`run.sh` bundles the harness with the extension's esbuild, then starts the backend itself on port 8765 with
`uvicorn` from your PATH. Run it from any folder.

| flag | default | |
|---|---|---|
| `--limit N` | all 1000 | N prompts, evenly spaced through the file |
| `--concurrency N` | 4 | prompts in flight at once |
| `--llm-sample N` | 20 | prompts that also get the paid pass (`optimizeFurther: true`), spread across `expect` values. `ANTHROPIC_API_KEY` is only needed when this is above 0, or when the cases have paid passes or replies |
| `--cases FILE` | `evals/prompts.jsonl` | the prompts to send |

Prompts the extension refuses to send (empty after trimming, or over 20,000 characters) aren't sent. They're listed
under `blockedByExtension`.

## Path coverage set

`tests/e2e/prompts.jsonl` has 100 prompts that each exercise one path through the system:

```sh
tests/e2e/run.sh --cases tests/e2e/prompts.jsonl --llm-sample 0
```

Each row can set:

- `target` (`"chatgpt"`, `"claude"` or `null`; default `"chatgpt"`) and `model`, as the extension would read them
- `optimizeFurther: true`: the prompt also gets the paid pass, like "Make it clearer"
- `replies`: chat replies sent one after another the way Chatbox sends them (same prompt and `prompt_id`, the thread
  built with `agentMessage`/`userMessage`, `optimizeFurther: true`). Sending stops when `canReply` says the thread is
  full; those rows are listed under `repliesCutByThreadCap`.
- `path`: what the prompt should do. The summary's `paths` section counts how many rows did it, but this doesn't fail
  the run:
  - `free`: the free cleanup finishes it, with no paid rewrite offered
  - `ai`: the Optimizer runs in the paid pass or a reply
  - `kept`: the paid pass returns it unchanged
  - `ask`: the paid pass asks clarifying questions
  - `blocked`: the Optimizer is skipped for safety (`type` or `notEnglish`)
  - `edge` and `extension-blocks`: only need to not break

Every pass and reply goes through the same checks as above. Each row in the results JSONL has a `got` object with
`optimizerSkipped`, `asked`, `canOptimizeFurther` and `changed`.

## Output

- `evals/results/e2e/e2e-<time>.jsonl`: one row per prompt with its checks, error and per-stage latency, plus the paid
  pass under `llm`
- `evals/results/e2e/e2e-<time>.summary.json`: pass rates, errors grouped with prompt ids, backend health, and p50/p95/max
  latency per stage
- `evals/results/e2e/e2e-<time>.backend.log`: the backend's output

The script exits 1 when the run fails.
