# Token Watching

**See what your prompts cost, and cut the filler for free, in the tools you already use.**

Token Watching is a browser extension that supports you as you prompt. It shows a prompt's token cost in real time and
cuts its filler (greetings, request wrappers, closing thanks, repeated sentences) on the spot, for free and with no API
call, before you even hit enter. When you want a clearer prompt, one click ("Make it clearer") runs a 3-agent AI rewrite.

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

With the fast emergence of AI Engineering, proper prompting is more important than ever. As teams adopt LLMs at scale,
poorly written prompts burn through tokens, which in turn burns through the budget. Most teams have no visibility into which prompts are wasteful,
no way to catch it in the moment, and no easy way to fix it without slowing people down.

## The Solution

Token Watching sits on top of the AI tools people already use (ChatGPT, Claude.ai) and watches prompts as they're typed. For each prompt it:

1. Calculates the real-time token cost
2. Cuts the filler for free: local edits that can't change what the prompt asks for, returned at once with no API call
3. On request ("Make it clearer"), rewrites the prompt with an AI pass for a clearer, more direct prompt, and checks the
   rewrite still asks for the same thing (a free lock check, then an AI Validator)

### What saves money, and what doesn't

The free cleanup is the cost feature. On the 1,000-prompt eval set it cuts 7% of all prompt tokens, at no cost and in
under 100 ms.

The AI pass is offered for clarity, not as a saving. Its own Claude calls cost more than the extra tokens it removes
beyond the free cleanup are worth: the same prompt would have to be sent about 17–34 times (at Opus or Sonnet prices)
to pay one pass back. And the prompt is a small part of what a send costs, since the answer is usually far longer: in
our tests the prompt was 1–3% of a send's cost, and AI-rewritten prompts didn't get shorter answers (if anything,
longer ones). So the AI pass pays off in tokens only for prompts that get reused many times, like system prompts and
templates. For a one-off chat message, its value is a clearer prompt.

---

## How It Works

```
User types a prompt
        │
        ▼
  Content Script (detects prompt in ChatGPT/Claude.ai)
        │
        ▼
  Background Service Worker
        │
        ▼
  Backend Orchestrator (runPipeline)
        │
        ▼
  Agent 1: Auditor ──── no issues ────► original prompt returned
        │ issues
        ▼
  Agent 2: Optimizer ◄────────────────────┐
        │ rewrite                         │ rejected: the reasons are fed back
        ▼                                 │ (up to 3 attempts, then the
  Lock check (local, free) ── broken ─────┤  original prompt is returned)
        │ every lock kept                 │
        ▼                                 │
  Agent 3: Validator ──────── fail ───────┘
        │ pass
        ▼
   Saved to DB → shown in Extension Popup + Dashboard
```

### The Agents

| Agent                      | Role                                                                                                                                                                                                                                                                                       |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **1. The Auditor**   | Counts tokens for the target LLM, estimates cost, and flags waste. Rule checks first (filler words, extra blank lines, token-to-word ratio, readability with textstat, adverb padding and repeated sentences with spaCy), then a Claude Haiku review for long prompts the rules don't flag |
| **2. The Optimizer** | Rewrites the prompt to cut tokens while preserving intent. On a retry it sees each rejected rewrite and why it was rejected                                                                                                                                                                |
| **3. The Validator** | Compares the original and the rewrite and scores whether intent and requirements were preserved (1-10, pass at 6+)                                                                                                                                                                         |

### The Lock Check

A free, local check (`agents/locks.py`) that runs between the Optimizer and the Validator. It finds what a rewrite must keep: code blocks, inline code, URLs, quoted text, pasted material, rules (sentences with *must*, *never*, *always*, *do not*...) and numbered steps, and rejects any rewrite that drops or changes one, without paying for a Validator call. The exact reasons (e.g. `constraint dropped: "Always use parameterized queries..."`) go back to the Optimizer for its next attempt. A rule may be shortened (the explanation after "to prevent" or "because" can go), but negative rules must stay negative.

Pasted material is what the prompt asks to be worked on: the text after "Pull the action items out of this transcript:", or after a first paragraph like "Rewrite this FAQ so each answer is under 40 words." and a blank line. It has to stay word for word, filler included, since editing it does the task instead of leaving it to the model ("Make this sentence more concise: ..." with the sentence already shortened). Only material the prompt points at ("this", "these", "the following", "below") counts, so an instruction list after "Rules:" stays editable, and a last line that only thanks the model may still go.

