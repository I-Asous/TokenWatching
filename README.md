# Token Watching

**See what your prompts cost, and cut the filler for free, in the tools you already use.**

Token Watching is a browser extension for ChatGPT and Claude.ai. Open it on a chat page and it picks up the prompt you're drafting, shows what it costs, and cuts its filler (greetings, request wrappers, closing thanks, repeated sentences) with no LLM call. When you want a clearer prompt, one click ("Make it clearer") runs an AI rewrite that is checked, locally and by a second model, to still ask for the same thing.

---

## Team

| Name                   | Role                                                                       |
| ---------------------- | -------------------------------------------------------------------------- |
| Islam Asous            | Agents & Orchestrator                                                      |
| Maida Kucevic          | API & Data Layer (routes, DB, cost calc)                                   |
| Vincenzo Monterosso    | Integration & Infra (CORS, deployment, testing, error handling, user auth) |
| Alejandro Moya Ramirez | Frontend (extension popup UI/UX) & Data Analysis                           |

---

## The Problem

With the fast emergence of AI Engineering, proper prompting is more important than ever. As teams adopt LLMs at scale, poorly written prompts burn through tokens, which in turn burns through the budget. Most teams have no visibility into which prompts are wasteful, no way to catch it in the moment, and no easy way to fix it without slowing people down.

## The Solution

Token Watching sits on top of the AI tools people already use (ChatGPT, Claude.ai). For each prompt it:

1. Counts its tokens the way the target model does, and prices them at the rate you set
2. Cuts the filler for free: local edits that can't change what the prompt asks for, with no LLM call
3. On request ("Make it clearer"), rewrites the prompt with an AI pass for a clearer, more direct prompt, and checks the rewrite still asks for the same thing (free local checks, then an AI Validator). Secrets and personal data in the prompt (API keys, passwords, emails, phone numbers, card numbers) are swapped for placeholders on this machine before the AI pass sees them, and put back in the result
4. Optionally puts the result back into the chat box for you to review and send (off by default, in Settings)

The same tools work outside the browser too: an [MCP server](mcp_server/README.md) exposes token counting, the audit, the free cleanup and "Make it clearer" to Claude Desktop, Claude Code, VS Code / GitHub Copilot, Cursor and any other MCP client.

### What saves money, and what doesn't

The free cleanup is the cost feature. On the 1,000-prompt eval set it changes 373 prompts and cuts 8% of all prompt tokens, in about 16 ms of server time per prompt (41 ms at p95), with no LLM call.

The AI pass is offered for clarity, not as a saving. Its own Claude calls cost more than the extra tokens it removes beyond the free cleanup are worth: the same prompt would have to be sent about 17–33 times (at Opus 5.5 or Sonnet 5.5 input prices) to pay one pass back. And the prompt is a small part of what a send costs, since the answer is usually far longer: in our tests the prompt was 1–3% of a send's cost, and AI-rewritten prompts didn't get shorter answers (if anything, longer ones). So the AI pass pays off in tokens only for prompts that get reused many times, like system prompts and templates. For a one-off chat message, its value is a clearer prompt.

---

## How It Works

```
Extension popup opened on ChatGPT / Claude.ai
        │  content script reads the draft from the chat box
        ▼
  WebSocket /orchestrator/ws  (Clerk token, live stage updates)
        │
        ▼
  runPipeline ── prompt types ── Auditor (rule checks) ── vagueness report
        │
        ▼
  Local rewrite (free) ───────────────► result, with "Make it clearer" offered when the AI pass could do more
        │
        │  "Make it clearer" (optimizeFurther = true)
        ▼
  Agent 2: Optimizer ── submit_rewrite(edits) ──┐
        ▲                                       ▼
        │                       Local checks (locks, tasks, options, style)
        │ refused: every        Minimum saving (5 tokens and 2%)
        │ problem listed        Agent 3: Validator (skipped for filler-only edits)
        └───────────────────────────────────────┘
        │ accepted                  (up to 4 Optimizer turns and 2 Validator reviews;
        ▼                            if nothing passes, the free result is kept)
  Result + every attempt saved to Supabase → shown in the popup (History, Stats)
```

