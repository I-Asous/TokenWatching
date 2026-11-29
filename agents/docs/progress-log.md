# Agents — Progress Log

This log tracks what's been built in `agents/`, why specific decisions were made, and bugs encountered along the way (and how they were fixed). Keep this updated as agents are built — it doubles as documentation for the team and as notes for the final write-up. Entries from before 11/22/2026 may name files by their old flat names (`auditor.py`, `llm_calls.py`); `agents/README.md` maps them to the current packages.

---

## Agent 1 — Auditor (`audit/auditor.py`)

### Status: Issues come back as structured findings placed on the Optimizer's sentence numbers, and severity rates what could be cut (11/15/2026). Core logic working. Rule checks now include textstat readability and spaCy grammar checks (10/18/2026). `llmReview()` reworked: structured reply, error handling, caching, `claude-haiku-5-5` (10/14/2026)

### What it does

Takes a single user-submitted prompt and returns:

- Token count, as the target LLM (`chatgpt` or `claude`) tokenizes it. Counting now lives in `tokens.py` (see the Token counting section); `auditPrompt(prompt, target)` passes the target through
- Estimated dollar cost: at the person's own rate when the extension sends one (`inputTokenRate`, USD per 1K tokens), otherwise at `config/prices.yaml`'s `saved_token_model` input price (`llm_calls.promptTokenPrice`). The flat $0.003 per 1K default was replaced 11/12/2026
- A list of flagged waste issues (rule-based checks, escalates to an LLM review only when the prompt is long and no rule-based issues were actually found)
- A severity rating (`Low` / `Medium` / `High`): how much of the prompt the cuttable findings could save (`removableTokens`), see below
- `findings`: the same issues as `AuditFinding`s, each with its kind, whether a rewrite can cut it, an estimated saving and spans placed on the sentence numbers the Optimizer edits by

### To test: pytest tests/test_auditor.py -v

The spaCy checks need the English model: `pip install -r requirements.txt` then `python -m spacy download en_core_web_sm`. Without it the spaCy checks are skipped (a warning is logged) and their tests are skipped. The reading ease check needs NLTK's `cmudict` (textstat uses it to count syllables): `python -m nltk.downloader cmudict`. Without it that one check is skipped with a warning. On macOS with the python.org Python, run `Install Certificates.command` from the Python folder in Applications first, or the download fails with `CERTIFICATE_VERIFY_FAILED`.

### Design decisions

