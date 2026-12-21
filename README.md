# Token Watching

**See what your prompts cost, and cut the filler for free, in the tools you already use.**

Token Watching is a Chrome extension for ChatGPT and Claude. A small chip above the chat box shows how many tokens your draft is and cleans it in place. The side panel shows the full picture: the token count, what the Auditor flagged, and a cleaned version with its filler cut, all with no LLM call. When you want a clearer prompt, "Make clearer" runs an AI rewrite on your own Anthropic API key. Free local checks and a second model then check that the rewrite still asks for the same thing.

![How a prompt moves through the pipeline](docs/pipeline-flow.gif)

---

## Team

| Name                   | Role                                                                       |
| ---------------------- | -------------------------------------------------------------------------- |
| Islam Asous            | Agents & Orchestrator                                                      |
| Maida Kucevic          | API & Data Layer (routes, DB, cost calc) & Data Analysis                   |
| Vincenzo Monterosso    | Integration & Infra (CORS, deployment, testing, error handling, user auth) |
| Alejandro Moya Ramirez | Frontend (extension UI/UX)                                                 |

---

## The Problem

With the fast emergence of AI Engineering, proper prompting is more important than ever. As teams adopt LLMs at scale, poorly written prompts burn through tokens, which in turn burns through the budget. Most teams have no visibility into which prompts are wasteful, no way to catch it in the moment, and no easy way to fix it without slowing people down.

## The Solution

Token Watching sits on top of the AI tools people already use (ChatGPT, Claude.ai). For each prompt it:

1. Counts its tokens the way the target model does
2. Cuts the filler for free: local edits that can't change what the prompt asks for, with no LLM call. Enter in the side panel, Clean on the in-page chip, or ⌥⇧K on the chat page
3. On request ("Make clearer", ⌘Enter), rewrites the prompt with an AI pass for a clearer, more direct prompt, and checks the rewrite still asks for the same thing (free local checks, then an AI Validator). The AI pass runs on the Anthropic API key you add in Settings. Secrets and personal data in the prompt (API keys, passwords, emails, phone numbers, card numbers) are swapped for placeholders on this machine before the AI pass sees them, and put back in the result
4. Lets you reply to the result: answer the questions it asks about a vague prompt, or say what to change, and it runs again with your reply. Files can be attached to a prompt: they're saved with it, and the AI pass is told their names (not their contents) so it keeps "this file" pointing at them
5. Optionally puts the result back into the chat box for you to review and send (off by default, in Settings)
6. Keeps every run in Activity: search it, open a prompt to see every stage of its runs, run a past prompt again, delete it, see your totals for a day, week, month or year (prompts sent, tokens and money saved), and see which audit issues come up most

The same tools work outside the browser too: an [MCP server](mcp_server/README.md) exposes token counting, the audit, the free cleanup and the AI rewrite (`clarify_prompt`) to Claude Desktop, Claude Code, VS Code / GitHub Copilot, Cursor and any other MCP client.

### What saves money, and what doesn't

The free cleanup is the cost feature. On the 1,000-prompt eval set it changes 444 prompts and cuts 12% of all prompt tokens (3,434 of 29,351), including a tone, length, wording or format asked twice, in about 16 ms of server time per prompt (41 ms at p95), with no LLM call.

The AI pass is offered for clarity, not as a saving. Its own Claude calls cost more than the extra tokens it removes beyond the free cleanup are worth: the same prompt would have to be sent about 17–33 times (at Opus 5.5 or Sonnet 5.5 input prices) to pay one pass back. And the prompt is a small part of what a send costs, since the answer is usually far longer: in our tests the prompt was 1–3% of a send's cost. Shorter prompts don't get shorter answers either. On 200 rewritten prompts answered by Sonnet 5.5, answers to filler-only cleanups stayed within noise (+11 tokens), but answers to AI rewrites grew by 84 tokens on average (95% CI +15 to +175), so sending an AI-rewritten prompt cost about $0.0008 more than sending the original, while the prompt itself saved about $0.00003. So the AI pass pays off in tokens only for prompts that get reused many times, like system prompts and templates. For a one-off chat message, its value is a clearer prompt.

---

## How It Works

