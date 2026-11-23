# agents

The prompt pipeline: **Auditor → local rewrite → Optimizer → Validator**, run by `pipeline/orchestrator.py`
(`runPipeline`). Commands for running, testing and measuring it are in [COMMANDS.md](COMMANDS.md). Design decisions
and the bug history are in [docs/progress-log.md](docs/progress-log.md).

## Layout

| Package | What's in it |
|---|---|
| `pipeline/` | `orchestrator.py` runs the stages and decides whether the Optimizer is called. `results.py` holds `OrchestrationResult`. `hooks.py` holds `OrchestrationHooks`, how the backend saves each stage, and `CallCollector` |
| `audit/` | `auditor.py`, **Agent 1**: token count, cost, rule checks (filler, wordy phrases, textstat, spaCy), severity, and `maskProtected` |
| `rewrite/` | `optimizer.py`, **Agent 2**: the Claude tool loop and `findRewriteProblems`. `local.py`: the free rule-based rewrite. `edits.py`: the numbered sentences and the edits both rewriters make to them |
| `validate/` | `validator.py`, **Agent 3**: the structured verdict on a rewrite. `lessons.py`: the Overseer's lessons, which the Validator is shown |
| `analysis/` | Checks of what a rewrite must keep: `locks`, `intent`, `style`, `vagueness`, and `prompt_types`, which picks the rules for each type of prompt |
| `text/` | Shared primitives: `sentences.py` (splitting and repair), `patterns.py` (code block, URL and quote regexes), `nlp.py` (`loadNlp`, the shared spaCy model) |
| `llm/` | Everything about calling or pricing a model: `calls.py` (`createMessage`, `LLMCall`, prices), `tokens.py` (counting per target), `redaction.py` (masks private values before they're sent) |
| `observability/` | `tracing.py` is the one entry point. It dispatches to `local.py` (SQLite), `otel.py` (OpenTelemetry) or LangSmith |
| `paths.py` | Repo locations (`config/`, `evals/`). Build paths from these, not from `Path(__file__)` |

## Dependency rule

Imports only point down this list:

```
pipeline  →  audit · rewrite · validate  →  analysis  →  text
                       (llm and observability can be used from any layer)
```

`analysis/` and `text/` never import a stage. If a helper is needed by more than one stage, it goes in `text/` (or
`analysis/` if it reads meaning), not in the stage that happened to need it first. There are two deliberate
exceptions, both imports done inside a function:
- `audit.auditor.SentenceIndex` imports `rewrite.edits.splitSentences`, the Optimizer's own sentence numbering.
- `observability.otel` imports `llm.calls` for prices.

## Conventions

- `__init__.py` files stay empty: no re-exports. Import the concrete module (`from agents.rewrite import optimizer`)
  so `monkeypatch.setattr(optimizer, ...)` in tests patches the name the code actually looks up.
- Run a module on its own from the repo root as `python -m agents.analysis.locks`, not by its file path.

## Moved files

The flat layout (before 11/22/2026) maps to the current packages like this. Older progress-log entries and commit
messages use the old names.

| Old | New |
|---|---|
| `orchestrator.py`, `hooks/orchestrator.py` | `pipeline/orchestrator.py`, `pipeline/hooks.py` |
| `auditor.py` | `audit/auditor.py` |
| `optimizer.py`, `local_rewrite.py`, `edits.py` | `rewrite/optimizer.py`, `rewrite/local.py`, `rewrite/edits.py` |
| `validator.py`, `lessons.py` | `validate/validator.py`, `validate/lessons.py` |
| `intent.py`, `locks.py`, `style.py`, `vagueness.py`, `prompt_types.py` | `analysis/…` |
| `sentences.py` | `text/sentences.py` |
| `llm_calls.py`, `tokens.py`, `redaction.py` | `llm/calls.py`, `llm/tokens.py`, `llm/redaction.py` |
| `tracing.py`, `local_tracing.py`, `otel_tracing.py` | `observability/tracing.py`, `observability/local.py`, `observability/otel.py` |
| `testing_agent.py` | removed (scratch API connectivity script) |