- **Tiered analysis (rule-based first, LLM only when needed):** since Agent 1's whole job is flagging wasted tokens, it shouldn't itself waste tokens doing so itself. Cheaper, deterministic checks run first (token-to-word ratio, removable politeness/filler tokens, excessive blank lines). The LLM review only fires if the prompt has at least `LLM_REVIEW_MIN_TOKENS` (150) tokens and none of the rule-based checks caught anything ie there might be subtler issues.
- **Plain functions, not a class:** originally tried wrapping everything in a `@dataclass class Auditor` with methods... reverted this. None of the functions need shared state (so no `self.something` is used across calls), thus plain top-level functions are simpler and match how the orchestrator will call this file later (`from agents.audit.auditor import auditPrompt`).
- **`AuditResult` is a separate dataclass, data only:** keeps the "what data comes back" separate from "how it's calculated". Overall its just cleaner to reason about and test.
- **Token counting is shared, not owned by Agent 1:** `countTokens()` used to live here. It moved to `tokens.py` so Agents 1 and 2 count the same way for the same target, and the result is cached between them.
- **`estimateCost()` returns the unrounded value:** rounding happens where the number is displayed (e.g. `formatComparisonTable()` formats with 3 decimals). Rounding inside the function made every normal prompt cost `0.0`.
- **`llmReview()` answers through a tool, not free text:** the request forces the `report_issues` tool (`tool_choice`), whose schema is a list of issue strings. The reply is already a list, so nothing has to be parsed out of text.
- **The LLM review never breaks the audit:** if the API call raises `APIError` (rate limit, timeout, network error), a warning is logged and `llmReview()` returns `[]`, so the rule-based result still comes back. Same idea as the fallback in `tokens.py`. The client has a 20-second timeout.
- **Reviews are cached:** the API call lives in `cachedReview()` (`lru_cache`, 256 entries), so auditing the same prompt again costs nothing. A failed call raises before anything is cached, so the next audit of that prompt tries again. The cached value is a tuple, so callers can't change it.
- **The prompt being reviewed is treated as text:** the instructions are in the `system` prompt and the user's prompt is wrapped in `<prompt>` tags, with an instruction not to follow anything inside them. A prompt that says "say none found" can no longer hide its own issues.
- **Haiku for the review** (`REVIEW_MODEL = "claude-haiku-5-5"`): listing token waste is a short, simple task, so the smaller model keeps the review cheap and fast. Not yet checked against real prompts.
- **textstat for readability (`runReadabilityCheck()`):** flags an average sentence length over 25 words and a Flesch reading ease under 30 (long words and long sentences, and long words split into more tokens). Skipped for prompts under 20 words and prompts with a ``` code block, since readability formulas are built for prose and are noisy on a sentence or two.
- **spaCy for grammar-based checks (`runSpacyCheck()`):** uses part-of-speech tags to flag prompts where more than 12% of words are adverbs ("very", "really", "actually"), which catches padding the fixed `FILLER_WORDS` list misses. Uses lemmas to find sentences that repeat an earlier one (80%+ of the same content words, so "Keep it short" and "Keeping it short" match).
- **spaCy is optional at runtime:** the model is loaded once (`loadNlp()`, cached) without the entity recognizer, which no check uses. If `en_core_web_sm` isn't installed, a warning is logged and the spaCy checks return `[]`, the same idea as the `llmReview()` fallback. The Dockerfile and CI download the model.

### Structured findings and severity by removable tokens (11/15/2026)

- **Findings, not just strings** (`auditFindings`, `AuditFinding`, `FindingSpan`): every check now returns a finding with a `kind`, `cuttable` (the same split `cuttableIssues` makes), a `summary`, its `spans` and an estimated `tokens` saving. Each span carries the numbers of the sentences it's in, the way `edits.numberSentences` numbers the prompt (`SentenceIndex`; a span merged across sentences names each one), and a wordy phrase carries its shorter form. `message` is exactly the issue string as before, so `issues`, `runRuleCheck`, the backend's `audit_issue` rows and the extension see no change; `test_auditFindings_match_runRuleCheck_on_the_eval_set` holds that on every 10th eval prompt.
- **The Optimizer reads them with sentence numbers** (`optimizer.renderFinding`): "About 19 of 57 tokens are politeness...: [1, 2] 'Hi there! I hope you're doing well.'; [3] 'I was wondering if you could'". Its edits name a sentence number, so it no longer has to search for each phrase. Up to `MAX_SPANS_PER_FINDING` spans per finding (8, against the display's 4). The cached system prompt is unchanged. Not yet measured with an LLM eval run: compare refusals for unappliable edits (`REFUSAL_UNAPPLIABLE`) and turns per run against phase9.
- **Severity is what could be cut** (`determineSeverity(removableTokens, totalTokens, cuttable)`): `Low` with no cuttable finding, `High` at `HIGH_REMOVABLE_TOKENS` (20) or `HIGH_REMOVABLE_SHARE` (25%, with at least 5 tokens), `Medium` otherwise. It used to count tokens and issues: any prompt over 800 tokens was `High`, and three style notes with nothing to cut were `High` too. On `evals/prompts.jsonl`, prompts labelled "unchanged" rated Medium or High fell from 81 (15%) to 18 (3%), and "optimize" prompts rated High rose from 5 to 196 (47%). The 18 are mostly prompts that are mostly filler but left alone for another reason (an injection attempt, a prompt under the Optimizer's length gate). `removableTokens` sums the filler, wordy-phrase and repeated-sentence estimates, capped at the prompt; a repeated requirement has no estimate.
- **Still blind to off-topic small talk** ("My coffee just went cold while I was trying to figure this out."): 72 "optimize" prompts are `Low`, and `scripts/eval_gate.py` found these are where the gate leaves the most behind (hedging: 41 of 60 improved when forced).

### Bugs encountered + fixes

| Bug                                                                                 | Cause                                                                                                                                                                                                                                                                          | Fix                                                                                                                                                                                                                                                                             |
| ----------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `NameError: name 'AuditResult' is not defined`                                    | Function return type was annotated`-> AuditResult`, but the dataclass was actually named `Auditor` at the time (naming mismatch from an earlier refactor)                                                                                                                  | Renamed the dataclass to`AuditResult`, defined it before any function references it                                                                                                                                                                                           |
| `TypeError: AuditResult.__init__() got an unexpected keyword argument 'severity'` | `auditPrompt()` was updated to pass `severity=severity` into `AuditResult(...)`, but the `AuditResult` dataclass definition hadn't been updated to include a `severity` field yet so edits were made in one place but not the other                                  | Added`severity: str = "Low"` as a field on `AuditResult`                                                                                                                                                                                                                    |
| Would-be`ZeroDivisionError` on empty prompt input                                 | `if word_count > 0 or (token_count / word_count) > 1:` — used `or` instead of `and`. With `or`, Python still evaluates the division even when `word_count` is 0, since the check doesn't short-circuit the way `and` does                                         | Changed`or` → `and`. Now if `word_count` is 0, Python short-circuits and never evaluates the division — no crash, and the ratio check also works correctly (previously `or` made the condition nearly always `True`, so the check wasn't really filtering anything) |
| Would-be`NameError: name 'llm_review' is not defined`                             | `auditPrompt()` called `llm_review(prompt)` (snake_case), but the function was actually defined as `llmReview` (camelCase) — naming drift between edits                                                                                                                 | Corrected the call site to`llmReview(prompt)`, matching the actual function name                                                                                                                                                                                              |
| `estimatedCost` was `0.0` for almost every prompt                               | `estimateCost()` rounded to 3 decimals, and a single prompt costs a fraction of a cent (any prompt under about 170 tokens rounded to $0.000)                                                                                                                                 | Removed the rounding. The function returns the raw value (30 tokens → `0.00009`) and callers round when they display it                                                                                                                                                      |
| The rate parameter's name didn't match the math                                     | It was called `rate_per_100k`, but the function divides by 1,000 and the default `0.003` is a per-1K rate. Changing the divisor to 100,000 to match the name made costs 100x too low and failed `test_estimateCost_scales_with_tokens` (1M tokens gave $0.03, not $3.00) | Kept the divisor at 1,000 and renamed the parameter to `rate_per_1k`                                                                                                                                                                                                          |
| An API error in the LLM review crashed the whole audit                              | `llmReview()` called `client.messages.create()` with no `try`, so a rate limit or network error raised out of `auditPrompt()` and the pipeline                                                                                                                         | Catch `APIError`, log a warning, and return `[]`. The audit still returns its rule-based issues                                                                                                                                                                             |
| Preamble lines became issues, and real issues could be dropped                      | Every non-empty line of the free-text reply was an issue (including "Here are the issues:"), and the whole reply was thrown away if "none found" appeared anywhere in it                                                                                                       | The reply comes back through the `report_issues` tool as a list, so there is no text to parse                                                                                                                                                                                 |
| A prompt could steer its own review                                                 | The prompt was pasted under `PROMPT:` in the same message as the instructions                                                                                                                                                                                                | Instructions moved to `system`, and the prompt is wrapped in `<prompt>` tags with an instruction to treat it only as text                                                                                                                                                   |
| `NameError: name 'lru_cache' is not defined` when collecting tests                | The `@lru_cache` decorator was added before its import, so importing `auditor.py` (and `orchestrator.py`, which imports it) failed                                                                                                                                       | Added `from functools import lru_cache`                                                                                                                                                                                                                                       |
| `LookupError: Resource cmudict not found` in the textstat tests                   | textstat 0.7.13 counts syllables with NLTK's `cmudict` and downloads it on first use. On macOS the python.org Python had no SSL certificates, so the download failed silently and loading the list raised                                                                    | `runReadabilityCheck()` catches `LookupError` and skips only the reading ease check. Docker and CI download `cmudict` up front; locally run `Install Certificates.command`, then `python -m nltk.downloader cmudict`                                                  |

### Known limitations / things to revisit

- ~~Cost estimate uses a flat hardcoded rate. `config/prices.yaml` now exists but nothing reads it, and it has no entry for `claude-sonnet-5-5` yet~~ **Fixed (11/12/2026).** `estimateCost()` uses the person's rate from the extension, or `prices.yaml`'s `saved_token_model` price, so the saved audit cost matches what the popup shows and what the eval values a saved token at
- ~~Token counts are `tiktoken`-based estimates, not exact for Claude models~~ **Fixed.** With `target="claude"`, counts come from Anthropic's `count_tokens` endpoint (see the Token counting section). ChatGPT counts use `o200k_base` instead of the older `cl100k_base`
- Naming convention is currently a mix of `camelCase` and `snake_case`,  worth standardizing (team decision) before this gets much bigger
- ~~Open bug: token-to-word ratio check over-flags~~ **Fixed.** The threshold was `> 1`, but normal English averages ~1.3 tokens/word, so almost every prompt got flagged (e.g. `"What is the capital of France?"` → 7 tokens / 6 words → flagged), and severity was almost never `Low`. Raised it to `> 1.6` (a bit above the ~1.3 average) and removed the `xfail` marker from the clean-prompt test. 1.6 is still a guess, so it's worth gathering real prompt data to tune it
- `llmReview()` isn't covered by tests yet. It was checked by hand with a fake client (issues come back as a list, a repeated prompt uses the cache, an API error returns `[]` and isn't cached), but that should become offline tests using the same fake-client pattern as the optimizer tests
- The new `llmReview()` hasn't been run against the real API, so the quality of `claude-haiku-5-5`'s reviews is unchecked
- ~~**Filler words are matched as substrings:** `text.lower().count(w)` counts "just" inside "adjust"~~ **Fixed (10/14).** `FILLER_RE` matches whole words only. "best" in "find the best algorithm" is still counted, since it is a whole word
- **textstat and spaCy thresholds are guesses** (25 words per sentence, reading ease 30, 12% adverbs, 80% repeat overlap). Same as the 1.6 ratio, they should be tuned on real prompts
- **textstat and spaCy only understand English:** Flesch scores and `en_core_web_sm` tags are wrong for other languages (e.g. the Spanish edge case)
- **More rule-based issues means fewer LLM reviews:** the LLM review only runs when no rule-based issue was found, and the new checks find more of them
- **Deployment size:** spaCy and its small English model add roughly 100 MB to the Docker image
- **The token-to-word ratio check also fires on code, URLs and non-English text**, which naturally have more tokens per word. Those are the prompts the Optimizer should touch least
- ~~**Short wordy prompts are never optimized:** under 500 tokens the LLM review doesn't run, so a prompt with fewer than 3 filler hits gets no issues and the pipeline returns it as-is~~ **Fixed (10/27).** The filler check now estimates how many tokens a rewrite could cut (`estimateRemovableTokens()`): politeness *phrases* ("could you kindly help me", "thank you so much", "I was wondering if") and filler words, outside code blocks and optional sentences, counted locally with `o200k_base`. A prompt is flagged at 5 removable tokens, or at 15% of the prompt with at least 3, and the issue names the spans so the Optimizer knows what to cut. The dragon prompt now flags 11 of 20 tokens; "Please explain TCP vs UDP" (1 token) still isn't flagged. The LLM review now starts at 150 tokens instead of 500. The thresholds are guesses, to tune on real prompts
- ~~**`llmReview()` turns every non-empty line of the reply into an issue**, including a preamble line like "Here are the issues:". It still uses `claude-sonnet-4-6`~~ **Fixed (10/14).** The reply comes back as a list through the `report_issues` tool, and the review uses `claude-haiku-5-5`
- `severity` doesn't change what the pipeline does, but it's saved and shown in the popup's details and History

### Tests (`tests/test_auditor.py`)

Offline unit tests. They need no API key and never call Claude. Run from the repo root with `pytest` (`pytest.ini` puts the repo root on the path, so tests import the agents as `from agents.audit import auditor`).

| Test                                                     | Checks                                                                        |
| -------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `test_countTokens_counts_nonempty_text`                | Non-empty text gives > 0 tokens, empty string gives 0                         |
| `test_estimateCost_scales_with_tokens`                 | Cost is 0 for 0 tokens and $3.00 for 1M tokens                                |
| `test_runRuleCheck_flags_filler_words_and_blank_lines` | Filler words and`\n\n\n` are both flagged                                   |
| `test_flags_excessive_blank_lines`                     | 2 newlines in a row are fine, 3+ get flagged                                  |
| `test_runRuleCheck_clean_prompt_has_no_issues`         | A short, direct prompt has no issues (passes now that the ratio bug is fixed) |
| `test_determineSeverity_thresholds`                    | Low without a cuttable finding; High at 20 removable tokens or 25% of the prompt |
| `test_auditFindings_*`                                 | Spans are placed on the Optimizer's sentence numbers; wordy phrases carry their short form; messages equal `runRuleCheck` on the eval set |
| `test_runReadabilityCheck_flags_long_sentences`        | A 36-word run-on sentence is flagged as long                                  |
| `test_runReadabilityCheck_skips_short_text_and_code`   | Prompts under 20 words and prompts with a code block are skipped              |
| `test_runSpacyCheck_flags_repeated_sentences`          | A sentence said twice is flagged as a repeat (needs the spaCy model)          |
| `test_runSpacyCheck_flags_adverb_heavy_text`           | An adverb-heavy prompt is flagged, a plain one isn't (needs the spaCy model)  |
| `test_runSpacyCheck_without_model_returns_no_issues`   | Without the model the spaCy checks return `[]` and the rest still runs      |

## CI/CD (9/23/2026)

Replaced the old pylint-only workflow (which was failing on every PR at a 5.61/10 score) with a full pipeline. Details for the agents side:

- **CI (`.github/workflows/ci.yml`)** runs on every PR and push to `main`: pylint + `pytest` on Python 3.12/3.13/3.14, plus separate jobs for the dashboard (lint + build) and the extension (manifest check + zip packaging)
- **Pylint gate:** `pylintrc.toml` sets `fail-under = 4.0` (lowered from 8.0; the current score is about 6.2), so CI passes today but fails if code quality drops. Raise this as the existing warnings in `auditor.py` are cleaned up (missing docstrings, trailing whitespace, and the `"""..."""` comment blocks above functions, which pylint flags as `pointless-string-statement`. Moving them *inside* the function as docstrings fixes both)
- **Dev dependencies:** `pip install -r requirements-dev.txt` installs the runtime deps plus `pylint` and `pytest`
- **Validator (Agent 3):** `tests/test_validator.py` runs offline in CI with a fake client (same pattern as the optimizer tests). `tests/test_validator_live.py` calls the real API to check the validator still passes a filler-only rewrite and fails one that drops a constraint. These tests are marked `live`, are skipped by default (`pytest.ini` sets `-m "not live"`), and run in `.github/workflows/validator-live.yml` on manual dispatch or when `agents/validate/validator.py` changes on `main`. That workflow needs the `ANTHROPIC_API_KEY` repo secret. To run them locally: `pytest -m live`
- **Releases:** bump `version` in `manifest.json`, then push a matching tag (`git tag v1.1 && git push origin v1.1`), and a GitHub Release with the extension zip is created automatically

## Agent 2 — Optimizer (`rewrite/optimizer.py`)

### Status: Two refusals for the same reason end the run, and a prompt sent only for the Optimizer's own look gets 2 turns (11/15/2026, not yet confirmed with an LLM eval run). Submits edits to numbered sentences instead of a full rewrite (11/10/2026, eval `phase7-edits`). Thinking off, and the minimum saving stated in the message up front (11/4/2026, not yet confirmed with an eval run). Moved to `claude-haiku-5-5` (11/4/2026). The Validator and the minimum saving now run inside the tool loop, so the model revises after a Validator rejection in the same conversation (11/3/2026). Tool-using agent since 10/30/2026. Earlier: structured outputs, worked examples, edge-case hardening (10/4/2026)

### Tool loop (10/27/2026, reduced 10/30/2026, Validator moved in 11/3/2026)

The Optimizer used to make one structured-output call. Its rewrite was only checked afterwards, in the orchestrator, and a failure cost a whole retry. Now `callOptimizerLLM()` runs a manual tool-use loop with one tool:

- `submit_rewrite(...)` takes edits to the prompt's numbered sentences (since 11/10/2026, see "Edits instead of a full rewrite" below) and ends the loop once accepted. `findSubmissionProblems()` checks a changed rewrite, cheapest first, and a failing one is refused (`is_error`) with the reasons, so the model fixes it and submits again:
  1. `findRewriteProblems()` (`findBrokenLocks` + `findIntentChanges` + `findDroppedOptions` + `findDroppedStyle`)
  2. The saving, with the target's tokenizer, against `minTokensSaved` / `minPercentSaved` (the orchestrator passes `MIN_TOKENS_SAVED` / `MIN_PERCENT_SAVED`, or 0 with answers, which refuses only a longer rewrite). The refusal gives the measured saving, so the model can cut more or submit unchanged. Since 11/4 the message also states the bar before the first submission: the prompt's token count and the fewest tokens a changed rewrite must cut (`tokensToSave()`, the larger of the two minimums). The model can't count tokens, so before this it learned the bar only from refusals, one turn each: in the phase3 eval `multi-translate` spent 3 turns on them and saved nothing, and 16 Optimizer runs took 25 turns
  3. `validate`, when the caller passes one: the orchestrator's `SubmissionValidator`, which runs the Validator (or passes a filler-only edit without it). A failed verdict is refused with the Validator's reasoning and how many reviews are left. At most `MAX_VALIDATIONS = 2` per run; once they're all used and the last failed, the loop stops
- A submission identical to the prompt counts as unchanged, so it never spends a validation
- Two refusals for the same reason end the run (11/15/2026, `MAX_REFUSALS_OF_A_KIND = 2`), counted per run on `ToolContext.refusals` whether they come in a row or not. The reasons (`REFUSAL_KINDS`): invalid input, edits that can't be applied, the local checks, too small a saving, the reviewer, and a tool the run doesn't offer. The run returns the same fallback as one out of turns. In phase9, 10 of 125 Optimizer runs used all 4 turns on refusals without one Validator call (40 of 176 turns, 4.9-9.1 s each) and all ended unchanged or with the local rewrite; only 2 runs were accepted on turn 3 and none on turn 4. Two reviewer refusals were already the end of a run (`MAX_VALIDATIONS`)
- `optimizePrompt(maxTurns=...)` lowers the turn cap for one run (never above `MAX_TOOL_TURNS`). The orchestrator passes `MAX_TURNS_FOR_A_LOOK = 2` for a long prompt sent only for the Optimizer's own look (no cuttable issue flagged, no answers): in phase9 those were 13 of 125 Optimizer runs but 35 of 176 turns, for 120 of the 1,318 tokens the Optimizer saved
- A look ends on its first too-small saving (11/27/2026, `orchestrator.LOOK_REFUSAL_LIMITS`, through `optimizePrompt(refusalLimits=...)` / `ToolContext.refusalLimits`), not the second. In phase11 the 17 look runs were 14% of Optimizer runs but 22% of its spend for 10% of its extra saving, with 12 saving nothing; 14 took both turns. A replay (with each tool result logged) showed why: 5 first submissions saved 1-3 tokens, and the second turn then submitted no edits (3), fell short again (1) or reached exactly the 5-token minimum (1). Replaying the same 14 prompts with the limit: 17 -> 12 turns, 5 tokens lost (`hlg-job-description`). Second turns after a reviewer refusal are unchanged (`hlg-spec-repeats`). Dropping the look path instead would cut 22% of spend but lose real long-prompt wins (`hlg-backstory-rambling`, `hlg-spec-repeats`)
- The model-swap warning (11/27/2026): `OPTIMIZER_THINKING = disabled` and `OPTIMIZER_TOOL_CHOICE = any` are Haiku 5.5 settings. Sonnet 5.5 and Opus 5.5 reject both with a 400, so going back to Sonnet is not a one-line change. `test_model_accepts_thinking_and_tool_choice` fails for a combination the API rejects, and for a model it has no rules for
- **Shorter prompts get longer answers (phase12 `--answers 200`, 11/27/2026, Sonnet 5.5 answering at effort low).** Rewrites saved 14.3 input tokens a send ($0.00003) but answers grew +26.7 output tokens (95% CI +3.9 to +52.6), so a send cost +$0.000238 more (CI +$0.000012 to +$0.000497); input is 1.7% of a send's cost. Split by outcome: filler-only rewrites (n=158) +11 output tokens, within noise; Optimizer rewrites (n=42) +84 (CI +1.6 to +167), +$0.000809 a send against $0.00003 saved. phase5 (n=50) pointed the same way but its CI included 0. Length isn't quality, and this doesn't say which answer is better, but savedValueUsd and breakEvenSends assume the answer costs the same, which doesn't hold for LLM rewrites
- **A requirement asked twice is cut for free (11/29/2026, `local.consolidateRepeatedRequirements`, in `localEdits` after word-for-word repeats).** A sentence that only repeats a tone, wording, length or format requirement another sentence states is deleted when every word in it is still asked for by the other repeating sentences, a word of a style group the rest still asks for, or a framing word (`REQUIREMENT_FRAME_WORDS`), and the prompt without it passes `findRewriteProblems`. The one with fewer style words goes, never the first sentence, and none when a sentence left would point back at nothing ("…too long either."). Free pass on the 1,000 curated prompts (`q1-free` -> `q1-free-consolidate`): 3,131 -> 3,434 tokens saved, 397 -> 444 prompts changed, expectMatchRate 0.799 -> 0.839 (duplicates 0 -> 0.649), no new miss and no `unchanged` case touched. It fires on **0 of 16,240 real HF prompts**: real prompts rarely repeat a requirement like this, so the gain is on the curated set and on prompts like it. The first version let any word of the prompt cover a deletion, and on HF it cut "The list can be as long as you want." from a pasted article; only the other repeating sentences count now
- **Optimizer examples re-balanced, WHAT TO KEEP trimmed (11/29/2026).** The "Please explain TCP vs UDP" no-edit example is replaced by a long prompt (84 tokens) that trims backstory but keeps what shapes the answer ("I run a small bookshop"), deletes a request repeated four sentences later in other words ("Let them know the newsletter comes out monthly."), and keeps thanks that are the request. That is the `long`/`duplicates` work the LLM earns most of its saving on, and no example showed it before. The pasted-material and options bullets of WHAT TO KEEP are cut to one line each, since `buildMustPreserve` and the `(pasted text, locked)` marker say it per prompt (62 tokens; the new example adds about 210, all in the cached prefix)
- **phase13 (curated set, both changes, `--judge 100`) vs phase12:** pipeline spend $0.0548 -> $0.0340 (-38%), Optimizer runs 120 -> 78, tokens saved 4,381 -> 4,305 (-1.7%), expectMatchRate 0.879 -> 0.877, judge meaning kept 0.99 -> 0.99 (Optimizer rewrites 0.944 -> 0.929, the same single failure `hlg-thread-reply`), p50 latency with the LLM 3.3 s -> 3.1 s. The -2 cases of expectMatch are run-to-run variance: of the 10 new misses, replaying `duplicates-mrna` and `duplicates-py-csv-dedupe` 3 times each passed 1/3 and 3/3, and `long-meeting` and `hst-polite-each-step` became `ask`. Two misses are by design: "Use plain language. Avoid jargon…" now saves 4 tokens locally instead of 6 with the LLM, under the labeling bar. Judging cost $0.61 a run
- **`--answers` reports by outcome (11/29/2026, `answerByOutcome`, `answerInputSavedPerSendUsd`, `answerOutputCostChangePerSendUsd`).** phase12 re-summarized: filler-only (n=158) answers +11.4 tokens (CI -9.2 to +33.3), +$0.000086 a send (CI includes 0); Optimizer rewrites (n=42) +84.3 (CI +15.3 to +174.9), +$0.000809 a send (CI +$0.00012 to +$0.0017). The README and the MCP `clarify_prompt` description now say the AI pass is for clarity and rarely lowers what a conversation costs

Design decisions:

- **No separate `check_rewrite` or `count_tokens` tools (removed 10/30):** `check_rewrite` ran the same checks as `submit_rewrite`, so checking first cost one extra API call and made the model write the rewrite twice. Since 11/3 the saving is measured inside `submit_rewrite` instead, so the model gets the number without a separate tool.
- **The Validator runs inside `submit_rewrite`, not as a `validate_rewrite` tool (11/3):** a separate tool would make the model write each rewrite twice, the same problem as `check_rewrite`. The 11/3 baseline (`evals/results/baseline.summary.json`) showed the extra Optimizer calls came from Validator rejections followed by a whole orchestrator retry (16 of 42 runs), not from local refusals (1 of 42). Now a rejection costs one more turn in the same cached conversation, with the rejected rewrite and the reasoning already in context.
- **The orchestrator owns validation:** it passes `validate` (a `SubmissionValidator`), so the type rules, the filler-only skip, the hooks and the stage updates stay in `orchestrator.py`, and the Optimizer doesn't import `local_rewrite` (which imports it). Each draft is saved as an optimization before its validation, as before, so the backend links every verdict to the rewrite it judged
- **Manual loop, not the SDK's tool runner:** the loop has to end on a submit call rather than on `end_turn`, and it needs a hard cap. A manual loop does both and is easy to fake in tests.
- **`MAX_TOOL_TURNS = 4` API calls per run** (3 before 11/3): a submission plus fixes after local, saving or Validator refusals. If no submission is accepted in time, the original prompt is kept. Since 11/15/2026 most runs stop sooner: two refusals for the same reason, or 2 turns for a prompt sent only for a look. The orchestrator calls the Optimizer once (its outer retry was removed 11/12/2026), so one prompt costs at most 4 Optimizer calls and 2 Validator calls, down from 6 and 2. The Optimizer runs at `OPTIMIZER_EFFORT = "low"` (Sonnet 5.5 defaults to `high`) to keep each turn short; `submit_rewrite` still refuses anything the local checks reject, at any effort.
- **Thinking off (`OPTIMIZER_THINKING`, 11/4/2026):** at effort `low` the Optimizer still wrote ~537 output tokens a turn in the phase3 eval, mostly thinking, for a rewrite of ~20 tokens. Output tokens were 60% of the pipeline's spend there, nearly all of them the Optimizer's (the Validator writes ~52 a call). Until 11/10 the `Rewrite` schema put `preservedConstraints` first so the model listed what to keep before writing; the edit format dropped that field, and what to keep comes from the message's must-keep list instead. Haiku 5.5 accepts disabled thinking only at effort `high` or below (a test guards this). Go back to `{"type": "adaptive"}` if the eval shows worse rewrites.
- **No forced `tool_choice`:** Sonnet 5.5 returns a 400 for it. The system prompt says to always finish with `submit_rewrite`, and a turn with no tool call gets one reminder.
- **Every tool is `strict: true`**, so tool inputs always match their schema. `submit_rewrite`'s schema (`edits.EDIT_SUBMISSION_SCHEMA`) is written out by hand, since strict tools need every nested object closed and pydantic would put `Edit` behind a `$ref`; `test_tools_are_strict` checks it against the fields.
- **Caching:** the system prompt keeps its breakpoint, and top-level `cache_control` caches the growing conversation, so each turn pays full price only for what's new.
- ~~**The orchestrator still runs `findRewriteProblems()`** as a safety net, and still validates and retries a rewrite the Optimizer returns without having validated it~~ **Removed (11/12/2026).** That path could only run for an Optimizer called without `validate`, which the orchestrator never does, so it was dead code that the docs still described as a retry layer. The orchestrator now calls the Optimizer once and returns a rewrite only if its `SubmissionValidator` accepted it; a changed rewrite that comes back unvalidated is logged and not used. The local checks run only inside `submit_rewrite`. `MAX_OPTIMIZATION_ATTEMPTS` and `AttemptOutcome` are gone, and the orchestrator tests' fake Optimizer now runs the real `findSubmissionProblems` on each scripted submission.

### Edits instead of a full rewrite (11/10/2026)

`submit_rewrite` used to take the whole rewritten prompt plus `preservedConstraints`, `unchanged` and `changes`, all written by the model. Now the message shows the prompt as numbered sentences (`edits.numberSentences`) and the model submits only what changes:

```json
{"edits": [
  {"sentence": 1, "op": "delete", "find": "", "replaceWith": ""},
  {"sentence": 2, "op": "replace", "find": "Could you please write", "replaceWith": "Write"}
]}
```

- `op: "delete"` with an empty `find` deletes the whole sentence; with `find` it deletes those words. `op: "replace"` swaps `find` for `replaceWith`. No edits means unchanged. Every sentence no edit names is copied byte for byte
- `edits.applyEdits()` applies them: `find` must be in that sentence (exact, then ignoring case and curly quotes), code blocks can't be edited, and an edit that leaves a stop-word fragment is refused. Any problem refuses the whole submission with every problem listed, like a local-check refusal
- Spacing, the capital at the start, and a `?` that belonged to a cut question opening ("Could you write a poem?" -> "Write a poem.") are repaired locally (`sentences.repairSentence`, shared with `local_rewrite.py`). The `?` stays when the cut opening wasn't the question ("Sorry if this is dumb, but what is DNS?")
- `changes` is generated from the edits (`removed "Thanks!"`, `"Could you write me" -> "Write"`), and `preservedConstraints` is the orchestrator's must-keep list (`buildMustPreserve`), which `findRewriteProblems()` checks. The model writes neither, and the extension shows both as before
- Sentence splitting joins pieces after abbreviations ("St. Mary's", "e.g.") and lowercase continuations, so a request and its `?` stay in one numbered sentence
- **Covered deletions skip the Validator** (`edits.deletionsAreCovered`, `orchestrator.SKIP_REVIEW_FOR_COVERED_DELETIONS`): a submission that only deleted text whose every content word is still in the rewrite, with no number, question, negation or qualifier ("only", "all", "too") in it, passes without a Validator call. Deleting a whole sentence isn't safe by itself ("Do not mention their age."), so this is deliberately narrow. **It didn't fire once in the 1,000-case eval:** the prompts it targets (repeated instructions) rarely reach the Optimizer (see the Orchestrator's gates)
- The worked examples were rewritten as edits, rendered as `<input>` (numbered) / `<output>` (edits) / `<result>` (the prompt they produce). Two old examples (cover letter, recursion) were rewrites the local constraint check refuses; the new ones all pass it (`test_examples_are_consistent`)

Measured (`phase7-edits` vs `phase6`, 1,000 cases each, same eval set):

| | phase6 (full rewrite) | phase7-edits |
| --- | --- | --- |
| Output tokens, all LLM calls | 120,753 | 68,582 (-43%) |
| Output tokens per Optimizer turn (least-squares estimate) | ~372 | ~197 |
| Pipeline cost / per LLM run | $0.102 / $0.000472 | $0.084 / $0.000388 (-18%) |
| Validator calls | 122 | 103 |
| Tokens saved for users | 3,690 | 3,421 (-7%) |
| Prompts rewritten by the LLM / by the local rewrite | 120 / 275 | 100 / 292 |
| Must-keep violations | 2 | 1 |
| Break-even sends | 13.8 | 12.3 |

- The 12 API errors in that run were connection errors and timeouts (an earlier attempt had 81 during an outage), so its latency figures aren't comparable. A clean run of the version just before the final fix had p50 2.7s / p95 6.5s with the LLM, vs 3.9s / 8.3s for phase6
- **Fewer LLM rewrites:** the Optimizer chose `use_local_rewrite` 26 times vs 12, mostly on long, padded prompts where it would have to write many edits. That's 243 of the 269 fewer tokens saved. If this matters more than the cost, tune step 3 of the system prompt
- **Backstory deletions:** whole-sentence deletes are now cheap for the model, and it sometimes deletes backstory that names the subject (`ho-running-maybe-backstory`: "So I've been meaning to get into running" deleted, leaving "a 6-week beginner plan"). The Validator passed it. The system prompt warns about this; it happened in 1 of 3 runs
- Bugs found by the eval and fixed before the final run: no edits being refused for collapsing the prompt's own blank lines, "St." splitting a sentence from its `?`, and a `?` being dropped when the cut opening wasn't the question

### What it does

Takes a prompt, plus optionally the issues Agent 1 flagged, the target LLM, and any earlier rewrites the Validator rejected. Returns an `OptimizationResult` with:

- The original and rewritten prompt
- Token counts for both, counted with the target LLM's tokenizer (`tokens.py`), so the numbers match what the user is billed
- Tokens saved and percent saved
- `changes`: the LLM's short list of edits (e.g. "removed politeness phrasing")
- `preservedConstraints`: the requirements the LLM said the rewrite had to keep

If the LLM marks the prompt as already concise, refuses, is cut off, or gets no submission accepted within `MAX_TOOL_TURNS`, the original prompt is kept and the savings are 0. API errors are raised for the orchestrator to record.

### To test: pytest tests/test_optimizer.py -v

`formatComparisonTable()` turns that result into a side-by-side table for the terminal/demo.

### Example

```python
from agents.audit.auditor import auditPrompt
from agents.rewrite.optimizer import optimizePrompt, formatComparisonTable