```
Side panel or in-page chip on ChatGPT / Claude.ai
        │  content script reads the draft from the chat box
        ▼
  WebSocket /orchestrator/ws  (Clerk token, your API key for the AI pass, live stage updates)
        │
        ▼
  runPipeline ── prompt types ── Auditor (rule checks) ── vagueness report
        │
        ▼
  Local rewrite (free) ───────────────► result, with "Make clearer" offered when the AI pass could do more
        │
        │  "Make clearer" (optimizeFurther = true)
        ▼
  Agent 2: Optimizer ── submit_rewrite(edits) ──┐
        ▲                                       ▼
        │                       Local checks (locks, tasks, options, style)
        │ refused: every        Minimum saving (5 tokens and 2%)
        │ problem listed        Agent 3: Validator (skipped for filler-only edits)
        └───────────────────────────────────────┘
        │ accepted                  (up to 4 Optimizer turns and 2 Validator reviews;
        ▼                            if nothing passes, the free result is kept)
  Result + every attempt saved to Supabase → shown in the side panel (home, Activity)
```

The animation at the top walks one prompt through these stages. The Auditor and local-rewrite results in it are real output for that prompt. The Optimizer drafts and Validator verdicts are illustrative.

Every run is saved: the prompt, the run and its stages, the audit and its issues, each rewrite draft, each validation, and each Claude call with its tokens, cost and latency.

### The Agents

The Optimizer and the Validator use Claude Haiku 5.5. The Auditor no longer makes an LLM call of its own, and the Overseer never makes one: it runs offline and only re-runs the Validator to check a lesson.

| Agent                      | Role                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **1. The Auditor**   | Counts tokens for the target LLM and flags waste with free rule checks: politeness and filler (counted in removable tokens), wordy phrases with a shorter form, a length asked for twice in different words, extra blank lines, token-to-word ratio, readability (textstat), adverb padding and repeated sentences (spaCy). Never calls an LLM                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| **2. The Optimizer** | A tool-using agent. It sees the prompt as numbered sentences and replies with edits to them (delete or replace words), not a rewritten prompt, so it pays output tokens only for what changes and every sentence it doesn't name is kept byte for byte. It's given the Auditor's issues, the prompt type's rules and a list of what the prompt must keep. Three tools: `submit_rewrite`, `use_local_rewrite` (accept the free rewrite) and `ask_user` (clarifying questions for a vague prompt). A refused submission comes back with every problem listed, and it fixes them in the same conversation                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| **3. The Validator** | Compares the original and the rewrite and returns a structured verdict: what was lost, a score from 1 to 10, and a reason. Passes at 6 (7 for security and code prompts). Not called when a rewrite only deleted filler, or only deleted words it still says elsewhere                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| **4. The Overseer**  | Teaches the Validator from its mistakes, offline (`scripts/overseer/oversee.py`). It reads the Validator's saved verdicts on the labeled calibration pairs, groups the wrong ones (a missed added requirement, a rejected good dedupe...), and writes a lesson for the biggest group: a fixed rule and one labeled example. The lesson is kept only if the Validator, shown it, fixes mistakes in that group without lowering the held-out catch rate or raising its false alarms. Kept lessons (`config/lessons.jsonl`) are added to later Validator calls, at most two picked by word overlap, for a few hundred extra input tokens. `VALIDATOR_LESSONS=off` turns them off. Its Validator calls are capped (`--max-calls`, `--budget-usd`) and cached, and `--dry-run` makes none. Its free tools (list and inspect mistakes, generate more labeled pairs, read real verdicts, run the local judges) are an MCP server, `mcp_server/overseer.py`, so an agent such as Claude Code can decide what to look at. It runs daily on GitHub Actions (`.github/workflows/overseer-daily.yml`), learning from newly generated pairs and merging its own PR when every guard passes |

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

The extension's default response (`agents/rewrite/local.py`). It deletes the greeting, the request wrapper and the closing thanks, word-for-word repeated sentences, extra blank lines and repeated punctuation, and shortens wordy phrases ("in order to" → "to"). "Please, could you kindly write a story? Thanks!" becomes "Write a story." Only the edges of a prompt or sentence are cut, and a wrapper only goes before a verb that clearly asks for something, so "Can you freeze cooked rice?" and "How do I say thank you in Japanese?" stay as they are.