Every run is saved: the prompt, the run and its stages, the audit and its issues, each rewrite draft, each validation, and each Claude call with its tokens, cost and latency.

### The Agents

The Optimizer and the Validator use Claude Haiku 5.5. The Auditor no longer makes an LLM call of its own, and the Overseer never makes one: it runs offline and only re-runs the Validator to check a lesson.

| Agent                      | Role |
| -------------------------- | ---- |
| **1. The Auditor**   | Counts tokens for the target LLM and flags waste with free rule checks: politeness and filler (counted in removable tokens), wordy phrases with a shorter form, a length asked for twice in different words, extra blank lines, token-to-word ratio, readability (textstat), adverb padding and repeated sentences (spaCy). Never calls an LLM |
| **2. The Optimizer** | A tool-using agent. It sees the prompt as numbered sentences and replies with edits to them (delete or replace words), not a rewritten prompt, so it pays output tokens only for what changes and every sentence it doesn't name is kept byte for byte. It's given the Auditor's issues, the prompt type's rules and a list of what the prompt must keep. Three tools: `submit_rewrite`, `use_local_rewrite` (accept the free rewrite) and `ask_user` (clarifying questions for a vague prompt). A refused submission comes back with every problem listed, and it fixes them in the same conversation |
| **3. The Validator** | Compares the original and the rewrite and returns a structured verdict: what was lost, a score from 1 to 10, and a reason. Passes at 6 (7 for security and code prompts). Not called when a rewrite only deleted filler, or only deleted words it still says elsewhere |
| **4. The Overseer** | Teaches the Validator from its mistakes, offline (`scripts/oversee.py`). It reads the Validator's saved verdicts on the labeled calibration pairs, groups the wrong ones (a missed added requirement, a rejected good dedupe...), and writes a lesson for the biggest group: a fixed rule and one labeled example. The lesson is kept only if the Validator, shown it, fixes mistakes in that group without lowering the held-out catch rate or raising its false alarms. Kept lessons (`config/lessons.jsonl`) are added to later Validator calls, at most two picked by word overlap, for a few hundred extra input tokens. `VALIDATOR_LESSONS=off` turns them off. Its Validator calls are capped (`--max-calls`, `--budget-usd`) and cached, and `--dry-run` makes none. Its free tools (list and inspect mistakes, generate more labeled pairs, read real verdicts, run the local judges) are an MCP server, `mcp_server/overseer.py`, so an agent such as Claude Code can decide what to look at. It runs daily on GitHub Actions (`.github/workflows/overseer-daily.yml`), learning from newly generated pairs and merging its own PR when every guard passes |

### Prompt Types

Every prompt is sorted into one or more types (`agents/analysis/prompt_types.py`): injection, security, code, workflow, research, creative or conversational. The strictest type sets the Validator's pass score, the rules the Optimizer and Validator are given ("Code prompt: never change code, identifiers, types, error handling or conditions..."), and which Auditor checks are skipped because they misfire on that kind of prompt (token ratio and readability on code). A prompt-injection attempt is left as written.

### The Local Checks

Free, local checks that every Optimizer submission goes through before it can reach the Validator. Most problems refuse the submission without a Validator call, and the exact reasons (e.g. `number dropped or changed: "150"`) go back to the Optimizer. Four kinds that often fire on rewrites that lost nothing (a dropped rule, a changed task, what the task acts on, a dropped question) don't refuse: the rewrite goes to the Validator with them as warnings, even if it only deleted filler, and the Validator decides. Without a Validator they refuse too.

- **Locks** (`agents/analysis/locks.py`): code blocks, inline code, URLs, quoted text, pasted material, numbers, rules (sentences with *must*, *never*, *always*, *do not*...) and numbered steps. A rule may be shortened (the explanation after "to prevent" or "because" can go), but negative rules must stay negative.
- **Tasks** (`agents/analysis/intent.py`): each thing the prompt asks for, and what it acts on.
- **Options** (`agents/analysis/vagueness.py`): "Maybe add tests" must stay optional; cutting "maybe" as filler would make it a requirement.
- **Style** (`agents/analysis/style.py`): the tone, wording, length, format and audience asked for.

