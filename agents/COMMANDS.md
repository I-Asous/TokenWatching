# Agent pipeline: commands

Every command for running, testing, measuring and debugging the agent pipeline (Auditor → local rewrite →
Optimizer → Validator). Run them from the repo root. Package layout is in `agents/README.md`; design notes and history are in `agents/docs/progress-log.md`.

**Calls Claude** means the command makes real API calls on `ANTHROPIC_API_KEY` (from `.env`, or your shell if it's
exported there, which wins). Everything else is free and offline.

---

## 1. Setup (once)

| Command | Purpose |
|---|---|
| `python3 -m venv .venv && source .venv/bin/activate` | Make and enter the project's virtualenv. The rest of this page assumes it's active (or use `.venv/bin/python`) |
| `pip install -r requirements.txt` | Pipeline and backend dependencies, the same set the production image installs |
| `pip install -r requirements-dev.txt` | Dev and eval extras: pytest, langsmith, judges (deepeval, typesafe-sdk), report libraries |
| `pip install -r requirements-embed.txt` | Only for the local embedding and NLI judges (sentence-transformers, torch). Large |
| `python -m spacy download en_core_web_sm` | The English model the Auditor, intent, style and vagueness checks parse with. Without it those checks are skipped |
| `python -m nltk.downloader cmudict` | Syllable data for the Auditor's reading-ease check. Without it that one check is skipped |

`.env` holds `ANTHROPIC_API_KEY` and, if you use them, the tracing variables in section 6.

---

## 2. Run the pipeline on one prompt

| Command | Purpose | Calls Claude |
|---|---|---|
| `python3 scripts/run_pipeline.py "Please write me a poem about cats, thanks!"` | Runs one prompt through the whole pipeline and prints the final prompt, audit issues, each Validator verdict, and every LLM call's tokens and cost | Yes |
| `python3 scripts/run_pipeline.py --file my_prompt.txt` | Same, prompt read from a file | Yes |
| `python3 scripts/run_pipeline.py` | Same, prompt typed or pasted in (finish with Ctrl-D on a new line) | Yes |
| `python3 scripts/run_pipeline.py "..." --target claude` | Counts tokens with Claude's tokenizer instead of ChatGPT's (`chatgpt` is the default) | Yes |

Each agent can also be run on its own built-in samples, for a quick look at one stage:

| Command | Purpose | Calls Claude |
|---|---|---|
| `python3 -m agents.audit.auditor` | Audits a few sample prompts: token counts, issues, severity | No (exact Claude counts use the free count_tokens API when the target is `claude`) |
| `python3 -m agents.rewrite.local` | Shows the free local rewrite (politeness, filler, repeats, wordy phrases) on samples | No |
| `python3 -m agents.analysis.prompt_types` | Shows the detected prompt types and the signals behind them | No |
| `python3 -m agents.rewrite.optimizer` | Runs the Optimizer alone on 10 edge cases and prints PASS/FAIL for each | Yes |
| `python3 -m agents.validate.validator` | Runs the Validator on one sample pair | Yes |
| `python3 -m agents.pipeline.orchestrator` | Runs the full pipeline on one sample prompt | Yes |

---

## 2b. Use the pipeline from an MCP client

Setup for Claude Code, Claude Desktop, VS Code / Copilot and Cursor: [mcp_server/README.md](../mcp_server/README.md).

| Command | Purpose | Calls Claude |
|---|---|---|
| `python -m mcp_server` | Runs the MCP server over stdio (clients start it themselves; this is for checking it starts) | Only `clarify_prompt`, and Claude token counts |
| `npx @modelcontextprotocol/inspector .venv/bin/python mcp_server/server.py` | Opens the MCP Inspector on the server, to list the tools and call them by hand | Only `clarify_prompt`, and Claude token counts |
| `python -m pytest tests/test_mcp_server.py` | The server's offline tests, through an in-process MCP client | No |

---

## 3. Tests

| Command | Purpose | Calls Claude |
|---|---|---|
| `LANGSMITH_TRACING=false python -m pytest` | Every offline test (live tests are skipped by default, `pytest.ini`). Run before every commit. `LANGSMITH_TRACING=false` stops the tests from sending traces when `.env` turns LangSmith on | No |
| `python -m pytest tests/test_optimizer.py -v` | One agent's tests. Likewise `test_auditor.py`, `test_validator.py`, `test_orchestrator.py`, `test_local_tracing.py`, ... | No |
| `python -m pytest -k turn_budget` | Only the tests whose names match | No |
| `python -m pytest -m live` | Live tests against the real API (e.g. the Validator passes a filler cut and fails a dropped constraint). Rerun after changing a prompt or a model | Yes |
| `cd extension && npm test` | The extension's tests, including how it talks to the pipeline over the websocket | No |

---

## 4. Evals: measure the pipeline on 1,000 prompts

The eval set is `evals/prompts.jsonl`. Each run writes `evals/results/<label>.jsonl` (one record per prompt) and
`<label>.summary.json`.