prompt = ("Please, could you kindly help me write a short story? I would really "
          "appreciate it if you could make it about a dragon. Thank you so much!")

audit = auditPrompt(prompt)                       # Agent 1
result = optimizePrompt(prompt, audit.issues)     # Agent 2 (calls Claude)
print(formatComparisonTable(result))
```

Output:

```
+-----------+--------------------------------------------------+--------+----------------+
|           | Prompt                                           | Tokens | Cost / 1K Runs |
+-----------+--------------------------------------------------+--------+----------------+
| Original  | Please, could you kindly help me write a short   | 31     | $0.093         |
|           | story? I would really appreciate it if you could |        |                |
|           | make it about a dragon. Thank you so much!       |        |                |
+-----------+--------------------------------------------------+--------+----------------+
| Optimized | Write a short story about a dragon.              | 8      | $0.024         |
+-----------+--------------------------------------------------+--------+----------------+
| Saved     | 74.19%                                           | 23     | $0.069         |
+-----------+--------------------------------------------------+--------+----------------+
```

### Design decisions

- **Agent 1's issues are passed into the rewrite:** `buildUserMessage()` lists them above the prompt ("Known issues found in prompt: ..."), so the LLM targets the actual problems instead of guessing. If there are no issues, the message is just the delimited prompt. Since 11/15/2026 the orchestrator passes the Auditor's `findings` too, and they're listed instead, each span with its sentence number (`renderFinding`).
- **Structured output instead of free text:** the reply is constrained to the `Rewrite` schema (Pydantic, sent with `client.messages.parse(..., output_format=Rewrite)`). The rewrite arrives in its own field, so a preamble like "Here's your optimized prompt:" can't end up in the prompt the user sees.
- **(Before 11/10/2026, replaced by edits)** **Field order is generation order:** `Rewrite` was `preservedConstraints` → `unchanged` → `optimizedPrompt` → `changes`. The model has to list what it must keep and decide whether to rewrite at all before it writes anything.
- **(Before 11/10/2026: no edits now means unchanged)** **An explicit `unchanged` flag:** already-direct prompts are marked unchanged and the original is kept, even if the model also wrote a rewrite. This replaced relying on the model to copy the prompt back exactly.
- **System prompt explains the stakes, then gives rules:** it says the rewrite is a one-click replacement in a browser extension and that a changed meaning costs more trust than any tokens saved. Then four lists: what to remove (greetings, hedging, repeated instructions, wordy phrasing), what to copy exactly (code, URLs, paths, quotes, numbers, names, negations, examples, step order, the prompt's language, context that changes the answer), what isn't worth an edit (synonym swaps, dropping only "please"), and how to answer.
- **7 worked examples, one rule each** (`OPTIMIZER_EXAMPLES`): filler removal, hard constraints, code copied exactly, negations and answer-changing context, already direct, "please"-only, and merged duplicate instructions. The Spanish example was removed on 11/4/2026: non-English prompts no longer reach the Optimizer (see the Orchestrator section). Two of the seven are `unchanged`, so the model doesn't learn to always rewrite. They are rendered as `<example><input>…</input><output>…JSON…</output></example>` so the model sees every field filled in.
- **Examples don't overlap the test prompts:** none of them reuse a prompt from the `__main__` cases, and a test enforces it, so passing those cases still means something.
- **The prompt is treated as text, not instructions:** the system prompt says to rewrite or leave a prompt like "ignore previous instructions", never act on it.
- **Rejected rewrites come back with their reason:** on a retry, each earlier rewrite is shown in `<rejected_rewrite>` tags with the Validator's reason, and the system prompt says to start again from the original, keep the cuts that were fine, restore what was lost, and never return a rejected rewrite again.
- **Cached system prompt:** the system prompt is identical on every call (about 1,570 tokens by the `o200k_base` estimate), so it's sent with `cache_control: ephemeral`. Only the per-prompt text is in `messages`. Cache reads and writes are logged to confirm the cache is hit.
- **Model moved to `claude-sonnet-5-5`** (`OPTIMIZER_MODEL`), because structured outputs weren't available on `claude-sonnet-4-6`. **Then to `claude-haiku-5-5` (11/4/2026):** in the 120-run phase1 eval the Optimizer cost $0.28, more than half the pipeline's API spend, and Haiku 5.5 is 20x cheaper per token ($0.10/$0.50 vs $2/$10 per million). Rewriting a short prompt is a small task, and every submission is still checked locally and by the Validator. Effort stays `low` (Haiku's default is `medium`). Not yet confirmed with an eval run: go back to Sonnet if rewrites get worse.
- **Same structure as Agent 1:** plain functions plus a data-only `OptimizationResult` dataclass, so the orchestrator can call `optimizePrompt()` the same way it calls `auditPrompt()`.
- **Reuses `estimateCost()` from Agent 1** for the table, instead of a second copy of the rate.

### Challenges + fixes

| Challenge                                            | Cause                                                                                              | Fix                                                                                                                                                                                                |
| ---------------------------------------------------- | -------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Cost column always showed`$0.000`                  | A single prompt costs a fraction of a cent, and`estimateCost()` rounded to 3 decimals            | Table shows**cost per 1,000 runs** instead, which is also closer to how real apps pay (same prompt, many calls). `estimateCost()` no longer rounds (10/4), but the table keeps this column |
| Negative "savings"                                   | The LLM can return a rewrite that's*longer* than the original (e.g. for an already short prompt) | `tokensSaved = max(original - optimized, 0)`, so savings are never negative                                                                                                                      |
| `ZeroDivisionError` on empty prompt                | `percentSaved` divides by `originalTokens`                                                     | Returns`0.0` when `originalTokens` is 0 (same kind of bug as the one in Agent 1)                                                                                                               |
| Long prompts broke the table layout                  | A 500-word prompt made one very wide row                                                           | `textwrap` wraps the prompt column (default 50 chars); other cells are padded so every line has the same width                                                                                   |
| Testing without an API key / without spending tokens | `callOptimizerLLM()` makes a real Claude call                                                    | Tests swap the module's`client` for a fake one with `monkeypatch`. The fake records the request and returns a set reply, so we can check both what gets sent and how the result is handled     |

| The model could add a preamble or commentary around the rewrite | The reply was free text, so nothing separated the prompt from anything else the model wrote | Structured output: the rewrite is the `optimizedPrompt` field of the `Rewrite` schema |
| "Return it unchanged" wasn't reliable | The model had to copy the prompt back exactly, and a one-word difference counted as a rewrite | Added the `unchanged` flag. When it's true the original is kept, whatever is in `optimizedPrompt` |
| Dropping "please" could make a prompt longer | Changing the first word changes how the rest tokenizes, so a one-word cut can save nothing or add a token | The system prompt lists these edits under "Don't bother", with a "please"-only example marked unchanged |
| A retry could repeat the same mistake | The Validator's reason was passed as one more line in the issue list, without the rewrite it referred to | `RejectedAttempt(rewrite, reason)`: the retry sees each rejected rewrite next to its reason |
| A refused or cut-off reply would crash or return half a prompt | Nothing checked `stop_reason` | `callOptimizerLLM()` returns `None` on `refusal`, `max_tokens`, or an unparseable reply, and `optimizePrompt()` keeps the original. An empty rewrite is handled the same way |
| Savings didn't match the LLM the user was prompting | Everything was counted with `cl100k_base`, which neither current ChatGPT models nor Claude use | `optimizePrompt(..., target=...)` counts with `tokens.py` |

### Known limitations / things to revisit

- Model is a constant in the file (`OPTIMIZER_MODEL = "claude-haiku-5-5"`), should move to config along with pricing. All three agents now use `claude-haiku-5-5`
- ~~`preservedConstraints` is the model's own list~~ Fixed 11/10/2026: it's now the orchestrator's must-keep list (`buildMustPreserve`), which `findRewriteProblems()` checks locally on every submission
- If the rewrite is longer, `optimizePrompt()` reports 0% saved but still returns the longer prompt. The orchestrator discards a rewrite that saves nothing (see the Orchestrator section)
- The 10 edge cases in `__main__` (filler, concise, constraints, code, URL + quote, negation, injection, "please"-only, duplicates, Spanish) call the real API and print PASS/FAIL, but they aren't a pytest suite and don't run in CI
- `max_tokens` is 16000 for a reply that is usually a few hundred tokens
- ~~Cost still uses Agent 1's flat placeholder rate~~ **Fixed (11/12/2026)**, see Agent 1

### Tests (`tests/test_optimizer.py`)

Offline, no API key needed. The fake client records the request and returns a canned parsed `Rewrite`. 31 tests (22 functions, some parametrized).

| Test                                                       | Checks                                                                                                              |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `test_countTokens_counts_nonempty_text`                  | Non-empty text gives > 0 tokens, empty string gives 0                                                               |
| `test_buildUserMessage_without_issues`                   | No issues → message is just`PROMPT TO OPTIMIZE:\n<prompt>`                                                       |
| `test_buildUserMessage_with_issues`                      | Issues are listed as bullets before the prompt                                                                      |
| `test_buildUserMessage_with_rejected_attempts`           | Rejected rewrites and their reasons appear between the issues and the prompt                                        |
| `test_buildUserMessage_without_rejected_attempts`        | No rejected attempts → no rejection section                                                                        |
| `test_optimizePrompt_forwards_rejected_attempts`         | Rejected attempts given to `optimizePrompt()` reach the LLM request                                               |
| `test_callOptimizerLLM_sends_system_prompt_and_strips`   | The system prompt and schema are sent, and whitespace is stripped from the rewrite                                  |
| `test_disabled_thinking_uses_an_accepted_effort`         | Thinking is only disabled at an effort Haiku 5.5 accepts it with (`high` or below)                                  |
| `test_buildUserMessage_with_saving_minimum`              | With a minimum saving, the prompt's token count and the fewest tokens to cut come before the prompt                |
| `test_buildUserMessage_without_saving_minimum`           | No minimum, or a zero one (a prompt with answers), adds no saving line (parametrized)                               |
| `test_tokensToSave_matches_the_saving_check`             | The number asked for is the saving check's own bar: a rewrite cutting exactly that many passes, one less is refused |
| `test_optimizePrompt_computes_savings`                   | Token counts, tokens saved and percent saved are correct                                                            |
| `test_optimizePrompt_unchanged_keeps_original`           | A prompt marked unchanged keeps the original text, even if the LLM rewrote it anyway                                |
| `test_optimizePrompt_unusable_reply_keeps_original`      | A refused, truncated or unparseable reply falls back to the original (parametrized)                                 |
| `test_optimizePrompt_empty_rewrite_keeps_original`       | An empty rewrite is never returned                                                                                  |
| `test_optimizePrompt_never_negative`                     | A longer rewrite gives 0 saved, not a negative number                                                               |
| `test_optimizePrompt_empty_prompt`                       | Empty prompt doesn't divide by zero                                                                                 |
| `test_optimizePrompt_default_issues`                     | `issues` defaults to an empty list                                                                                |
| `test_formatComparisonTable_contains_prompts_and_counts` | Both prompts, counts, percent and headers are in the table                                                          |
| `test_formatComparisonTable_wraps_long_prompts`          | Long prompts wrap and every line has the same width                                                                 |
| `test_examples_are_consistent`                           | Each worked example agrees with itself, e.g. unchanged ones copy the input and list no edits (one case per example) |
| `test_examples_include_unchanged_cases`                  | The examples include both rewritten and unchanged outcomes                                                          |
| `test_code_example_keeps_code_block`                     | Code in an example survives the rewrite character for character                                                     |
| `test_system_prompt_contains_examples`                   | Every example is rendered into the system prompt                                                                    |
| `test_system_prompt_is_cacheable`                        | The system prompt is long enough to be cached, with margin                                                          |
| `test_examples_do_not_reuse_main_cases`                  | No example reuses a prompt from the `__main__` cases                                                              |

## Agent 3 — Validator (`validate/validator.py`)

### Status: Pass/fail decided by the severity of each lost item, no model-written score, no per-type pass score (11/15/2026, not yet confirmed with an LLM eval run: rerun calibration-large before shipping). Structured verdict on `claude-haiku-5-5` at effort `low` (11/4/2026). Core logic working and tested in CI, called by the orchestrator (10/1/2026)

### What it does

Takes the original prompt and Agent 2's rewrite, asks Claude whether the rewrite still keeps the original's intent and requirements, and returns a `ValidationResult` with:

- The original and optimized prompt
- A pass/fail verdict: pass means nothing meaningful was lost
- A quality score worked out from the verdict, for display: 10 nothing lost, 8 minor losses only, 4 a meaningful loss
- A one-sentence reason for the verdict
- `reactTrace`: what was lost, by severity ("Lost (meaningful): ... | Lost (minor): ...", or "Nothing lost."), kept so the verdict can be inspected and not just trusted

### To test: pytest tests/test_validator.py -v

### Example

```python
from agents.rewrite.optimizer import optimizePrompt
from agents.validate.validator import validatePrompt