It also deletes a sentence that only repeats a tone, wording, length or format requirement another sentence already states (`consolidateRepeatedRequirements`): in "Make it funny. It must be under 500 words. Make it funny and lighthearted.", the first "Make it funny." goes. A sentence is cut only when every word in it is still asked for elsewhere, never the first sentence, and never when a sentence left behind would point back at it ("…too long either.").

The result must pass the local checks above. The AI pass runs only when the person clicks "Make clearer", and the free result is what comes back if no AI rewrite passes.

### Vague Prompts

`agents/analysis/vagueness.py` rates how vague a prompt is ("fix this" with nothing attached, "make it better") and suggests clarifying questions. The Optimizer never fills a gap with a guess: it keeps the prompt as vague as it was, or calls `ask_user`. The API takes the answers back (`answers` on the request) and works them into the rewrite. The side panel shows the questions as blanks placed on the words of the prompt they're about (`QuestionBlanks.tsx`, `clarify.ts`), with a reply box under the result (`ChatReply.tsx`) for answering them, skipping them, or saying what else to change. A reply sends the original prompt again with the conversation so far: with an Anthropic API key the AI rewrite works it in, and without one the free pass adds the answers to the end of the prompt ("Make clearer" can still work them in later). When the AI rewrite asks its own questions (`needsClarification`), they get the same blanks.

### Token Counting and Cost

- **ChatGPT:** counted locally with `o200k_base` (`tiktoken`).
- **Claude:** counted with Anthropic's free `count_tokens` endpoint, falling back to a local estimate (the `o200k_base` count times 1.48, measured with `scripts/calibrate_claude_tokens.py`) if that call fails.
- **Decisions use the local count for both targets.** Every threshold (the rule checks, severity, which prompts reach the Optimizer) was tuned on `o200k_base`, so a Claude prompt is judged exactly like the same ChatGPT prompt. The target's own count is what the person is shown.
- **What the pipeline costs** is recorded per Claude call, priced from `config/prices.yaml` (`agents/llm/calls.py`).
- **The audit's saved cost** (`estimatedCost`) is priced at `prices.yaml`'s `saved_token_model`, the same price the eval values saved tokens at.

### The Orchestrator

`agents/pipeline/orchestrator.py` (`runPipeline`) detects the prompt types, runs the Auditor, the vagueness report and the local rewrite, and decides whether the Optimizer runs at all. It doesn't for an injection attempt, a prompt that isn't English, one under 15 tokens, or one the rule checks pass as clean that's under 100 tokens. It hands the Optimizer a Validator to use inside its tool loop, and falls back to the free result if an API call fails or no rewrite passes. A rewrite the Validator rejected is never returned.

---

## Evaluation

The pipeline is measured on `evals/prompts.jsonl`: 1,000 labeled English prompts built by `scripts/build_eval_set.py` from hand-written sources in `evals/sources/` (filler, code, constraints, negation, pasted data, injection, vague prompts and more). Results are in `evals/results/` (one `.jsonl` per run plus a `.summary.json`).

- **`scripts/eval_baseline.py`** runs every case through the full pipeline (real Claude calls) and reports outcomes, tokens saved, Validator pass rates, Optimizer turns, latency and cost. `--answers N` also sends prompts to an answering model to measure what a rewrite does to the answer. `--judge N` has the Opus 5.5 judge check N rewrites for lost meaning. Latest run, `phase13`: 466 of 1,000 prompts changed (413 by the free cleanup, 53 by the AI pass), 24 vague prompts answered with questions, 4,305 of 29,351 tokens saved (15%), 99% of judged rewrites kept their meaning, $0.034 of Claude calls for the whole set, 3.1 s median latency when the AI pass runs. The free cleanup alone (`q1-free-consolidate`) saves 3,434 of those tokens.
- **`scripts/calibrate_judges.py`** makes known-good and known-bad rewrites (dropped constraint, flipped negation, changed number, added requirement...) and measures how often each check catches the bad ones and wrongly rejects the good ones. `scripts/report_calibration.py` turns a run into a PDF. Latest run (`calibration-large-nli`, 298 pairs):
  | Check                                                                                   | Catches bad rewrites | Rejects good ones | Cost  |
  | --------------------------------------------------------------------------------------- | -------------------- | ----------------- | ----- |
  | Lock check alone (local)                                                                | 79%                  | 17%               | free  |
  | Validator alone (Haiku 5.5)                                                             | 88%                  | 3%                | $0.04 |
  | The pipeline's gate (local checks, then the Validator; replayed with the current split) | 96%                  | 5%                | $0.02 |
  | Independent judge (Opus 5.5, evals only)                                                | 99%                  | 1%                | $2.08 |
  | NLI cross-encoder (local, evals only)                                                   | 98%                  | 40%               | free  |
  | Embedding similarity (local, evals only)                                                | 55%                  | 28%               | free  |
  | Jev (TypeSafe, evals only)                                                              | 98%                  | 21%               | $0.01 |