Pasted material is what the prompt asks to be worked on: the text after "Pull the action items out of this transcript:", or after a first paragraph like "Rewrite this FAQ so each answer is under 40 words." and a blank line. It has to stay word for word, filler included, since editing it does the task instead of leaving it to the model ("Make this sentence more concise: ..." with the sentence already shortened). Only material the prompt points at ("this", "these", "the following", "below") counts, so an instruction list after "Rules:" stays editable, and a last line that only thanks the model may still go.

Style requirements asked more than once are one requirement. "Keep the tone professional. Make sure it sounds polished and businesslike." is told to the Optimizer as `tone: professional / polished / businesslike (asked 2 times, once is enough)`, and a rewrite may merge the repeats into "professional" but may not drop the tone or flip "not casual" to "casual".

The local checks only parse English, so a prompt in another language gets the free cleanup but never the AI pass.

### The Local Rewrite

The extension's default response (`agents/rewrite/local.py`). It deletes the greeting, the request wrapper and the closing thanks, word-for-word repeated sentences, extra blank lines and repeated punctuation, and shortens wordy phrases ("in order to" → "to"). "Please, could you kindly write a story? Thanks!" becomes "Write a story." Only the edges of a prompt or sentence are cut, and a wrapper only goes before a verb that clearly asks for something, so "Can you freeze cooked rice?" and "How do I say thank you in Japanese?" stay as they are. The result must pass the local checks above. The AI pass runs only when the person clicks "Make it clearer", and the free result is what comes back if no AI rewrite passes.

### Vague Prompts

`agents/analysis/vagueness.py` rates how vague a prompt is ("fix this" with nothing attached, "make it better") and suggests clarifying questions. The Optimizer never fills a gap with a guess: it keeps the prompt as vague as it was, or calls `ask_user`. The API takes the answers back (`answers` on the request) and works them into the rewrite. The extension shows the questions under a vague result with a field for each (`ClarifyingQuestions.tsx`). Answering sends the original prompt again with every answer so far: with an Anthropic API key the AI rewrite works them in, and without one the free pass adds them to the end of the prompt ("Make it clearer" can still work them in later). When the AI rewrite asks its own questions (`needsClarification`), they get the same fields.

### Token Counting and Cost

- **ChatGPT:** counted locally with `o200k_base` (`tiktoken`).
- **Claude:** counted with Anthropic's free `count_tokens` endpoint, falling back to a local estimate (the `o200k_base` count times 1.48, measured with `scripts/calibrate_claude_tokens.py`) if that call fails.
- **Decisions use the local count for both targets.** Every threshold (the rule checks, severity, which prompts reach the Optimizer) was tuned on `o200k_base`, so a Claude prompt is judged exactly like the same ChatGPT prompt. The target's own count is what the person is shown.
- **What a prompt costs** is shown in the popup at the input price the person sets in Settings.
- **What the pipeline costs** is recorded per Claude call, priced from `config/prices.yaml` (`agents/llm/calls.py`).
- **The audit's saved cost** (`estimatedCost`) is at the person's own rate, which the extension sends with each request (`inputTokenRate`), so it matches what the popup shows. Without one it's priced at `prices.yaml`'s `saved_token_model`, the same price the eval values saved tokens at.

### The Orchestrator

`agents/pipeline/orchestrator.py` (`runPipeline`) detects the prompt types, runs the Auditor, the vagueness report and the local rewrite, and decides whether the Optimizer runs at all. It doesn't for an injection attempt, a prompt that isn't English, one under 15 tokens, or one the rule checks pass as clean that's under 100 tokens. It hands the Optimizer a Validator to use inside its tool loop, and falls back to the free result if an API call fails or no rewrite passes. A rewrite the Validator rejected is never returned.

---

## Evaluation

The pipeline is measured on `evals/prompts.jsonl`: 1,000 labeled English prompts built by `scripts/build_eval_set.py` from hand-written sources in `evals/sources/` (filler, code, constraints, negation, pasted data, injection, vague prompts and more). Results are in `evals/results/` (one `.jsonl` per run plus a `.summary.json`).