| Command | Purpose | Calls Claude |
|---|---|---|
| `python3 scripts/eval_baseline.py --label phase10` | Runs every eval prompt through the full pipeline (LLM pass included) and summarizes the outcomes, tokens saved, Optimizer turns, Validator pass rates, latency and cost. Run before and after a change | Yes |
| `python3 scripts/eval_baseline.py --label phase10-optin --opt-in-flow` | Runs each prompt the way the extension does: the free pass, then the LLM pass only where "Make it clearer" is offered. Reports `buttonOffered` and `clickYield` | Yes |
| `python3 scripts/eval_baseline.py --label smoke --only long duplicates` | Runs only some categories or case ids, for a quick check | Yes |
| `python3 scripts/eval_baseline.py --label phase10 --repeat 3` | Runs every case 3 times, to average out LLM run-to-run noise before trusting a small difference | Yes |
| `python3 scripts/eval_baseline.py --label phase10 --target claude` | Counts tokens with Claude's tokenizer | Yes |
| `python3 scripts/eval_baseline.py --compare evals/results/phase9.summary.json evals/results/phase10.summary.json` | Prints every summary number side by side, before vs after | No |
| `python3 scripts/eval_baseline.py --summarize phase10` | Rebuilds a run's summary from its saved records (e.g. after a price change) | No |
| `python3 scripts/eval_baseline.py --summarize phase10 --saved-price-model claude-opus-5-5` | Same, valuing saved tokens at another model's input price | No |
| `python3 scripts/eval_baseline.py --label phase10 --answers 50` | Also sends 50 rewrites and their originals to the answering model, to check a shorter prompt doesn't make the answer cost more | Yes (extra calls) |
| `python3 scripts/eval_baseline.py --label phase10 --judge 100` | Also asks the independent Opus judge whether 100 rewrites still ask for everything. Lists the ones that got past the pipeline's checks | Yes (extra calls) |
| `python3 scripts/eval_baseline.py --summarize phase10 --judge 100` | Adds judge (or `--answers`) results to a saved run instead of rerunning it | Yes |
| `python3 scripts/eval_gate.py --label gate` | What the Optimizer gate leaves behind: runs the free pass, then forces the LLM pass on every prompt the gate skipped, and reports how often that improved on the free result, the extra tokens, cost and break-even, by skip reason, category and expect | Yes (gate skips only) |
| `python3 scripts/eval_gate.py --label gate-smoke --only hedging --limit 12` | Same, on a slice | Yes |
| `python3 scripts/eval_gate.py --summarize gate --judge 131` | Asks the Opus judge whether the improved rewrites still ask for everything, and rebuilds the summary | Yes (judge only) |

Building the eval set:

| Command | Purpose | Calls Claude |
|---|---|---|
| `python3 scripts/build_eval_set.py` | Rebuilds `evals/prompts.jsonl` from `evals/sources/` and prints its make-up. Edit the sources, never the built file | No |
| `python3 scripts/build_eval_set.py --check` | Validates the sources (ids, labels, mustKeep strings) without writing | No |

---

## 5. Calibration: how far each check can be trusted

Checks known-good rewrites and rewrites broken on purpose (dropped rule, flipped negation, changed number, ...),
and reports each check's catch rate and false-alarm rate. Rerun after changing the Validator, the local checks or a
judge.

| Command | Purpose | Calls Claude |
|---|---|---|
| `python3 scripts/calibrate_judges.py --per-kind 25 --good 150 --label calibration-large-severity --skip-judge --skip-jev --skip-embed --skip-nli` | Validator and pipeline gate only, on the same 298 pairs as `calibration-large` | Yes (Validator only) |
| `python3 scripts/calibrate_judges.py` | Default size (10 broken per kind, 60 good), every check including the Opus judge and Jev | Yes (plus TypeSafe for Jev) |
| `python3 scripts/calibrate_judges.py --dry-run` | Prints the pairs and the local checks' results | No |
| `python3 scripts/calibrate_judges.py --add-nli LABEL` / `--add-embed LABEL` | Adds the local NLI or embedding judge to a saved run (needs `requirements-embed.txt`) | No |
| `python3 scripts/calibrate_judges.py --add-jev LABEL` | Adds Jev to a saved run (needs `TYPESAFE_API_KEY`) | TypeSafe only |
| `python3 scripts/calibrate_judges.py --summarize LABEL` | Rebuilds a calibration summary from its records | No |
| `python3 scripts/eval_baseline.py --compare evals/results/calibration-large.summary.json evals/results/calibration-large-severity.summary.json` | Compares two calibration runs | No |
| `python3 scripts/report_calibration.py LABEL` | Turns a calibration run into a PDF report (`evals/results/LABEL.report.pdf`) for engineers and non-engineers | No |
| `python3 scripts/calibrate_claude_tokens.py` | Re-measures `CLAUDE_TOKEN_RATIO` (Claude tokens per o200k_base token), used when a Claude count can't be fetched | count_tokens only (free) |

---

## 6. Tracing: see inside a run

Records each run as a tree of steps with the full request and reply of every Claude call. Use it to answer "why
did this run use 4 turns" or "what did the Validator say was lost". Local and LangSmith traces hold the prompts in
plain text: dev and evals only, never on the production server. OpenTelemetry leaves prompts out unless asked, so it
can run in production.