---

## Project Structure

```
TokenWatching/
├── .github/
│   ├── workflows/
│   │   ├── ci.yml              # Pylint + pytest (Python 3.12–3.14), dashboard lint/build, extension build and packaging
│   │   ├── release.yml         # Tag v* → builds the extension, checks the tag matches manifest.json, publishes a GitHub Release with the zip
│   │   ├── overseer-daily.yml  # Daily Overseer run: new labeled pairs, a lesson if it passes every guard, its own PR
│   │   └── validator-live.yml  # Live Validator tests against the real Claude API (manual / on main)
│   └── dependabot.yml          # Weekly dependency update PRs (pip, npm, Actions)
│
├── docs/pipeline-flow.gif      # The pipeline animation at the top of this README
├── mcp_server/                 # server.py: count_tokens, audit_prompt, clean_prompt, clarify_prompt (stdio)
│                               # overseer.py: the Overseer's free tools for an agent such as Claude Code
├── agents/                     # Agent pipeline (Python), one package per pipeline role (agents/README.md)
│   ├── pipeline/               # orchestrator.py: runPipeline(); hooks.py: how the backend saves each stage; results.py
│   ├── audit/                  # Agent 1, auditor.py: token count, rule checks (filler, wordy phrases, textstat, spaCy), severity
│   ├── rewrite/                # Agent 2, optimizer.py (tool loop); local.py (free rewrite); edits.py (numbered-sentence edits)
│   ├── validate/               # Agent 3, validator.py (structured verdict); lessons.py (the Overseer's lessons)
│   ├── analysis/               # What a rewrite must keep: locks, intent, style, vagueness, prompt_types
│   ├── text/                   # Shared primitives: sentence splitting, protected-span regexes, the spaCy model
│   ├── llm/                    # calls.py (Claude call records, prices); tokens.py (counting); redaction.py (private data)
│   ├── observability/          # Optional tracing: tracing.py dispatches to local.py (SQLite), otel.py, or LangSmith
│   ├── paths.py                # Repo locations (config/, evals/)
│   ├── COMMANDS.md             # Every command for running, testing and debugging the pipeline
│   └── docs/progress-log.md    # Agents progress log (decisions, bugs, fixes)
│
├── backend/                    # FastAPI API
│   ├── main.py                 # App entry point (uvicorn main:app)
│   ├── auth.py                 # Clerk token verification, CORS origins
│   ├── routes/                 # /orchestrator (POST and /ws), /prompts (list, details, delete), /optimized-prompts,
│   │                           # /prompt-w-optimized (history), /audits, /validations, /contexts (attachments and
│   │                           # their upload URLs), /users/stats
│   ├── service/                # RunOrchestrator: runs the pipeline and saves every stage to Supabase
│   ├── repository/             # Supabase queries
│   ├── schema/                 # Pydantic models
│   ├── util/                   # Shared helpers (decorators)
│   └── migrations/             # One-off SQL migrations, run in Supabase
│
├── supabase/
│   └── reference/              # The current schema: tables, RPC functions, views, and the Clerk webhook Edge Function
│
├── extension/                  # Chrome extension (MV3): React + TypeScript side panel, built with Vite + @crxjs/vite-plugin
│   ├── manifest.json           # Extension manifest (side panel, ⌥⇧O / ⌥⇧K commands)
│   ├── src/
│   │   ├── main.tsx, App.tsx   # Entry point (ClerkProvider, theming) and panel views
│   │   ├── background.ts       # Service worker: opens the side panel, runs the keyboard commands, cleans for the chip
│   │   ├── content.ts          # Content script on ChatGPT / Claude.ai: reads and fills the chat box
│   │   ├── chip.ts             # The token chip above the chat box (live estimate, Clean with Undo, ✦ opens the panel)
│   │   ├── promptCapture.ts    # Finding the chat box and replacing its text
│   │   ├── orchestrator.ts     # WebSocket client for /orchestrator/ws
│   │   ├── api.ts              # Backend calls; adds your Anthropic API key to "Make clearer" requests
│   │   ├── settings.ts         # Preferences (auto-apply, token chip) and the API key
│   │   ├── context.ts          # File attachments uploaded as context
│   │   ├── GoogleTab.tsx       # Google sign-in, run in its own tab
│   │   ├── autoApply.ts, clarify.ts, promptDiff.ts, promptDetails.ts, sessionTurns.ts, tokenEstimate.ts, ...
│   │   ├── hooks/              # useStats (/users/stats), useAuditIssueStats
│   │   ├── pages/              # Chatbox (home), Activity, Settings, Login
│   │   └── components/         # AuditFindings, ChatReply, QuestionBlanks, PipelineTrace, PromptDetails, AuditIssueChart, ...
│   └── tests/                  # node --test unit tests
│
├── dashboard/                  # React + TypeScript (Vite), Clerk: currently the Google sign-in hand-off for the extension
│
├── evals/
│   ├── prompts.jsonl           # The 1,000-case eval set
│   ├── sources/                # Hand-written cases it's built from
│   ├── training/               # Labeled pairs for training a local judge, kept separate from the eval set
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
│   ├── eval_gate.py            # What the Optimizer would have added for prompts the gate skips
│   ├── eval_hf_sample.py       # Stress-test sample from a large public prompt set
│   ├── traces.py               # Browses the local trace store
│   ├── build_training_set.py, build_nli_checks.py, train_nli_lora.py   # Training a LoRA adapter for the NLI judge
│   ├── dspy_validator.py       # Offline experiment: a DSPy-written Validator prompt
│   ├── overseer/               # oversee.py (the Overseer's loop) and tools.py (what the MCP server exposes)
│   └── package_extension.py    # Validates manifest.json and zips the whole build output (extension/dist)
│
├── tests/                      # pytest: agents, backend (auth, CORS, access control, websocket), eval scripts
│   ├── db/                     # Repository, orchestrator and RLS tests against a real Supabase test project
│   └── e2e/                    # Eval prompts through the extension's client code, backend and Supabase (tests/e2e/README.md)
├── config/
│   ├── prices.yaml             # Per-model prices and cache/batch modifiers
│   ├── lessons.jsonl           # The Overseer's kept lessons for the Validator
│   └── optimizer-lessons.jsonl # Lessons for the Optimizer
├── Dockerfile                  # Backend image (Python 3.13, uvicorn, spaCy model and cmudict baked in, non-root user)
├── requirements.txt            # Runtime deps (anthropic, tiktoken, spacy, textstat, fastapi, supabase, ...)
├── requirements-dev.txt        # + pylint, pytest, langsmith, eval-only judges and report deps
├── requirements-embed.txt      # Eval-only local judges (sentence-transformers, pulls in torch)
├── requirements-dspy.txt       # The DSPy experiment only (scripts/dspy_validator.py)
├── requirements-train.txt      # NLI judge training only (scripts/train_nli_lora.py)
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

The tests in `tests/db/` run against a separate Supabase test project with two Clerk test users. They need `TEST_SUPABASE_URL`, `TEST_SUPABASE_KEY`, `TEST_SUPABASE_PUB_KEY` and `CLERK_SECRET_KEY` in `.env`, are skipped without them, and refuse to run if the test URL is the same as `SUPABASE_URL`.

Without the spaCy model or `cmudict`, those checks are skipped with a warning and their tests are skipped, so the rest still runs. On macOS with the python.org Python, run `Install Certificates.command` (in the Python folder under Applications) first, or the `cmudict` download fails with `CERTIFICATE_VERIFY_FAILED`.

If `LANGSMITH_TRACING=true` is set in your environment, the tests send traces to LangSmith too. Unset it for test runs.

To run an agent file on its own, run it as a module from the repo root (e.g. `python -m agents.analysis.locks`). Running the file directly (`python agents/analysis/locks.py`) fails with `No module named 'agents'`. To try the whole pipeline on your own prompt (real Claude calls): `python scripts/run_pipeline.py "your prompt" [--target claude]`, or `--file prompt.txt`.

### Backend

The backend reads `.env` from the repo root:

| Variable                                                 | Used for                                                                                                                                                                                                                                                                                       |
| -------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ANTHROPIC_API_KEY`                                    | Claude token counts (without it they fall back to the local estimate). The extension's AI pass runs on the key each person adds in Settings, never this one. The scripts and evals do use it for the Optimizer and the Validator (export it in the shell: they don't load `.env` themselves) |
| `SUPABASE_URL`, `SUPABASE_KEY`, `SUPABASE_PUB_KEY` | Supabase clients                                                                                                                                                                                                                                                                               |
| `CLERK_JWKS_URL`, `CORS_ALLOWED_ORIGINS`             | Optional: token verification and extra allowed origins                                                                                                                                                                                                                                         |