- **`scripts/eval_baseline.py`** runs every case through the full pipeline (real Claude calls) and reports outcomes, tokens saved, Validator pass rates, Optimizer turns, latency and cost. `--answers N` also sends prompts to an answering model to measure what a rewrite does to the answer. Latest run, `phase7-edits`: 392 of 1,000 prompts changed (100 by the AI pass), 11.6% of all tokens saved, $0.084 of Claude calls for the whole set.
- **`scripts/calibrate_judges.py`** makes known-good and known-bad rewrites (dropped constraint, flipped negation, changed number, added requirement...) and measures how often each check catches the bad ones and wrongly rejects the good ones. `scripts/report_calibration.py` turns a run into a PDF. Latest run (`calibration-large-nli`, 298 pairs):

  | Check | Catches bad rewrites | Rejects good ones | Cost |
  | --- | --- | --- | --- |
  | Lock check alone (local) | 79% | 17% | free |
  | Validator alone (Haiku 5.5) | 88% | 3% | $0.04 |
  | The pipeline's gate (local checks, then the Validator; replayed with the current split) | 96% | 5% | $0.02 |
  | Independent judge (Opus 5.5, evals only) | 99% | 1% | $2.08 |
  | NLI cross-encoder (local, evals only) | 98% | 40% | free |
  | Embedding similarity (local, evals only) | 55% | 28% | free |
  | Jev (TypeSafe, evals only) | 98% | 21% | $0.01 |

---

## Project Structure