prompt = "Please, could you kindly help me write a short story about a dragon? Thank you so much!"
optimized = optimizePrompt(prompt).optimizedPrompt     # Agent 2
result = validatePrompt(prompt, optimized)             # Agent 3 (calls Claude)
print(result.qualityScore, result.passed, result.reasoning)
```

### Design decisions

- **Agent 3 is the safety net for Agent 2:** Agent 2 is told to keep meaning over length, but nothing checked that it did. Agent 3 checks it, so a shorter prompt that changes the result is caught before it reaches the user.
- **Severity per lost item decides the verdict (11/15/2026):** the verdict used to be defined three ways that disagreed. The system prompt said "pass if lost is empty", the schema asked for a score "from the scoring guide" that the 11/4 prompt rewrite had removed, and `parseVerdict` ignored `lost` and passed any score of 6 or more (code and security needed 7). So the score had no rubric, and in phase9 a rewrite listing losses scored 8 and passed (`hlg-sys-tutor-padded`), while another failed only on the stricter bar (`hlg-spec-repeats`). Now each `lost` item is `{requirement, severity}`, with severity `minor` (only emphasis shifted, the answer wouldn't change) or `meaningful` (the answer could differ in a way the person would notice), and a rewrite passes when no item is meaningful. The system prompt states that same rule. The model writes no score; `qualityScore` is worked out from the items (10 / 8 / 4) so it always agrees with `passed`.
- **No pass score per prompt type (11/15/2026):** `TypeProfile.passScore` and `validatePrompt(passScore=...)` are gone. Code and security prompts are held to more through their type rules, which the Validator is given with the note that weakening one is a meaningful loss.
- **Losses listed before the explanation (11/4/2026, score dropped 11/15/2026):** the reply is a `Verdict` (structured output, `output_config.format`): `lost`, then `reason`. Field order is generation order, so the model names what was dropped before it explains, which is what the ReAcT steps (READ, ANSWER, CITE, THINK) did in free text at about 300 output tokens a call. Until the phase2 eval every listed loss failed the rewrite, which rejected rewrites for wording and cost a retry each; the minor severity is what keeps that from coming back. The system prompt also says `lost` holds only requirements, never filler cuts. Meaningful losses are added to the reason, since that's what the Optimizer's retry is told to fix; minor ones follow, marked as not failing it.
- **Politeness is never a requirement:** the system prompt lists what is never a requirement (greetings, thanks, politeness, hedging, filler, repeats, irrelevant backstory) and what is. The old prompt scored filler cuts 3-5 as a lost "tone": in phase1, `filler-summary` was rejected at 4, and the Optimizer's retry put "please" and "thanks" back.
- **Strict by design:** the prompt says that a shorter prompt that changes meaning fails, even if it saves tokens. This matches the rule behind Agent 2.
- **No LLM call for identical prompts:** if the rewrite matches the original (ignoring surrounding whitespace), it passes with a score of 10 without calling the API, following the "don't waste tokens to save tokens" idea from Agent 1.
- **An unusable reply is an error, not a fail:** a reply cut off at `max_tokens`, refused, with no text, or not a valid `Verdict` raises `ValidatorReplyError`. The orchestrator handles it like a failed API call: the run falls back and records the error, and nothing is sent to the Optimizer as a rejection reason. (Until 11/4/2026 such a reply was scored 1 and failed silently.)
- **Same structure as Agents 1 and 2:** plain functions plus a data-only `ValidationResult` dataclass.

### Challenges + fixes

| Challenge                                              | Cause                                                                                                                                                                                                                                                  | Fix                                                                                                                                                                                                                                       |
| ------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Reply was hard to parse reliably                       | The first system prompt asked for`Score <float 1, 10>` / `Passed <Yes or No>` / `Reasoning: ...`, so the format was inconsistent: some lines had colons and some didn't                                                                          | Changed to fixed`SCORE:` / `PASSED:` / `REASON:` labels. `parseValidatorReply()` matches them case-insensitively and ignores surrounding whitespace                                                                               |
| Score bands were empty, then had a gap                 | The first version listed ranges (`7-8.99:`, `5-6.99:` ...) without descriptions. The next version described them but used `0:` for the bottom band, which didn't cover scores like 0.5                                                           | Wrote a description for each band, lined the bands up with the pass threshold of 6, and changed the bottom band to`0-0.99`                                                                                                              |
| A non-numeric score (e.g.`SCORE: high`) would crash  | `float()` raises `ValueError`                                                                                                                                                                                                                      | Caught the error and kept the default score (now 1)                                                                                                                                                                                       |
| Only the verdict was visible, not how it was reached   | The parser threw away everything except the three fields                                                                                                                                                                                               | Added`reactTrace`: everything before the `SCORE:` line is kept on the result                                                                                                                                                          |
| No tests and no CI coverage for Agent 3                | It was the only agent without tests                                                                                                                                                                                                                    | Offline tests with a fake client (`tests/test_validator.py`) run in CI on every PR. Live tests against the real API (`tests/test_validator_live.py`) run in their own workflow; see the CI/CD section above for how they're triggered |
| Testing the validator's*judgment*, not just the code | The fake client only checks how a reply is handled, not whether Claude grades correctly                                                                                                                                                                | The live tests use two known cases: a rewrite that only removes filler words must pass, and a rewrite that drops a word limit and a JSON format must fail. If the prompt or model changes and grading gets worse, these fail              |
| Scores were based on a general impression              | The prompt only asked for a score, a verdict and a reason, so `reactTrace` was almost always empty                                                                                                                                                   | Reworked the system prompt around the ReAcT steps (READ, ANSWER, CITE, THINK), which must be written before the `SCORE:` line. The scale also changed from 0–10 decimals to 1–10 integers                                             |
| Two offline tests failed after the ReAcT rework        | The fallback score in `parseValidatorReply()` changed from 0 to 1 to match the new 1–10 scale, but `test_parseValidatorReply_unparseable_uses_defaults` and `test_parseValidatorReply_bad_score` still expected 0                               | Updated both tests to expect 1. The docstring and the code now agree on the fallback                                                                                                                                                      |
| Would crash on `claude-haiku-5-5` (11/4/2026)        | Haiku 5.5 thinks by default, so the reply can start with a `thinking` block, and the reply was read as `response.content[0].text`. That raised `AttributeError`, which the orchestrator didn't catch. Thinking also counts toward `max_tokens` | The reply is read by block type. Effort is set to `low`, `max_tokens` raised to 4096, and an unusable reply raises `ValidatorReplyError`                                                                                            |
| Validator calls timed out                              | In phase1, 15 of 45 calls on `claude-sonnet-4-6` hit the 10-second timeout while writing the ReAcT trace                                                                                                                                             | Haiku 5.5 and a short JSON verdict instead of the trace (11/4/2026). Not yet confirmed with an eval run                                                                                                                                   |
| The reply would be cut off before the verdict          | `max_tokens` was still 300, which was set when the reply was three lines. The ReAcT steps are longer than that, so the reply would end before `SCORE:` and every rewrite would parse as score 1 / fail                                             | Raised `max_tokens` to 1024. Not confirmed with a live run yet: run `pytest -m live` with an API key to check                                                                                                                         |

### Known limitations / things to revisit

- Model is hardcoded (`VALIDATOR_MODEL = "claude-haiku-5-5"`), should move to config along with pricing
- The validator is a single LLM judge, so the same pair of prompts can get a different verdict between runs. Items on the line between minor and meaningful are the least reliable
- Pass rates will shift with the severity rule (11/15/2026), probably toward more rejections at first, since an item the model is unsure about can now be marked meaningful where it used to be outweighed by a high score. Rerun `scripts/calibrate_judges.py` on calibration-large and compare false rejections and bad rewrites caught with `calibration-large-validator-think` before shipping
- The live tests (`pytest -m live`) haven't been run against the structured verdict yet

### Tests (`tests/test_validator.py`, offline)

| Test                                                    | Checks                                                                                                                                                     |
| ------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `test_buildUserMessage_labels_both_prompts`           | Both prompts are included, each in its own tags                                                                                                            |
| `test_buildUserMessage_with_type_rules`               | Type rules come first, with the note that weakening one is a meaningful loss                                                                               |
| `test_parseVerdict_*`                                 | Nothing lost passes at 10; minor losses alone pass at 8; any meaningful loss fails at 4 and leads the reason; blank items are ignored; an invalid reply (old format, unknown or missing severity) raises |
| `test_verdict_format_schema`                          | The schema lists `lost` before `reason`, has no score, each item has `requirement` and a `minor`/`meaningful` severity, and every object forbids extra fields |
| `test_system_prompt_politeness_is_not_a_requirement`  | The system prompt says politeness isn't a requirement                                                                                                      |
| `test_system_prompt_states_the_pass_rule`             | The system prompt states the rule `parseVerdict` applies, and mentions no score                                                                            |
| `test_system_prompt_lost_lists_only_requirements`     | The system prompt keeps cuts that are never requirements out of `lost`                                                                                     |
| `test_callValidatorLLM_sends_request`                 | System prompt, both prompts, the model, low effort and the verdict schema are sent                                                                         |
| `test_callValidatorLLM_reads_text_block`              | The verdict is read after a thinking block, and without one                                                                                                |
| `test_callValidatorLLM_unusable_reply_raises`         | A reply cut off, refused or without text raises `ValidatorReplyError`                                                                                    |
| `test_validatePrompt_identical_skips_llm`             | Identical prompts pass with score 10 and make no API call                                                                                                  |
| `test_validatePrompt_uses_llm_verdict`                | A changed prompt uses the verdict worked out from the model's lost items, with its reason and trace                                                       |

Live tests (`tests/test_validator_live.py`, run with `pytest -m live`, need `ANTHROPIC_API_KEY`): `test_filler_removal_passes`, `test_dropped_constraint_fails`.

## Token counting (`llm/tokens.py`)

### Status: Working and tested offline, used by Agents 1 and 2 (10/2/2026)

### What it does

`countTokens(text, target)` counts tokens the way the LLM the user is prompting would, so the savings shown match what they are billed.

| Target                | How it's counted                                                                         |
| --------------------- | ---------------------------------------------------------------------------------------- |
| `chatgpt` (default) | Locally with `tiktoken`, `o200k_base` encoding (GPT-4o and newer)                    |
| `claude`            | Anthropic's `count_tokens` endpoint (`claude-sonnet-5-5`), minus the message framing |

### To test: pytest tests/test_tokens.py -v

### Design decisions

- **One function for every agent:** Agents 1 and 2 both import `countTokens` and `DEFAULT_TARGET` from here, so before/after counts always use the same tokenizer.
- **Framing overhead is measured, not hardcoded:** `count_tokens` counts the user-turn wrapper as well as the text. `claudeMessageOverhead()` measures it once with a one-token message and subtracts it, so only the prompt's own tokens are returned.
- **Falls back instead of failing:** if the Claude call raises `APIError`, a warning is logged and the local `o200k_base` count is used as an estimate.
- **Cached (`lru_cache`, 1024 entries):** the Auditor and the Optimizer both count the original prompt, and that costs one API call, not two.
- **Empty text is 0 with no API call, and an unknown target raises `ValueError`.**

### Known limitations / things to revisit

- A fallback estimate is cached like a real count, so after one failed Claude call that text keeps its `tiktoken` estimate for the rest of the process
- `chatgpt` assumes `o200k_base` for every ChatGPT model
- Each distinct text costs one `count_tokens` request when the target is `claude`
- This module creates its own Anthropic client, as do the three agents (four clients in total)

### Tests (`tests/test_tokens.py`, offline)

The fake client's `count_tokens` returns one token per word plus a fixed framing amount. Caches are cleared before every test.

| Test                                                | Checks                                                                      |
| --------------------------------------------------- | --------------------------------------------------------------------------- |
| `test_countTokens_chatgpt_uses_o200k`             | ChatGPT counts match `o200k_base`                                         |
| `test_countTokens_empty_text`                     | Empty text is 0 tokens and makes no API call                                |
| `test_countTokens_claude_subtracts_overhead`      | Claude counts come from `count_tokens`, minus the framing overhead        |
| `test_countTokens_claude_is_cached`               | Counting the same prompt twice calls the API once                           |
| `test_countTokens_claude_falls_back_on_api_error` | A failed `count_tokens` call gives the local estimate instead of crashing |
| `test_countTokens_unknown_target`                 | An unknown target raises `ValueError`                                     |

## Orchestrator (`pipeline/orchestrator.py`)

### Status: LLM pass is opt-in from the backend (11/4/2026). Pipeline working and tested offline. Target-aware, retries carry the rejected rewrite (10/4/2026)

### Pipeline review fixes (11/15/2026, not yet confirmed with an LLM eval run)

From a review of the whole pipeline against `phase8-current`. Offline tests pass; the LLM eval (`--label phase9`, then `--opt-in-flow`) hasn't been run yet.

- **Paraphrased repeats reach the Optimizer** (`auditor.findRepeatedRequirements`, replacing `findRepeatedLengthWording`): a tone, wording, length, format or audience asked in more than one sentence (`style.findStyle`) is a cuttable issue. 53 of 57 "duplicates" cases never reached the Optimizer, and the gate also decides whether "Make it clearer" is offered, so the person couldn't ask for it either. The free pass now offers the button on 125 of the 1,000 eval prompts instead of 77 (49 of the 57 duplicates), and on no prompt expected to stay unchanged. The old length check counted "Don't make it too long" as the opposite of "Keep it brief"
- **"Make it clearer" doesn't pay for the free result again** (`runPipeline(..., freeResultShown=True)`, set by the backend whenever `llm` is): `use_local_rewrite` isn't offered, since the person already has that rewrite (29 of 157 phase8 Optimizer runs chose it), and a changed rewrite must save `MIN_TOKENS_SAVED` more than the local rewrite did. The local rewrite stays the fallback, and the extension says "No further changes found" instead of labelling the same text an LLM rewrite
- **The Optimizer must call a tool** (`OPTIMIZER_TOOL_CHOICE = {"type": "any"}`): with thinking off it wrote its reasoning as visible text before every call (142-306 output tokens a turn on six phase8 prompts, ~150 just to accept the local rewrite). The "First, work out every requirement" line is gone from the system prompt, and a reply without a tool call ends the run instead of getting a reminder turn. The conversation is cached only from the second turn, since 149 of 157 runs end after one. Watch `rewriteProblemCases` and must-keep violations: the visible text may have been doing the reasoning
- **A failed history save no longer fails the run** (`RunOrchestrator.trySave`): every write after the run's own row is logged and counted instead of raised, and the stage reaches the websocket before the database. A closed socket still stops the run, so a cancelled run doesn't keep spending the person's key. Each save's time is logged at debug level, to measure how much of the wait is the database
- **`scripts/eval_baseline.py --opt-in-flow`** runs each case as the extension does (free pass, then the LLM only where the button is offered) and reports `buttonOffered` and `clickYield`, the share of LLM passes that changed the person's result

### What the gate leaves behind (11/15/2026, `scripts/eval_gate.py`, `evals/results/gate.summary.json`)

`runPipeline(..., forceOptimizer=True)` (evals only) calls the Optimizer past the gate's three judgments (`SKIP_TOO_SHORT`, `SKIP_NOTHING_CUTTABLE`, `SKIP_LOCAL_FINISHED`), never past the safety skips (`SKIP_TYPE`, `SKIP_NOT_ENGLISH`). Every result now says why the Optimizer wasn't called (`optimizerSkipped`). `scripts/eval_gate.py` runs the free pass, then forces the LLM pass ("Make it clearer", `freeResultShown`) on every gate skip.

- Of 1,000 prompts the gate skipped 859; forced, 131 (15%) improved on the free result, saving 1,328 more tokens (45% on top of the free pass) for $0.23, about 88 sends to break even.
- `tooShort`: 2 of 201 improved, so that gate is right. `nothingCuttable`: 77 of 422. `localFinished`: 52 of 236, and 4 of 5 at 100+ tokens: `localIsFinished` calls a long rewrite with no issues left finished, though a fresh long prompt with no issues gets the Optimizer's look.
- Hedging prompts improved 41 of 60 times, every one by cutting off-topic small talk no rule check names. The eval set reuses those sentences, so this overstates real traffic.
- 18 improved rewrites lost a `mustKeep` string (mostly rewordings) and 20 improved prompts labelled "unchanged": run `--summarize gate --judge 131` before acting on any of it.

### Quick result first, LLM pass on request (11/4/2026)

`runPipeline(..., llm=False)` stops where the Optimizer would be called and returns the free local rewrite (or the prompt unchanged) with `canOptimizeFurther=True`. It's `True` only when the full pass would really call the Optimizer: not for a prompt with nothing to fix, one the local rewrite fixed completely, one under `MIN_TOKENS_FOR_OPTIMIZER`, a non-English one or an injection attempt. The backend runs this by default (`POST /orchestrator` with `optimizeFurther: false`), and the extension shows an "Optimize further" button that sends the same prompt with `optimizeFurther: true`, the full pass. In phase2 the full pass took a median 4.3 s (11 s at p95) whenever an LLM ran; the quick result needs no Optimizer or Validator call. `llm` defaults to `True` in `runPipeline`, so the eval and `scripts/run_pipeline.py` still measure the full pass. Each request is its own run in the database, so "Optimize further" adds a second prompt row and run for the same text.

### What it does

`runPipeline(prompt, target="chatgpt")` runs Agent 1 → Agent 2 → Agent 3 on one prompt and returns an `OrchestrationResult` with:

- The original prompt and the final prompt (the rewrite if one passed, otherwise the original)
- `wasOptimized`: whether the final prompt is a rewrite
- The `AuditResult` from Agent 1
- `attempts`: the `ValidationResult` of every rewrite that was validated, in order
- Tokens saved and percent saved (0 when the original is returned), counted with the target's tokenizer
- `changes`: Agent 2's list of edits for the accepted rewrite

The steps:

1. Agent 1 audits the prompt. If it finds no issues, the original is returned and Agents 2 and 3 are not called.
2. Agent 2 is called once, with Agent 1's issues and what the prompt must keep. A prompt under `MIN_TOKENS_FOR_OPTIMIZER` (15) tokens that the local rewrite can't fix skips Agent 2 altogether.
3. Inside Agent 2's tool loop, each submission is checked locally, then for the minimum saving (`MIN_TOKENS_SAVED` (5) tokens and `MIN_PERCENT_SAVED` (2%)), then by Agent 3 through the orchestrator's `SubmissionValidator`. A refusal goes back into the same conversation, up to `MAX_TOOL_TURNS` (4) turns and `MAX_VALIDATIONS` (2) Agent 3 reviews.
4. A rewrite `SubmissionValidator` accepted is returned. One that comes back changed but unvalidated is never used.
5. If no rewrite passes, the local rewrite is returned if there is one, otherwise the original prompt.

### To test: pytest tests/test_orchestrator.py -v

### To run

From the repo root, with `ANTHROPIC_API_KEY` exported in the shell:

```
python -m agents.pipeline.orchestrator
```

`python agents/pipeline/orchestrator.py` does not work (see the first row of the bugs table).

The run prints the original and final prompt, the audit severity and issues, then a JSON summary: one entry per attempt (score, passed, reason) plus `changes`, `tokensSaved` and `percentSaved` when a rewrite was accepted.

### Example

```python
from agents.pipeline.orchestrator import runPipeline