```bash
cd backend && PYTHONPATH=.. uvicorn main:app --reload
# or with Docker, from the repo root:
docker build -t tokenwatching . && docker run -p 8000:8000 --env-file .env tokenwatching
```

### Database

The backend needs a Supabase project with the schema in `supabase/reference/`. Run `functions.sql`, then `tables.sql`, then `views.sql` in the Supabase SQL editor (the tables' triggers need the functions first). Then deploy `clerk-webhook.ts` as an Edge Function with `CLERK_WEBHOOK_SECRET` set, and add a Clerk webhook for `user.created`, `user.updated` and `user.deleted` that points at it, so signing up creates the user's row. [supabase/reference/README.md](supabase/reference/README.md) describes every table, the RPC functions and how access works.

### MCP server

```bash
claude mcp add token-watching -- "$PWD/.venv/bin/python" "$PWD/mcp_server/server.py"   # Claude Code, from the repo root
```

VS Code picks it up from `.vscode/mcp.json`. Claude Desktop and Cursor configs, the tools, and what each one costs: [mcp_server/README.md](mcp_server/README.md).

### Extension

```bash
cd extension && npm ci && npm run build    # then load extension/dist as an unpacked extension in Chrome
python scripts/package_extension.py       # optional: zip extension/dist for the Chrome Web Store
```

It talks to `VITE_API_URL` (default `http://127.0.0.1:8000`) and needs `VITE_CLERK_PUBLISHABLE_KEY`. Click the toolbar icon (or press ⌥⇧O) to open the side panel, and add your Anthropic API key in Settings to use "Make clearer". The free cleanup works without one.

To release, bump `version` in `extension/manifest.json` and push a matching tag (`git tag v1.0.5 && git push origin v1.0.5`). `release.yml` builds the extension with the `VITE_API_URL` and `VITE_CLERK_PUBLISHABLE_KEY` repository variables, checks the tag against the manifest, and attaches the zip to a GitHub Release.

## Dependency Updates (Dependabot)

[Dependabot](https://docs.github.com/en/code-security/dependabot) checks weekly for newer versions of our dependencies and opens a PR for each update, including release notes. CI runs on these PRs like any other, so a breaking upgrade shows up before it's merged.

| Ecosystem      | Directory      | Notes                                                                 |
| -------------- | -------------- | --------------------------------------------------------------------- |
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
- **Extension:** Chrome Manifest V3 side panel and content-script chip, React 19 + TypeScript, Chart.js, built with Vite + `@crxjs/vite-plugin`
- **Auth:** Clerk (`@clerk/chrome-extension` in the extension, `@clerk/react` in the dashboard)
- **Dashboard:** React 19 + TypeScript (Vite), linted with oxlint
- **Evals:** Claude Opus 5.5 judge, DeepEval's JevEval (TypeSafe), local bge-m3 embeddings and DeBERTa NLI (sentence-transformers), matplotlib + reportlab reports
- **Testing & CI:** pytest (offline + live suites), node:test, pylint, GitHub Actions, Dependabot
- **Deployment:** backend on Render (Docker image, secrets as environment variables); extension submitted to the Chrome Web Store (awaiting review) and downloadable from GitHub Releases
- **Future Goals**

  - **Dashboard:** usage and savings views (Tailwind, Recharts)

---