```
TokenWatching/
├── .github/
│   ├── workflows/
│   │   ├── ci.yml              # Pylint + pytest (Python 3.12–3.14), dashboard lint/build, extension build and packaging
│   │   ├── release.yml         # Tag v* → validates version, publishes GitHub Release with extension zip
│   │   └── validator-live.yml  # Live Validator tests against the real Claude API (manual / on main)
│   └── dependabot.yml          # Weekly dependency update PRs (pip, npm, Actions)
│
├── mcp_server/                 # MCP server (stdio): count_tokens, audit_prompt, clean_prompt, clarify_prompt
├── agents/                     # Agent pipeline (Python)
│   ├── orchestrator.py         # runPipeline(): types → Auditor → local rewrite → Optimizer (+ Validator) → result
│   ├── auditor.py              # Agent 1: token count, rule checks (filler, wordy phrases, textstat, spaCy), severity
│   ├── optimizer.py            # Agent 2: tool loop (submit_rewrite / use_local_rewrite / ask_user), savings
│   ├── validator.py            # Agent 3: structured verdict (what was lost, score 1-10, reason)
│   ├── edits.py                # Numbered sentences and the Optimizer's edits to them, applied locally
│   ├── local_rewrite.py        # Free rewrite (politeness, filler, repeats, wordy phrases) and the filler-only check
│   ├── locks.py                # Lock check: code, URLs, quoted or pasted text, numbers, rules, steps
│   ├── intent.py               # What the prompt asks for (task and object), and whether a rewrite changed it
│   ├── style.py                # Tone, wording, length, format and audience a rewrite must keep
│   ├── vagueness.py            # Vagueness report, clarifying questions, optional requests
│   ├── prompt_types.py         # Prompt types and their profiles (rules, pass score, skipped checks)
│   ├── sentences.py            # Shared sentence splitting and repair
│   ├── tokens.py               # Token counting per target (tiktoken / Claude count_tokens)
│   ├── llm_calls.py            # Records each Claude call's tokens, cost (config/prices.yaml) and latency
│   ├── hooks/orchestrator.py   # OrchestrationHooks: how the backend saves each stage
│   ├── tracing.py              # Optional LangSmith tracing for dev and eval runs (no-op without the dev dependency)
│   ├── testing_agent.py        # Scratch script for testing the Anthropic API connection
│   └── readme.md               # Agents progress log (decisions, bugs, fixes)
│
├── backend/                    # FastAPI API
│   ├── main.py                 # App entry point (uvicorn main:app)
│   ├── auth.py                 # Clerk token verification, CORS origins
│   ├── routes/                 # /orchestrator (POST and /ws), /prompts, /optimized-prompts, /prompt-w-optimized,
│   │                           # /audits, /validations, /contexts, /prompts/guest-prompt
│   ├── service/                # RunOrchestrator: runs the pipeline and saves every stage to Supabase
│   ├── repository/             # Supabase queries
│   └── schema/                 # Pydantic models
│
├── extension/                  # Chrome extension (MV3): React + TypeScript popup, built with Vite + @crxjs/vite-plugin
│   ├── manifest.json           # Extension manifest
│   ├── src/
│   │   ├── main.tsx, App.tsx   # Entry point (ClerkProvider, theming) and popup views
│   │   ├── content.ts          # Content script on ChatGPT / Claude.ai: reads and fills the chat box
│   │   ├── promptCapture.ts    # Finding the chat box and replacing its text
│   │   ├── orchestrator.ts     # WebSocket client for /orchestrator/ws
│   │   ├── autoApply.ts        # Optional fill of the result into the chat box
│   │   ├── api.ts, pricing.ts, settings.ts, promptDiff.ts, context.ts
│   │   ├── pages/              # Chatbox, History, Stats, Settings, Login
│   │   └── components/         # Navbar, PromptCost, ValidationScore, RemovedPromptText, ...
│   └── tests/                  # node --test unit tests
│
├── dashboard/                  # React + TypeScript (Vite), Clerk: currently the Google sign-in hand-off for the extension
│
├── evals/
│   ├── prompts.jsonl           # The 1,000-case eval set
│   ├── sources/                # Hand-written cases it's built from
│   └── results/                # Eval and calibration runs (.jsonl, .summary.json, .report.pdf)
│
├── scripts/
│   ├── run_pipeline.py         # Runs your own prompt through the pipeline (real Claude calls)
│   ├── build_eval_set.py       # Builds evals/prompts.jsonl from evals/sources/
│   ├── eval_baseline.py        # Runs the eval set and summarizes quality, calls and cost
│   ├── calibrate_judges.py     # Measures how well each check catches bad rewrites
│   ├── report_calibration.py   # PDF report of a calibration run
│   ├── judge.py, jev_judge.py, embed_judge.py, nli_judge.py   # Eval-only judges
│   ├── calibrate_claude_tokens.py   # Measures the Claude-to-o200k token ratio
│   └── package_extension.py    # Validates manifest.json and zips the extension
│
├── tests/                      # pytest: agents, backend (auth, CORS, access control, websocket), eval scripts
├── config/prices.yaml          # Per-model prices and cache/batch modifiers
├── Dockerfile                  # Backend image (Python 3.13, uvicorn, spaCy model and cmudict baked in, non-root user)
├── requirements.txt            # Runtime deps (anthropic, tiktoken, spacy, textstat, fastapi, supabase, ...)
├── requirements-dev.txt        # + pylint, pytest, langsmith, eval-only judges and report deps
├── requirements-embed.txt      # Eval-only local judges (sentence-transformers, pulls in torch)
├── pylintrc.toml               # Pylint config (CI fails below fail-under score)
├── pytest.ini                  # Pytest config (skips `live` tests unless run with -m live)
└── .env                        # Local secrets, never committed
```

## Running It

### Tests

```bash
pip install -r requirements-dev.txt
python -m spacy download en_core_web_sm   # English model for the Auditor and the local checks
python -m nltk.downloader cmudict         # word list textstat uses to count syllables
pytest              # offline tests only, no API key needed
pytest -m live      # live Validator tests (needs ANTHROPIC_API_KEY)
cd extension && npm test                  # extension unit tests
```

Without the spaCy model or `cmudict`, those checks are skipped with a warning and their tests are skipped, so the rest still runs. On macOS with the python.org Python, run `Install Certificates.command` (in the Python folder under Applications) first, or the `cmudict` download fails with `CERTIFICATE_VERIFY_FAILED`.

If `LANGSMITH_TRACING=true` is set in your environment, the tests send traces to LangSmith too. Unset it for test runs.

To run an agent file on its own, run it as a module from the repo root (e.g. `python -m agents.analysis.locks`). Running the file directly (`python agents/analysis/locks.py`) fails with `No module named 'agents'`. To try the whole pipeline on your own prompt (real Claude calls): `python scripts/run_pipeline.py "your prompt" [--target claude]`, or `--file prompt.txt`.