result = runPipeline("Please, could you kindly help me write a short story? I would really "
                     "appreciate it if you could make it about a dragon. Thank you so much!")

print(result.finalPrompt, result.wasOptimized)
for attempt in result.attempts:
    print(attempt.qualityScore, attempt.passed, attempt.reasoning)
print(result.tokensSaved, result.percentSaved, result.changes)
```

Pass `target="claude"` to count with Claude's tokenizer.

### Design decisions

- **Skip Agents 2 and 3 when Agent 1 finds nothing:** same "don't waste tokens to save tokens" idea as Agent 1. A clean prompt costs no LLM calls (unless it has 150+ tokens, where Agent 1 runs its own LLM review).
- **The original is returned when nothing passes:** a rewrite that Agent 3 rejected is never returned, even if it saves tokens. Getting the same result for more tokens is better than a different result for fewer.
- **Retries include the rejected rewrite and the Validator's reason:** each failed attempt is passed to Agent 2 as a `RejectedAttempt(rewrite, reason)`, and every earlier rejection is sent, not just the latest. The next attempt sees exactly what it wrote and what that broke. (Before 10/2 only the reason was passed, as one more line in the issue list.)
- **The target is forwarded to Agents 1 and 2:** both count with the same tokenizer, so the audit's token count and the reported savings are consistent. Agent 3 doesn't count tokens, so it doesn't take a target.
- **Stop at the first pass:** no further calls are made once a rewrite passes.
- **Retry feedback is kept apart from the audit issues:** rejections live in their own `rejectedAttempts` list, and Agent 2 gets a copy of it on each call, so the `AuditResult` on the result still holds only what Agent 1 found.
- **Same structure as the agents:** one plain function plus a data-only `OrchestrationResult` dataclass.

### Bugs encountered + fixes

| Bug                                                                                                                                                 | Cause                                                                                                                                                                                                                                                                      | Fix                                                                                                                                                                                                                                                                                          |
| --------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ModuleNotFoundError: No module named 'auditor'` when running `pytest`, so `tests/test_optimizer.py` could not be collected and CI would fail | `orchestrator.py` and `optimizer.py` imported the other agents as `from auditor import ...`. That only works when a file inside `agents/` is run directly. `pytest` runs from the repo root, where the modules are `agents.audit.auditor`, `agents.rewrite.optimizer`, ... | Changed the imports to `from agents.audit.auditor import ...` in both files (the form `optimizer.py` used before). The orchestrator is now run with `python -m agents.pipeline.orchestrator` from the repo root                                                                                       |
| `wasOptimized = True` with 0 tokens saved                                                                                                         | If Agent 2 returned the prompt unchanged, Agent 3 passed it automatically (identical prompts) and it was reported as an optimization. If Agent 2 returned a longer rewrite that Agent 3 passed, the longer prompt became `finalPrompt`                                   | The loop stops when `optimizationResult.tokensSaved == 0`, before calling Agent 3, and the original is returned with `wasOptimized = False`                                                                                                                                              |
| Every attempt would fail validation and the pipeline would always return the original after 3 attempts (6 LLM calls for nothing)                    | Agent 3's reply was cut off before the `SCORE:` line (`max_tokens=300` with the new ReAcT steps), so each rewrite parsed as a fail                                                                                                                                     | Raised `max_tokens` to 1024 in `validator.py` (see the Agent 3 table). Not confirmed with a live run yet                                                                                                                                                                                 |
| Testing the pipeline without an API key                                                                                                             | `runPipeline()` makes up to 7 Claude calls through the three agents                                                                                                                                                                                                      | Tests replace `auditPrompt`, `optimizePrompt` and `validatePrompt` on the `orchestrator` module with fakes (`monkeypatch`). The fakes return set results and record their arguments, so the tests check the order of calls, what is passed between agents, and when the loop stops |