The same check covers what the answer should be like (`agents/style.py`): its tone, wording, length, format and audience. "Keep the tone professional. Make sure it sounds polished and businesslike." is one requirement asked twice, so the Optimizer is told `tone: professional / polished / businesslike (asked 2 times, once is enough)`, and a rewrite may merge the repeats into "professional" but may not drop the tone or flip "not casual" to "casual".

### The Local Rewrite

The extension's default response. Two free shortcuts in `agents/local_rewrite.py` cut tokens without any API call, and the
AI pass runs only when the person clicks "Make it clearer" (the API's `optimizeFurther`):

- **Rule-based rewrite.** When the Auditor flags politeness and filler, the greeting, the request wrapper and the closing thanks are deleted locally ("Please, could you kindly write a story? Thanks!" becomes "Write a story."). Only the edges of a prompt or sentence are cut, and a wrapper only goes before a verb that clearly asks for something, so "Can you freeze cooked rice?" and "How do I say thank you in Japanese?" stay as they are. If the rewrite passes the lock check and the rule checks find nothing else, it's returned without calling the Optimizer or the Validator.
- **Filler-only edits skip the Validator.** If an Optimizer rewrite only deleted politeness and filler (same words, same order, nothing reworded), it can't have changed the request, so no Validator call is made.

### The Orchestrator

A lightweight pipeline controller (`agents/orchestrator.py`) that sequences the agents, runs the lock check, passes rejection reasons back to the Optimizer, and returns the original prompt if no rewrite passes within the retry limit.

---

## Project Structure

```
TokenWatching/
├── .github/
│   ├── workflows/
│   │   ├── ci.yml              # Lint, tests, dashboard build, extension packaging (PRs + main)
│   │   ├── release.yml         # Tag v* → validates version, publishes GitHub Release with extension zip
│   │   └── validator-live.yml  # Live Validator tests against the real Claude API (manual / on main)
│   └── dependabot.yml          # Weekly dependency update PRs (pip, npm, Actions)
│
├── agents/                     # Agent pipeline (Python)
│   ├── auditor.py              # Agent 1: token count, cost estimate, waste issues (rules, textstat, spaCy, Haiku review), severity
│   ├── optimizer.py            # Agent 2: rewrites the prompt to cut tokens, reports tokens/percent saved
│   ├── validator.py            # Agent 3: structured check that the rewrite preserves intent (what was lost, score 1-10)
│   ├── locks.py                # Local lock check: rejects rewrites that drop code, URLs, quoted or pasted text, rules or steps
│   ├── style.py                # Tone, wording, length, format and audience a rewrite must keep (repeats may merge)
│   ├── local_rewrite.py        # Free rewrite that deletes politeness/filler, and the filler-only check that skips the Validator
│   ├── orchestrator.py         # runPipeline(): Auditor → Optimizer → lock check → Validator, with retries
│   ├── tokens.py               # Shared token counting per target LLM (tiktoken / Claude count_tokens)
│   ├── tracing.py              # Optional LangSmith tracing for dev and eval runs (no-op without the dev dependency)
│   ├── testing_agent.py        # Scratch script for testing the Anthropic API connection
│   └── readme.md               # Agents progress log (decisions, bugs, fixes)
│
├── tests/
│   ├── test_auditor.py         # Offline unit tests for the Auditor (no API key needed)
│   ├── test_optimizer.py       # Offline unit tests for the Optimizer (fake Anthropic client)
│   ├── test_validator.py       # Offline unit tests for the Validator (fake Anthropic client)
│   ├── test_locks.py           # Offline unit tests for the lock check (with and without the spaCy model)
│   ├── test_style.py           # Offline unit tests for the style requirements (needs the spaCy model)
│   ├── test_orchestrator.py    # Offline pipeline tests with fake agents
│   ├── test_tokens.py          # Offline token counting tests
│   ├── test_cors.py            # Backend CORS tests
│   └── test_validator_live.py  # Live Validator tests (marked `live`, skipped by default)
│
├── extension/                  # Chrome extension (MV3): React + TypeScript popup, built with Vite + @crxjs/vite-plugin
│   ├── manifest.json           # Extension manifest
│   ├── index.html              # Popup HTML (mounts src/main.tsx)
│   └── src/
│       ├── main.tsx            # Entry point, ClerkProvider setup and theming
│       ├── App.tsx             # Popup views
│       ├── api.ts              # Calls to the backend (sends the Clerk token)
│       ├── content.ts          # Content script injected into ChatGPT / Claude.ai (prompt box detection)
│       ├── pages/              # Chatbox, History, Login, Stats
│       └── components/         # Navbar
│
├── dashboard/                  # Web dashboard: React + TypeScript (Vite), Clerk auth
│   └── src/
│
├── scripts/
│   ├── package_extension.py    # Validates manifest.json and zips the extension files
│   ├── build_eval_set.py       # Builds evals/prompts.jsonl (1,000 labeled cases) from evals/sources/
│   └── eval_baseline.py        # Runs the eval set through the pipeline and summarizes quality, calls and cost (--answers: what a rewrite does to the answer)
│
├── config/
│   └── prices.yaml             # Per-model pricing and modifiers (to be wired into cost estimates)
│
├── backend/                    # FastAPI API: routes, Supabase repository, Pydantic schemas
│   ├── main.py                 # App entry point (uvicorn main:app)
│   ├── auth.py                 # Clerk token verification
│   ├── routes/ repository/ schema/ service/
│
├── .env                        # Local secrets (API keys), never committed
│
├── Dockerfile                  # Container image for the backend (Python 3.13, uvicorn, non-root user)
├── .dockerignore               # Keeps secrets, extension, dashboard and node_modules out of the image
│
├── requirements.txt            # Runtime Python deps (anthropic, tiktoken, spacy, textstat, fastapi, supabase...)
├── requirements-dev.txt        # + pylint, pytest
├── pylintrc.toml               # Pylint config (CI fails below fail-under score)
├── pytest.ini                  # Pytest config (skips `live` tests unless run with -m live)
└── README.md
```

### Running the tests

```bash
pip install -r requirements-dev.txt
python -m spacy download en_core_web_sm   # English model for the Auditor and lock check
python -m nltk.downloader cmudict         # word list textstat uses to count syllables
pytest              # offline unit tests only
pytest -m live      # live Validator tests (needs ANTHROPIC_API_KEY)
```

Without the spaCy model or `cmudict`, those checks are skipped with a warning and their tests are skipped, so the rest still runs. On macOS with the python.org Python, run `Install Certificates.command` (in the Python folder under Applications) first, or the `cmudict` download fails with `CERTIFICATE_VERIFY_FAILED`.

To run an agent file on its own, run it as a module from the repo root (e.g. `python -m agents.locks`). Running the file directly (`python agents/locks.py`) fails with `No module named 'agents'`.

## Dependency Updates (Dependabot)

[Dependabot](https://docs.github.com/en/code-security/dependabot) checks weekly for newer versions of our dependencies and opens a PR for each update, including release notes. CI runs on these PRs like any other, so a breaking upgrade shows up before it's merged.

| Ecosystem      | Directory      | Notes                                                                |
| -------------- | -------------- | -------------------------------------------------------------------- |
| pip            | `/`          | Python packages in`requirements*.txt`                              |
| npm            | `/dashboard` | All dashboard updates grouped into a single`dashboard-deps` PR     |
| GitHub Actions | `/`          | Action versions in`.github/workflows/` (e.g. `actions/checkout`) |

Configured in [`.github/dependabot.yml`](.github/dependabot.yml). Review and merge these PRs like any other. Staying current keeps us off versions with known vulnerabilities and avoids a large catch-up upgrade later.

## Tech Stack

- **Agents:** Python 3.12+, Anthropic SDK (Claude Haiku 5.5 for the Auditor's review, Claude Sonnet 5.5 for the Optimizer, Claude Sonnet 4.6 for the Validator), `tiktoken` and Claude's `count_tokens` for token counting, spaCy and textstat for the rule-based checks, `python-dotenv`
- **Backend:** FastAPI serving the agent pipeline, Supabase (Postgres), Clerk token verification
- **Extension:** Chrome Manifest V3, React 19 + TypeScript popup, built with Vite + `@crxjs/vite-plugin`
- **Auth:** Clerk (`@clerk/chrome-extension` in the extension, `@clerk/react` in the dashboard)
- **Dashboard:** React 19 + TypeScript (Vite), linted with oxlint
- **Testing & CI:** pytest (offline + live suites), pylint, GitHub Actions, Dependabot
- **Future Goals**

  - **Dashboard:** Tailwind, Recharts
  - **Deployment:** Railway/Render (backend), Vercel (dashboard)

---