### Backend

The backend reads `.env` from the repo root:

| Variable | Used for |
| --- | --- |
| `ANTHROPIC_API_KEY` | The Optimizer, the Validator and Claude token counts (export it in the shell for the agents and scripts: they don't load `.env` themselves) |
| `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_PUB_KEY` | Supabase clients |
| `SUPABASE_SECRET_KEY` (or `SUPABASE_SERVICE_ROLE_KEY`) | The backend-only admin client (guest prompts) |
| `CLERK_JWKS_URL`, `CORS_ALLOWED_ORIGINS` | Optional: token verification and extra allowed origins |

```bash
cd backend && PYTHONPATH=.. uvicorn main:app --reload
# or with Docker, from the repo root:
docker build -t tokenwatching . && docker run -p 8000:8000 --env-file .env tokenwatching
```

### MCP server

```bash
claude mcp add token-watching -- "$PWD/.venv/bin/python" "$PWD/mcp_server/server.py"   # Claude Code, from the repo root
```

VS Code picks it up from `.vscode/mcp.json`. Claude Desktop and Cursor configs, the tools, and what each one costs: [mcp_server/README.md](mcp_server/README.md).

### Extension

```bash
cd extension && npm ci && npm run build    # then load extension/dist as an unpacked extension in Chrome
```

It talks to `VITE_API_URL` (default `http://127.0.0.1:8000`) and needs `VITE_CLERK_PUBLISHABLE_KEY`.

## Dependency Updates (Dependabot)

[Dependabot](https://docs.github.com/en/code-security/dependabot) checks weekly for newer versions of our dependencies and opens a PR for each update, including release notes. CI runs on these PRs like any other, so a breaking upgrade shows up before it's merged.

| Ecosystem      | Directory      | Notes                                                                |
| -------------- | -------------- | -------------------------------------------------------------------- |
| pip            | `/`          | Python packages in `requirements*.txt`                              |
| npm            | `/dashboard` | All dashboard updates grouped into a single `dashboard-deps` PR     |
| GitHub Actions | `/`          | Action versions in `.github/workflows/` (e.g. `actions/checkout`) |

Configured in [`.github/dependabot.yml`](.github/dependabot.yml). Review and merge these PRs like any other. Staying current keeps us off versions with known vulnerabilities and avoids a large catch-up upgrade later.

## Tech Stack

- **Agents:** Python 3.12+, Anthropic SDK (Claude Haiku 5.5 for the Optimizer and the Validator), `tiktoken` and Claude's `count_tokens` for token counting, spaCy and textstat for the local checks
- **Privacy:** Microsoft Presidio plus regex rules for secrets, masking private data before any Claude call and restoring it after
- **Observability:** OpenTelemetry with the GenAI semantic conventions (OTLP to Jaeger, Grafana, Datadog, Azure Monitor, LangSmith, ...), plus LangSmith and a local SQLite trace store for dev and evals
- **MCP:** Model Context Protocol server (official `mcp` Python SDK, stdio) exposing the pipeline as tools
- **Backend:** FastAPI (REST + WebSocket) serving the agent pipeline, Supabase (Postgres, row-level security), Clerk token verification
- **Extension:** Chrome Manifest V3, React 19 + TypeScript popup, Chart.js, built with Vite + `@crxjs/vite-plugin`
- **Auth:** Clerk (`@clerk/chrome-extension` in the extension, `@clerk/react` in the dashboard)
- **Dashboard:** React 19 + TypeScript (Vite), linted with oxlint
- **Evals:** Claude Opus 5.5 judge, DeepEval's JevEval (TypeSafe), local bge-m3 embeddings and DeBERTa NLI (sentence-transformers), matplotlib + reportlab reports
- **Testing & CI:** pytest (offline + live suites), node:test, pylint, GitHub Actions, Dependabot
- **Future Goals**

  - **Dashboard:** usage and savings views (Tailwind, Recharts)
  - **Deployment:** Railway/Render (backend), Vercel (dashboard)

---