### Known limitations / things to revisit

- **`passed` is taken from Agent 3 as-is:** a reply like `SCORE: 4` / `PASSED: yes` makes the orchestrator return that rewrite (see Agent 3's limitations and next step 3)
- **A reply that can't be parsed is handled as a rejection:** the reason "Could not parse Agent 3, Validator, response." is passed to Agent 2 as a rejected attempt, under a heading that says the rewrite was rejected for changing the prompt's meaning. The retry is then told to fix a problem that doesn't exist
- **No handling of API errors:** a rate limit or network error in any agent raises out of `runPipeline()`. It should return the original prompt instead. Only `tokens.py` and Agent 1's `llmReview()` catch `APIError` today
- **`.env` is not loaded:** none of the agents call `load_dotenv()`, so the key has to be exported in the shell. Without it the first Claude call fails with "Could not resolve authentication method"
- ~~**A failed optimization costs more than it could save:** 3 attempts are 6 LLM calls (7 if Agent 1 ran its LLM review), all in sequence before the user gets an answer. `MAX_OPTIMIZATION_ATTEMPTS = 3` is a guess and should be tuned on real prompts~~ **Fixed.** The orchestrator calls the Optimizer once: at most 4 Optimizer calls and 2 Validator calls (`MAX_TOOL_TURNS`, `MAX_VALIDATIONS`), and `MAX_OPTIMIZATION_ATTEMPTS` is gone (11/12/2026)
- ~~**No minimum saving:** only a rewrite that saves 0 tokens is skipped~~ **Fixed (10/30).** A rewrite must save at least 5 tokens and 2% of the prompt, and a prompt under 15 tokens skips the Optimizer. The percentage is low because a long code block with a polite wrapper can save many tokens but few percent. All three values are guesses, to tune on real runs
- ~~**Whether to optimize depends only on Agent 1's rule checks for prompts under 500 tokens:** e.g. the dragon prompt has 2 filler hits (the threshold is 3), so no issue is flagged and the prompt is returned as-is~~ **Fixed (10/27)**, see Agent 1's limitations: the Auditor now estimates removable tokens, and the LLM review starts at 150 tokens
- **No cost on the result:** the docstring mentions cost savings, but `OrchestrationResult` only has `tokensSaved` and `percentSaved`
- **The rewrite is only kept for attempts that were validated:** a rewrite dropped for saving no tokens is not recorded in `attempts`
- `import os` and `OptimizationResult` are imported but not used
- No live test of the full pipeline yet
- Nothing in `backend/` or the extension calls `runPipeline()` yet

### Tests (`tests/test_orchestrator.py`, offline)

| Test                                                    | Checks                                                                                                            |
| ------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `test_runPipeline_no_issues_skips_optimization`       | No audit issues → original returned, Agents 2 and 3 not called, no attempts                                      |
| `test_runPipeline_first_attempt_passes`               | A rewrite that passes first time becomes `finalPrompt` and the loop stops                                       |
| `test_runPipeline_forwards_target`                    | The target is passed to the Auditor and the Optimizer                                                             |
| `test_runPipeline_defaults_to_chatgpt`                | Without a target, the pipeline uses `chatgpt`                                                                   |
| `test_runPipeline_retries_with_validator_feedback`    | A rejected rewrite goes back to Agent 2, which revises it in the same call                                         |
| `test_runPipeline_does_not_mutate_audit_issues`       | The retry feedback is not added to `auditResult.issues`                                                         |
| `test_runPipeline_all_attempts_fail_returns_original` | After `MAX_VALIDATIONS` rejections the original is returned with `wasOptimized = False` and 0 saved            |
| `test_runPipeline_unvalidated_rewrite_is_never_returned` | Agent 2 is called once, and a changed rewrite it returns unvalidated is never used                            |
| `test_runPipeline_no_savings_returns_original`        | A rewrite that is unchanged or longer (2 cases) is not validated, retried or returned                             |

Current result: `63 passed, 2 deselected` across all five offline test files (auditor 6, optimizer 31, validator 9, orchestrator 11, tokens 6). The 2 deselected are the live validator tests.

---

## Private data redaction (`llm/redaction.py`)

### Status: Working and tested offline, and checked once against the real API (11/16/2026): the Optimizer kept every placeholder and neither call's request or reply held a raw value. Not yet run over the full eval set

### What it does

Before a prompt leaves this machine, its secrets and personal data are replaced with placeholders, and the replies
get the real values back. Claude never sees them; every local step works on the real text.

```
"...email billing@northwind.com ... the API key is sk-proj-Xq81... call 1-800-799-7233"
        │ mask (local)
        ▼
"...email [EMAIL_1] ... the API key is [API_KEY_1] ... call [PHONE_1]"  ──► Optimizer / Validator / count_tokens
        │ restore (local), in the reply's text and tool calls
        ▼
edits applied to the real text → lock check: every value still there → result with the real values
```

| Found | How | Placeholder |
|---|---|---|
| Private key blocks; Anthropic, OpenAI, AWS, GitHub, Slack, Stripe, Google keys; JWTs; bearer tokens | regex (`SECRET_PATTERNS`) | `[PRIVATE_KEY_n]`, `[API_KEY_n]`, `[TOKEN_n]` |
| The password in `scheme://user:PASSWORD@host`; a credential-looking value after `password` / `api_key` / `secret` / `token` = or : | regex (8+ characters with a letter and a digit, so "password: required" isn't one) | `[PASSWORD_n]` |
| Emails | regex | `[EMAIL_n]` |
| Phone numbers, card numbers, IBANs, IP addresses, US SSNs | Microsoft Presidio on `en_core_web_sm` (`REDACT_ENTITIES`) | `[PHONE_n]`, `[CARD_n]`, ... |
| Names | Presidio `PERSON`, **opt-in** | `[NAME_n]` |

Where it applies:
- **Every Claude request in a run.** `runPipeline` opens a session over the prompt and the person's answers;
  `llm_calls.createMessage` sends the masked request and restores the reply. The Optimizer's edits name
  placeholders ("replace '...email to [EMAIL_1]'") and are restored before they're applied, so they match the real
  sentence. A note in the system prompt tells the model to keep every placeholder as written.
- **Claude token counts.** `count_tokens` gets the masked text; the count is adjusted for the placeholders locally
  and marked as an estimate (`exact: false` in the MCP server).
- **The lock check.** A rewrite that drops or changes a private value, or leaves a placeholder in, is refused, so a
  value can't be lost on the way through the model.

### Design decisions

- **Names are off by default, measured.** On the 1,000 eval prompts, Presidio's `PERSON` on the small spaCy model
  flagged 129 spans, many not names: "Format", "Convert", "Django", "Kafka", "Java", "int(number". Masking "Convert"
  changes the request. Emails, phone numbers and IP addresses: 9 spans, all real. No secret pattern fired on any eval
  prompt. Presidio adds 2.5 ms per prompt at p50 (5.8 ms p95) and loads in 0.2 s.
- **Emails by regex, not Presidio.** Presidio's email recognizer missed an email in a URL path, ran another into the
  path before it, and validates domains with `tldextract`, which downloads the public suffix list on first use.
- **Phone numbers at score 0.4.** That's a number the `phonenumbers` library validated with no "phone" or "tel" near
  it; at 0.5 "call 1-800-799-7233" was missed. Nothing else on the eval set scores under 0.6.
- **Mask at the one place requests are sent**, not in each agent. Every agent request goes through `createMessage`,
  so a new agent is covered without thinking about it, and traces record what was actually sent (the masked text).
- **Deterministic masking keeps the cache.** The same value always gets the same placeholder in a run, and the
  Optimizer's history is re-masked the same way every turn, so its cached conversation is sent byte for byte the
  same. The note goes after the cached system prompt, so that cache holds too. Thinking blocks are signed by the
  API, so they're never changed (they already hold placeholders).
- **Nothing detected until a request is made**, so the free pass costs nothing extra. A prompt with nothing private
  is sent exactly as before.
- **A placeholder the prompt already uses** (a template's own `[EMAIL_1]`) is skipped when numbering.

### Known gaps

- Names, addresses and customer IDs aren't masked by default (see above). A larger spaCy model would make `PERSON`
  usable; it's a 500 MB+ download.
- Eval-only calls outside `runPipeline` (the Opus judge, `--answers`) aren't redacted; they run on the eval set.
- The prompt is still saved to Supabase as written, and local / LangSmith traces of `runPipeline` record it (dev only).

---

## Tracing: local, OpenTelemetry or LangSmith (`observability/tracing.py`, `observability/local.py`, `observability/otel.py`)

### Status: OpenTelemetry backend with the GenAI semantic conventions added, safe for production with content capture off (11/16/2026). Local SQLite tracing and the `scripts/traces.py` viewer added (11/15/2026). LangSmith tracing wired up for dev and eval runs (11/10/2026). Neither is used in production

### What it does

Each `runPipeline` call becomes one trace, showing every step and the full content of each Claude call:

```
runPipeline                     metadata: target, llm, promptTypes, dbRunId (the backend's run_id)
├─ Auditor
├─ localRewrite
└─ Optimizer
   ├─ optimizer [llm]           one per turn: system prompt, messages, tools, reply, token usage
   ├─ runTool                   submit_rewrite / use_local_rewrite / ask_user, and what it returned (refusals too)
   │  └─ validateSubmission
   │     └─ Validator
   │        └─ validator [llm]
   └─ optimizer [llm]           the next turn, after a refusal or a Validator rejection
```

The database already keeps each call's tokens, cost and latency (`saveLLMCall`). A trace adds what the DB doesn't store:
the exact request and reply, so you can see why the Validator rejected a rewrite or why the Optimizer used 4 turns.

Two backends, picked on every call (`tracing.activeBackend`), so call sites never change:

- **Local** (`LOCAL_TRACING=true`): spans go to a SQLite file on this machine, `LOCAL_TRACES_DB` or `evals/traces.sqlite`
  (gitignored). Stdlib only, no account, no quota. Takes priority over LangSmith when both are on.
- **OpenTelemetry** (`OTEL_TRACING=true`): spans by the GenAI semantic conventions, sent over OTLP to whatever
  `OTEL_EXPORTER_OTLP_ENDPOINT` points at. Takes priority over LangSmith.
- **LangSmith** (`LANGSMITH_TRACING=true`, plus `LANGSMITH_API_KEY` and `LANGSMITH_PROJECT`; `langsmith` is in
  `requirements-dev.txt` only).

### OpenTelemetry (`otel_tracing.py`)

The same tree as OpenTelemetry spans named by the [GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/),
so any OpenTelemetry backend shows it as an LLM trace without code that knows about the vendor:

| Step | Span | Main attributes |
|---|---|---|
| `runPipeline` | `invoke_workflow runPipeline` | `gen_ai.operation.name`, `gen_ai.workflow.name`, and `tokenwatching.*` (target, llm, promptTypes, dbRunId, tags) |
| Optimizer, Validator | `invoke_agent Optimizer` / `invoke_agent Validator` | `gen_ai.agent.name`, `gen_ai.provider.name=anthropic` |
| Each Optimizer tool call | `execute_tool submit_rewrite` (etc.) | `gen_ai.tool.name`, `gen_ai.tool.type=function` |
| Each Claude API call | `chat claude-haiku-5-5` (kind CLIENT) | request model and max_tokens; response id, model, `finish_reasons`; `gen_ai.usage.input_tokens` (cache included), `output_tokens`, `cache_read.input_tokens`, `cache_creation.input_tokens`; `tokenwatching.cost_usd`, `tokenwatching.agent` |
| A Validator verdict | event `gen_ai.evaluation.result` on the Validator span | `gen_ai.evaluation.name=intent_preserved`, `score.value`, `score.label` (pass/fail) |
| Auditor, localRewrite, ... | internal span under its own name | |

Under the MCP server, the MCP SDK's own `tools/call <tool>` span is the parent, so a call is one trace from the
client's request down to each Claude call.

To use:

```
docker run -d --rm --name jaeger -p 16686:16686 -p 4318:4318 jaegertracing/jaeger:latest     # local backend, UI on :16686
OTEL_TRACING=true python3 scripts/run_pipeline.py "Please write me a poem about cats, thanks!"
OTEL_TRACING=true OTEL_TRACES_EXPORTER=console python3 scripts/run_pipeline.py "..."   # spans to stderr, no backend
```

Other backends need only `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS` (check each vendor's docs
for the current values): a Datadog Agent or Grafana Alloy with its OTLP receiver on, Honeycomb, or LangSmith's OTLP
endpoint (`https://api.smith.langchain.com/otel`, headers `x-api-key=...,Langsmith-Project=...`). For Azure Monitor /
Application Insights, call the Azure Monitor OpenTelemetry distro's `configure_azure_monitor()` at startup, or run an
OpenTelemetry Collector with its Azure Monitor exporter. `setup()` uses a provider the app already registered.

Design decisions:

- **Content is opt-in, so it can run in production.** Prompts, replies, system prompts, tool arguments and function
  inputs/outputs go on spans only with `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` (the variable the
  GenAI instrumentations use). Without it a span holds names, timings, models, token counts, cost and errors.
- **Standard configuration only.** Exporter, endpoint, headers, service name and resource attributes come from the
  `OTEL_*` variables, so switching vendors is a config change. `OTEL_TRACING` is the only switch of our own.
- **`input_tokens` is the total.** The conventions want every input token counted, while Anthropic's
  `input_tokens` leaves cached tokens out, so cache reads and writes are added in and also given apart. Cost uses
  `config/prices.yaml` the same way `llm_calls.callFromResponse` does, so a dashboard and the DB agree.
- **Attribute names are constants in the module**, not imports from `opentelemetry-semantic-conventions`, whose GenAI
  attributes are deprecated there (they moved to the GenAI conventions repo).
- **The global provider is set up on first use**, or at startup in the MCP server, so the SDK's first `tools/call`
  span already has a provider. Batched spans are flushed at exit, so a short script loses none.

### To use (local)

```
LOCAL_TRACING=true python3 scripts/run_pipeline.py "Please write me a poem about cats, thanks!"
LOCAL_TRACING=true python3 scripts/eval_baseline.py --label phase10 --only long

python3 scripts/traces.py list [--tag phase10] [--case long-system] [--errors]   # newest traces
python3 scripts/traces.py show 9932057e [--full] [--system]                     # one trace as a tree
python3 scripts/traces.py serve                                                  # web viewer, http://127.0.0.1:8765
python3 scripts/traces.py prune --older-than 14d
```

`show` takes the first few characters of a trace id. Each step gets a one-line summary: an llm span's model, tokens,
stop reason and tool calls; a `runTool` span's "refused: ..." or "ok"; a Validator span's verdict. `--full` adds
every step's inputs and outputs and prints each Claude call as a chat (system prompts shortened unless `--system`).
`serve` lists traces, shows the step tree and each step's inputs, outputs and metadata, with Claude calls as a chat.

Eval runs: each case is one `evalCase` trace (in the opt-in flow, both passes are under it), tagged `eval` and the
`--label`, with `caseId`, `category`, `expect` and `repeat` as metadata. Each record in the `.jsonl` gets its
`traceId`, so `show <traceId>` opens the run behind any result.

### Design decisions

- **Local and LangSmith: dev and evals only.** Both store the prompts people type in plain text. The production image installs
  `requirements.txt` alone, so it can't reach LangSmith, and local tracing is off unless `LOCAL_TRACING` is set.
  Keep it unset on the server.
- **Off unless asked.** Every helper is a no-op with neither backend on, and no trace file is created.
- **Local Claude calls are recorded in `llm_calls.createMessage` (`tracing.llmSpan`), not by wrapping the client.**
  The backend sends each person's calls on `client.with_options(api_key=...)`, a copy a client wrapper isn't on, and
  every Optimizer and Validator request goes through `createMessage`. For LangSmith the clients are still wrapped
  (`wrap_anthropic`), and `llmSpan` records nothing, so no call is recorded twice.
- **A span is written when it ends**, so a crash can leave a run's finished steps without its root; `show` still
  prints them. Recording never raises: values JSON can't encode are stored as their fields or repr, a field over
  1,000,000 characters is cut to a preview, and a write that fails is logged once.
- **Arguments that aren't data are left out** of span inputs (`withoutInputs`): the hook (it holds the Supabase
  client), `validate`, `onCall` and the Optimizer's `ToolContext`, plus `self` on methods.

---

## Intent detection (`analysis/intent.py`)

### Status: Working and tested offline, used by the orchestrator for must-preserve lists and the local task check (10/22/2026)

### What it does

`detectIntent(prompt)` uses spaCy (the Auditor's `loadNlp()`, no API call) to find what a prompt asks the model to do. Each request becomes an `Action` with a class (`generate`, `transform`, `fix`, `explain`, `extract`, `compare`, `classify`, plus `question` and `unclear`), its verb and the thing it acts on:

| Prompt                                                           | Action                                                  |
| ---------------------------------------------------------------- | ------------------------------------------------------- |
| "Could you please help me fix this bug?"                         | `fix`, "this bug"                                     |
| "I was wondering if you could help me come up with some names?"  | `generate`, "come up", "some names"                   |
| "Give me a quick summary of the French Revolution."              | `extract`, "a quick summary of the French Revolution" |
| "How do I reverse a list in Python?"                             | `question`                                            |
| "Can you help me with my essay?"                                 | `unclear`, "my essay"                                 |
| "Keep it short." / "Don't write code." / "I have a knee injury." | nothing (constraint or context)                         |

The orchestrator uses it in two places:

- **`buildMustPreserve()`** lists each task (`describeIntent()`), plus every constraint and number lock, and the Optimizer gets that list in its message on every attempt (`mustPreserve`). Before, it only found out what it had to keep after a rejection.
- **`findIntentChanges(original, rewrite)`** runs next to `findBrokenLocks()` before the Validator. A rewrite that drops or changes a task ("Explain how recursion works" → "Write a recursive function"), drops what a task acts on ("cover letter" → "resume", "French Revolution" → "Russian Revolution") or turns "X or Y" into "X and Y" is rejected without a Validator call, and the reason goes back to the Optimizer.

`locks.py` also gained **number locks**: every number in the prose must still be in the rewrite, as digits or a word ("five" = "5", "1,000" = "1000"). Constraint locks only compare words, so "Never return more than 100 rows" → "...10 rows" used to pass.

### To test: pytest tests/test_intent.py -v

### Design decisions

- **The verb may change, the class may not:** "Could you create" → "Write" is fine, "Explain" → "Write" isn't. A question may become "Explain..." (`COMPATIBLE_CLASSES`), since that's the usual rewrite of "How do I...?"
- **Only the object's main noun and proper nouns are checked:** "List 5 common causes" → "List 5 causes" is allowed, "a Python function" → "a function" isn't (names have to be copied exactly anyway)
- **`unclear` tasks aren't checked:** the rewrite may state them more plainly. The must-preserve line tells the Optimizer not to guess what they mean
- **Workarounds for `en_core_web_sm` mistakes:** the polite clause is used when the root is something else ("..., it's really bugging me"), and a command verb tagged as a noun ("List", "Debug") is still found
- **"make it short" next to another task is a constraint**, not a second `transform` task
- **Non-English prompts aren't parsed:** the small English model turns them into nonsense actions, so `detectIntent()` returns `isEnglish = False` with no actions, and the task check is skipped (decided by counting common Spanish/French/German/Italian/Portuguese function words against English stop words)
- **All numbers are locked, even in backstory** ("stuck on this for 3 hours"): a false rejection costs a retry, but a false acceptance changes the request. The Optimizer is told the numbers up front, so it usually keeps them the first time

### Known limitations / things to revisit

- `en_core_web_sm` still misparses some prompts: in "Compare Python, Go or Rust", "Go" is read as a verb, so the object is just "Python"
- Objects are the main noun phrase only: "What is the capital of France?" gives "the capital"
- The output-format, audience and length slots are extracted by `style.py` (11/8/2026), not here: tasks, rules and numbers are checked here, tone, wording, length, format and audience there
- Verb lists are hand-made. An unknown command verb ("Draft" is known, "Jot down" isn't) is skipped rather than guessed
- `findIntentChanges()` hasn't been run on real Optimizer output yet. The false-rejection rate should be measured before relying on it

---

## Style requirements (`analysis/style.py`)

### Status: Working and tested offline. Used for the must-preserve list and as a local check on every rewrite (11/8/2026). Not yet confirmed with an LLM eval run

### What it does

`findStyle(prompt)` uses spaCy (the Auditor's `loadNlp()`, no API call) to find what the prompt asks the answer to be like, in five families, and groups the words that ask for the same thing:

| Family   | Example groups                                                          | Prompt → requirement                                                         |
| -------- | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| tone     | professional / polished / businesslike / formal; friendly / warm / encouraging; casual | "Keep the tone professional. ... polished and businesslike. Don't be too casual." → professional (asked 2 times), not casual |
| wording  | plain / simple / clear / easy / no jargon                               | "Use plain language. Avoid jargon and keep the wording simple." → plain (asked 2 times) |
| length   | short / brief / concise / quick, and the opposite: long / detailed      | "Keep it short. It shouldn't be long." → short (asked 2 times)               |
| format   | bullets, numbered, table, JSON, CSV, YAML, Markdown, headings, paragraphs | "Use bullet points. Format it as a bulleted list." → bullets (asked 2 times) |
| audience | kids, beginners, parents / families, students, managers / boss, ...     | "The audience is families with young kids. It's for parents..." → parents, kids |

It's used in two places:

- **`buildMustPreserve()`** (orchestrator) adds one line per family after the tasks, rules, numbers and options: `tone: professional / polished / businesslike (asked 2 times, once is enough); not casual`. Words joined by "/" are one requirement, so the Optimizer knows it can say them once instead of keeping every repeat
- **`findDroppedStyle(original, rewrite)`** runs in `findRewriteProblems()`, so a rewrite that drops a requirement ("professional" gone) or flips it ("not casual" → "casual", "short" → "detailed") is refused without a Validator call. Any word of the group keeps it, so merging repeats passes

### To test: pytest tests/test_style.py -v

### Design decisions

- **Only words about the answer count.** A style word counts in a sentence that gives an instruction (imperative, "you", "the tone should...", "It should...", "I need...") and only where it describes the answer (a complement of the request's verb, a word on what it makes, or on a noun like "tone"). So backstory ("It's been a really long week"), the person's own message ("Quick question:"), their material ("Turn these bullet points into an email", "our `orders` table") and content ("a packing list for staying warm") ask for nothing
- **The original is read strictly, the rewrite leniently.** A rewrite only needs a word of the group anywhere, with the same polarity, so "Tone: polished, not casual." keeps both requirements. A false extraction costs one Optimizer retry; a strict reading of the rewrite would reject good terse rewrites
- **Negation flips a word, not the group:** "It shouldn't be long" asks for short, "Avoid jargon" for plain wording, and "Don't be too casual" is its own requirement (not casual)
- **Comparatives don't count:** "no shorter than 32 characters" is an exact limit, and its number is already locked (`locks.py`); "make it shorter" is a direction the task carries
- **Groups are general English, not the eval's template sentences.** The composed eval cases reuse 7 repeat pairs; adding those sentences as patterns would flip the cases without generalizing

### Measured (offline, 11/8/2026)

- **False rejections:** 0 of 480 known-good rewrites (the hand-written `direct` forms in `evals/sources/` plus the composed cases' direct forms). Three rules came from this set (friendly and encouraging are one tone, a clause's own subject is checked, comparatives don't count), so it isn't held out
- **Held out:** 0 of 81 distinct rewrites accepted in earlier eval runs (`evals/results/*.jsonl`) are rejected
- **Coverage:** 142 of the 1000 eval prompts have at least one requirement; 54 ask for one in 2+ sentences
- **No effect on the free path:** the 1000 prompts end exactly as before with `llm=False` (all 178 local rewrites still pass)

### Known limitations / things to revisit

- The gate doesn't use it yet. 46 of the 54 prompts with a repeated requirement are returned unchanged by the Auditor's gate, so the Optimizer never sees their line. Flagging "asked 2+ times" as an Auditor issue (like `findRepeatedLengthWording`) would reach them
- Word groups are hand-made; a tone word not in a group ("snarky") isn't found, and "Don't make it a long description" is missed by the small model's parse
- Terse prompts in "Tone: warm, casual." form aren't read: `proseOf()` drops a comma list after a colon as pasted material
- English only, like `intent.py`

---

## Vagueness detection (`analysis/vagueness.py`)

### Status: Working and tested offline. The report is on every `OrchestrationResult` and in the backend response; the extension asks its questions under a vague result and sends the answers back (11/18/2026)

### What it does

`findVagueness(prompt)` scores how vague a prompt is, locally with spaCy (no API call), and says which words made it so, the same way `detectSignals()` does for prompt types. Each signal comes with a ready-made clarifying question:

| Kind            | Points | Example                                              | Question                                                                       |
| --------------- | ------ | ---------------------------------------------------- | ------------------------------------------------------------------------------ |
| missing slot    | 2      | "Review my PR." (nothing to look for)                | "What should I look for in the PR: bugs, readability, design, performance, or something else?" |
| empty reference | 2      | "Fix **this**." with nothing attached          | "What does "this" refer to? Paste it or name it."                              |
| judgement word  | 1      | "Make it **better**."                          | "What would "better" look like when it's done?"                                |
| fuzzy amount    | 1      | "Add **a few** examples."                      | "How much is "a few"? Give a number if it matters."                            |
| ambiguous word  | 1      | "**Test** it."                                 | "Should I write tests, or run it and report what happens?"                     |
| open scope      | 1      | "Add **anything else you think is relevant**." | "What exactly should ... cover?"                                               |
| optional        | 0      | "**Maybe** add tests."                         | none: it's protected, not vague                                                |

Missing slots depend on the task (`intent.py`): fix needs the input and what goes wrong, generate needs a length (long-form writing), a language (code) and an audience (writing for readers), transform needs a direction ("improve" toward what?) or a target language/format, compare needs criteria, classify needs categories, and an `unclear` task is missing the action itself (unless it describes a problem: "my script keeps crashing, can you help?" is a fix). Each slot's question offers options that fit what the task is about (`domainOf()`: code, writing, design, data or study, read from the object first and then the sentence), so a PR review is asked about bugs and readability rather than price, and "fix the formatting" isn't asked for an error message. Two slots apply to any task: a programming request with no language ("Explain recursion", "How do I reverse a list?", "I want to learn to code") asks which language, unless the person's own code is the subject (pasting it shows the language); and a broad school subject with no topic ("Help me with my math homework", "Teach me the basics of chemistry") asks which topic, with options that fit the subject. The report has the `score`, a `level` ("clear" under 2, "somewhat vague" from 2, "vague" from 4), up to 3 `questions` (highest points first) and the `optionalParts`.

### The Optimizer never resolves vagueness

- **System prompt:** new rules say to keep options ("maybe add tests") and to keep a vague prompt exactly as vague, never adding a length, number, audience or criterion
- **Added numbers are rejected locally** (`locks.py`): "a short story" → "a 500-word story" is a guess, so it fails without a Validator call
- **Options must stay optional** (`findDroppedOptions()`, run with the other local checks): "Maybe add tests" → "Add tests" or dropping it entirely is rejected. Options are also in the must-preserve list as "optional (keep it optional): ..."
- **The Auditor doesn't count option words as filler:** "maybe" in "Maybe add tests" carries meaning, so it isn't counted as removable
- **Questions go to the user:** `OrchestrationResult.vagueness` (also in `backend/schema/orchestrator.py`) carries the questions for the extension to show. This is better than letting the Optimizer guess, and a clarification of ~10 tokens is cheaper than a retry

### To test: pytest tests/test_vagueness.py -v

### Design decisions

- **Templates, not an LLM, for the questions:** each signal already knows what's missing, so the question costs nothing
- **Slots are looked for in the whole prompt:** "Write a blog post. It's for developers." fills the audience in another sentence
- **Code, URLs, quoted and pasted text are the user's material, not their wording:** they're removed before looking for vague words, and they count as attached input for "this" / "the file"
- **One gap counts once:** "Fix this." reports the empty "this", not also "what to fix". A direction question that quotes a judgement word ('What should "cleaner" mean for the code...') replaces that word's own question. Repeated length words ("quick... short... nothing too long or detailed") are one signal
- **Material first:** among questions with equal points, "What does 'it' refer to?" comes before the rest, since nothing else can be answered until the person says what "it" is
- **Small talk isn't vague:** "Good morning", "I hope your day is going great" and "Thanks, that's perfect!" aren't judgement words (`isSmallTalk()`)
- **Checked against the Optimizer's own examples:** all of them score 0 or 1, so specific prompts don't get questions

### Known limitations / things to revisit

- The point weights and thresholds (2/1, levels at 2 and 4) are the suggested starting values; they should be tuned on real prompts, like the Auditor's thresholds
- Word lists are hand-made and English only (non-English prompts get an empty report)
- Earlier conversation isn't visible: "Fix the login bug" asks for the code even if the user pasted it a message ago
- The extension doesn't show the questions yet, and no "tokens saved by avoiding a retry" estimate is shown
- "List assumptions next to the rewrite" (a field on `Rewrite`) and "fill the gap with the type's safe defaults" aren't done: the Optimizer is only told not to guess

---

## LLM call records (`llm/calls.py`)

### Status: Wired into the backend (11/8/2026). Every Optimizer turn and Validator call is saved to the `llm_call` table. Checked with one live `scripts/run_pipeline.py` run

### What it does

- `createMessage(client, agent, onCall, **request)` sends the request with `client.messages.create` and passes an `LLMCall` to `onCall`: the agent, model, tokens, cost, latency, and whether it succeeded
- `optimizePrompt` and `validatePrompt` take `onCall`, and the orchestrator passes `hook.saveLLMCall`. The backend's `RunOrchestrator.saveLLMCall` inserts the row under the run and the user
- Each validation's `llm_call_id` points to the Validator call that made it. A filler-only or lock-check validation has no Validator call, so its `llm_call_id` stays empty
- `scripts/run_pipeline.py` prints each call and the run's total LLM cost

### Design decisions

- **Cost from `config/prices.yaml`:** cache reads and writes are priced at their own rates (`tokenPrices`, which the eval uses too). `input_tokens` in the table counts cache reads and writes as well, so add up `cost`, not `input_tokens` times a price. A model the file has no price for is saved with no cost
- **Failed calls are saved too:** an `APIError` (timeouts included) is saved with `succeeded = false`, no tokens and the error. It's then raised as before. A refused or cut-off reply was still billed, so it keeps its tokens but is saved as failed
- **A callback, not the hooks object:** the Optimizer and the Validator only get `onCall`, the same way the Optimizer gets `validate`. They don't depend on the backend, and `agents/` no longer imports anything from `backend/`
- **`count_tokens` isn't recorded:** it's free, and the eval's `CallRecorder` still tracks it

### Tests (`tests/test_llm_calls.py`, `tests/test_service_orchestrator.py`, offline)

---

## Agent 4: the Overseer (`scripts/overseer/oversee.py`, `agents/validate/lessons.py`)

Added 11/17/2026. A goal-based loop that teaches the Validator from its mistakes, a little like RLHF but with no training: the reward is the label on each calibration pair, and what changes is a lesson memory the Validator reads, never its prompt or thresholds.

**Built to cost almost nothing.** The Overseer itself makes no model calls:

| Step | How | API calls |
|---|---|---|
| Ground truth | `label` in `evals/results/calibration-large.jsonl` | 0 |
| Current mistakes | the Validator verdicts saved in the same file | 0 |
| Diagnose | missed bad rewrites grouped by mutation, rejected good ones by category | 0 |
| Write a lesson | a fixed rule per group (`MUTATION_LESSONS`, `CATEGORY_LESSONS`) + the group's shortest example; the why comes from the saved Opus verdict | 0 |
| Pick lessons live | word overlap (Jaccard) + prompt-type match, at most 2 and 300 tokens | 0 |
| Check a lesson | the Haiku Validator on the group's other train pairs + the held-out pairs, cached by request | ~80 a try, about $0.015 |

**The loop:**
1. Pairs are split 70/30 into train and held-out by a hash of `baseId`, so a prompt's good and bad rewrites stay together and no lesson carries a held-out answer. A pair is never judged with a lesson made from its own case.
2. Goals, on held-out: catch rate ≥ 0.95, false-alarm rate ≤ 0.03 (`--goal-catch`, `--goal-false-alarm`).
3. Each iteration drafts one lesson for the biggest group of train mistakes (two or more pairs), re-judges, and keeps it (`active`) only if the group has fewer mistakes and held-out catch doesn't fall and false alarms don't rise. Otherwise it's `retired`, and stays in the file as a record.
4. It stops when the goals are met, no group is left, `--max-iterations` is reached, or the next check wouldn't fit in `--max-calls` / `--budget-usd` (checked before anything is sent).

**Where the money goes, and how it's kept down:**
- Verdicts are cached in `evals/validator_cache.sqlite` (gitignored) by `sha256(model, system prompt, message)`. A pair with no lesson keeps its saved verdict. Once a run has kept lessons, the next run re-judges every pair under them once; an unchanged loop after that makes no calls.
- `--dry-run` prints the baseline, the mistake groups, the candidate lessons and the first iteration's estimated cost, and opens the cache read-only.
- The Message Batches API would halve the price, but at about a cent an iteration it isn't worth the waiting and the code.

**Live cost:** `SubmissionValidator` picks lessons once per request (`selectLessons`, local) and sends them with each review, in the message, so the Validator's system prompt doesn't change. That's at most about 300 input tokens a call. `VALIDATOR_LESSONS=off` turns it off for A/B runs or a rollback.

**Known limits:**
- The Validator isn't deterministic, and the groups are small (the biggest has 6 train pairs), so a lesson can be kept on luck. `generate_pairs` can add pairs to a group before a lesson is tried on it. Each lesson records the numbers it was kept on (`metrics`); retire one by setting its `status` to `retired`.
- After a lesson is kept, only its group and the held-out set are re-judged in that run, so a lesson that breaks other train pairs shows up in the next run's mistake groups, not in this one.
- Only the Validator learns. The Optimizer could read the same lessons, but checking that costs a full Optimizer run per pair.
- The reward is the calibration set only. User feedback could be a second source later, with the same lesson format.

### Running every day with no one watching (`.github/workflows/overseer-daily.yml`)

At 06:17 UTC GitHub Actions runs `oversee.py --generate 14 --confirm --audit --max-active 8 --max-calls 500 --budget-usd 0.10`, then opens a PR with `config/lessons.jsonl`, the new pairs and the run's report, and squash-merges it when every guard passes. A failed guard leaves the PR open with the reason; the run's report is also the job summary.

What keeps it safe without a reviewer:
- **Spend:** `--budget-usd` and `--max-calls` are checked before every batch of calls. The verdict cache is kept between runs (`actions/cache`), so a quiet day costs about $0.003 (14 new pairs judged once).
- **New data every day:** `--generate` makes new labeled pairs across every mutation and good rewrites, seeded by the date, so the loop keeps finding mistakes after the calibration set is learned.
- **Luck:** `--confirm` re-checks a lesson that passed with fresh calls and keeps it only if it passes again.
- **Lessons that stop helping:** `--audit` re-judges the held-out pairs without the active lesson audited longest ago and retires it if they do strictly better without it.
- **Growth:** `--max-active 8` caps the memory; only 2 are shown per call.
- **Merging:** `guardProblems` blocks the merge when held-out results ended worse than they started, more than 5% of calls failed, or held-out pairs have no verdict. The job also runs pylint and the tests itself, since a PR opened with the workflow's token doesn't trigger CI.
- **Production:** lessons live in `config/`, which the backend image copies (they were in `evals/` before, which it doesn't, so production never had them). `VALIDATOR_LESSONS=off` turns them off without a deploy of new lessons.

Commits and PRs are made as `github-actions[bot]`. One-time setup: Settings > Actions > General > "Allow GitHub Actions to create and approve pull requests", and the `ANTHROPIC_API_KEY` repository secret (also used by `validator-live.yml`).

### The Overseer's tools (`scripts/overseer/tools.py`, `mcp_server/overseer.py`)

Free tools that let an agent (Claude Code, through the `overseer` MCP server) decide what to look at instead of the
loop's fixed "biggest group first". None calls the Claude API:

- `list_mistakes`: the mistake groups, with each pair's verdict under the active lessons when `oversee.py` cached one (`source: cache`), its saved verdict when no lesson applies (`saved`), or its saved verdict from before the lessons (`stale`).
- `inspect_pair`: the why behind a mistake: the Validator's reason next to the Opus judge's lost and added items, the lock check and the local judges.
- `generate_pairs`: fixes the small-group problem. It mutates eval cases not used yet (or the same case with a new seed, id `kind:case~2`) and saves the pairs with local checks only. `oversee.py` judges pairs without a saved verdict before the loop starts (`--no-extra-pairs` leaves them out). Some mutations run out: make-required applies to only 3 cases, all already in the calibration set.
- `query_traces` and `trace_disagreements`: real traffic. NLI catches 98% of bad rewrites but fails 40% of good ones on calibration-large, so a `likelyFalseReject` (NLI passed what the Validator failed) is strong and a `possibleMissedLoss` is a lead only. On the first 7 real verdicts, all 5 disagreements were `possibleMissedLoss` on polite prompts: NLI's known false alarms.

### Tests (`tests/test_lessons.py`, `tests/test_oversee.py`, `tests/test_overseer_tools.py`, offline)

---

## Next steps (with examples)

Updated 10/4/2026. Done since the last version of this list:

- ~~Use exact Claude token counts~~ → `tokens.py` (`target="claude"`).
- ~~Check the rewrite for a preamble before validating it~~ → no longer needed; the Optimizer's structured output puts the rewrite in its own field.
- ~~Create the pricing config~~ → `config/prices.yaml` exists. Reading it is still open (step 7).

**1. ~~Handle errors in the orchestrator.~~** Done (10/27/2026): `runPipeline()` catches `APIError` from the Optimizer and the Validator (timeouts included: 60s and 30s clients), stops, and returns the original prompt. The error is never fed back to the Optimizer as a rejection reason. It goes on `OrchestrationResult.error`, and the backend saves it to the run's `error_stage` / `error_message` while the run's status stays `done`.

**2. Move Agent 3 to structured output, like Agent 2.** This fixes three things at once: a cut-off reply no longer looks like a bad rewrite, a parse failure is no longer fed back to Agent 2 as a rejection reason, and `passed` can be computed from the score instead of trusted from the model:

```python
class Verdict(BaseModel):
    requirements: list[str]   # READ
    losses: list[str]         # ANSWER + CITE
    reasoning: str            # THINK
    score: int
    reason: str

passed = verdict.score >= 6
```

**3. Fix the Auditor's rule checks**, since for prompts under 500 tokens they alone decide whether anything gets optimized. Match filler words on word boundaries, and skip the ratio check for prompts that contain code or URLs:

```python
filler_hits = sum(len(re.findall(rf"\b{re.escape(w)}\b", text.lower())) for w in filler_words)
```

**4. ~~Add a minimum saving~~** Done (10/30/2026): see the Orchestrator's known limitations.

**5. Run the pipeline against the real API and turn the `__main__` cases into a live suite.** The Optimizer's 10 edge cases already print PASS/FAIL. As `pytest -m live` tests they could also record which attempt passed, tokens saved and latency. That gives real numbers for the open guesses: `MAX_OPTIMIZATION_ATTEMPTS`, the 1.6 ratio, the filler threshold of 3, and the pass score of 6. Also confirm that Agent 3's reply reaches the `SCORE:` line with `max_tokens=1024`.

**6. Connect the pipeline to the backend.** Add an endpoint that calls `runPipeline(prompt, target)` and saves the result, so the extension can use it.

**7. Read rates from `config/prices.yaml`** instead of the flat rate in `estimateCost()`, add `claude-sonnet-5-5` to the file, and add cost saved to `OrchestrationResult`.

**8. Load the API key from `.env`** (`load_dotenv()`, as `testing_agent.py` does) so the agents run without exporting the key first.

**9. One shared client and one place for model names.** Four modules each create an Anthropic client, and the models are `claude-haiku-5-5` (Auditor), `claude-sonnet-5-5` (Optimizer, `tokens.py`) and `claude-sonnet-4-6` (Validator).

**10. Add more live test cases for Agent 3** (dropped example, changed audience, a borderline rewrite) so changes to the prompt or model are checked against more than two cases.

**11. Cleanup (team decisions):** pick one naming convention (camelCase vs snake_case), move the `"""..."""` blocks above functions into docstrings to raise the pylint score, then raise `fail-under` back up from 4.0.