| Command | Purpose | Calls Claude |
|---|---|---|
| `LOCAL_TRACING=true python3 scripts/run_pipeline.py "..."` | Records the run to `evals/traces.sqlite` (or `LOCAL_TRACES_DB`) on this machine. Also works in front of any eval command; each eval record then gets a `traceId` | Same as the command it wraps |
| `python3 scripts/traces.py list` | Newest traces: time, duration, LLM calls, tokens, errors, tags and case id | No |
| `python3 scripts/traces.py list --tag phase10 --errors` | Only an eval run's traces (its `--label`), only failed ones. Also `--case ID`, `--name runPipeline`, `--limit N` | No |
| `python3 scripts/traces.py show 9932057e` | One trace as an indented tree, with a one-line summary per step (tokens, "refused: ...", Validator verdict). The id can be shortened | No |
| `python3 scripts/traces.py show 9932057e --full` | Adds every step's inputs and outputs, and every Claude call as a chat. `--system` prints system prompts in full | No |
| `python3 scripts/traces.py serve` | Web viewer at http://127.0.0.1:8765: trace list, step tree, each step's details. `--port` to change | No |
| `python3 scripts/traces.py prune --older-than 14d` | Deletes old traces and compacts the file | No |
| `LANGSMITH_TRACING=true python3 scripts/run_pipeline.py "..."` | Sends traces to LangSmith instead (needs `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`). `LOCAL_TRACING=true` and `OTEL_TRACING=true` win when set | Same as the command it wraps |
| `docker run -d --rm --name jaeger -p 16686:16686 -p 4318:4318 jaegertracing/jaeger:latest` | A local OpenTelemetry backend (Jaeger) to send traces to, in the background. UI at http://localhost:16686; `docker stop jaeger` to stop it (traces are kept in memory only) | No |
| `OTEL_TRACING=true python3 scripts/run_pipeline.py "..."` | Sends the run as OpenTelemetry spans (GenAI conventions) over OTLP to `OTEL_EXPORTER_OTLP_ENDPOINT` (default `http://localhost:4318`, the Jaeger above). Search Jaeger for service `token-watching` | Same as the command it wraps |
| `OTEL_TRACING=true OTEL_TRACES_EXPORTER=console python3 scripts/run_pipeline.py "..."` | Prints the spans to stderr instead, no backend needed | Same as the command it wraps |
| `OTEL_TRACING=true OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true ...` | Also puts prompts, replies and tool arguments on the spans. Dev only | Same as the command it wraps |

---

## 7. Backend and extension (the pipeline as people use it)

| Command | Purpose |
|---|---|
| `cd backend && PYTHONPATH=.. uvicorn main:app --reload` | Runs the API locally on port 8000. `/orchestrator/ws` is the websocket the extension calls: free pass by default, the LLM pass with `optimizeFurther` and the person's own API key |
| `docker build -t tokenwatching . && docker run -p 8000:8000 --env-file .env tokenwatching` | Runs the production image (spaCy model and cmudict baked in, no dev dependencies, so no tracing) |
| `cd extension && npm run dev` | Extension dev build with Vite. Set `VITE_API_URL` to point it at a backend other than `http://127.0.0.1:8000` |
| `cd extension && npm run build` | Production build into `extension/dist/` |
| `python scripts/package_extension.py` | Validates `manifest.json` and zips the built extension for the store. `--check-version vX.Y.Z` to check the version matches a tag |

---

## Environment variables

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Key for the Optimizer, Validator, judge and count_tokens calls in scripts and evals. In the app, each person's own key is used for the LLM pass instead |
| `LOCAL_TRACING=true` | Turns on local tracing (section 6) |
| `LOCAL_TRACES_DB=path` | Where local traces go (default `evals/traces.sqlite`) |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | LangSmith tracing. Set `LANGSMITH_TRACING=false` on a command to override `.env` |
| `OTEL_TRACING=true` | Turns on OpenTelemetry tracing (section 6, `agents/observability/otel.py`). Wins over LangSmith; local tracing wins over it |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS` | Where spans go over OTLP/HTTP and with what auth header (standard OpenTelemetry variables). Default `http://localhost:4318` |
| `OTEL_TRACES_EXPORTER` | `otlp` (default), `console` (stderr) or `none`; comma-separate for several |
| `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` | The service name (default `token-watching`) and extra resource attributes, e.g. `deployment.environment.name=prod` |
| `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` | Records prompts, replies and function arguments on spans. Off by default; leave it off in production |
| `REDACT_PRIVATE_DATA=false` | Turns off private data redaction (`agents/llm/redaction.py`). On by default: secrets and personal data are masked before every Claude call and restored after |
| `REDACT_ENTITIES` | Comma-separated Presidio entities to mask, replacing the default `EMAIL_ADDRESS,PHONE_NUMBER,CREDIT_CARD,IBAN_CODE,IP_ADDRESS,US_SSN`. Add `PERSON` for names (noisy with the small spaCy model). Secrets are always masked |
| `TYPESAFE_API_KEY` | Only for the Jev judge in calibration |
