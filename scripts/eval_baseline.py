"""
Runs every prompt in an eval set through the agent pipeline and records how it did: what came out (optimized,
unchanged, accepted by the filler-only check, clarifying questions), tokens saved, whether anything the prompt needed was dropped,
Validator results, Optimizer turns, LLM calls, API tokens and latency. Makes real Claude API calls.

Run it before changing the agents to get a baseline, then again after, and compare the two summaries.
LLM output varies between runs, so use --repeat to average over a few runs before trusting a difference.
The default eval set, evals/prompts.jsonl, is built by scripts/build_eval_set.py from evals/sources/: edit the
sources and rebuild instead of editing the file, and use --only with a category to run a slice of it.

Usage:
python3 scripts/eval_baseline.py [--label baseline] [--repeat 1] [--only id-or-category ...] [--target chatgpt|claude]
python3 scripts/eval_baseline.py --compare evals/results/baseline.summary.json evals/results/phase1.summary.json
python3 scripts/eval_baseline.py --summarize phase1 [--saved-price-model claude-opus-5-5]
python3 scripts/eval_baseline.py --label phase5 --answers 50
python3 scripts/eval_baseline.py --cases evals/hf/hf.jsonl --label hf-free --free

Costs come from config/prices.yaml: what the pipeline's own API calls cost, what the tokens it saved are worth
on one send, the net of the two, and how many sends each saved prompt needs to pay the pipeline back.
--summarize recomputes a run's summary from its saved records, with no API calls.

savedValueUsd assumes the answer costs the same whichever prompt is sent. --answers N checks that on N rewritten
prompts: each rewrite, its original, and the original again are sent to the answering model (the saved-token
model), and the summary reports how the answer's length and the cost of a send changed, next to how much two
answers to the same original differ, overall and for each outcome (answerByOutcome). It doesn't hold for the
Optimizer's rewrites: in phase12 their answers grew 84 tokens, so a send of one cost more than the original's, and
savedValueUsd and breakEvenSends count the input only. These are extra API calls, made after the pipeline runs and
not counted as pipeline cost. With --summarize, they're added to a saved run instead.

--judge N asks an independent judge (scripts/judge.py, a stronger model than the Validator that never sees its
verdict) whether N of the rewritten prompts still ask for everything their original did. The summary reports the
share it says kept their meaning, by how the pipeline accepted them, and lists the ones it failed: each of those got
past the pipeline's checks. scripts/calibrate_judges.py measures how far the judge itself can be trusted. Like
--answers, it can be added to a saved run with --summarize.

Each run writes evals/results/<label>.jsonl (one record per prompt per repeat) and <label>.summary.json. Records go
to <label>.jsonl.partial while it runs and replace the old pair only once it finishes, so a run that stops early
leaves the last finished run's records and summary as they were. Whether a record met its case's expect is scored by
the eval set's own labeling bar (expectMet), and --summarize scores saved records again with the current rule.
"""
import argparse
import hashlib
import json
import math
import random
import statistics
import subprocess
import sys
import time
from functools import lru_cache
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from anthropic import Anthropic, APIError
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
load_dotenv(REPO / ".env")

from agents.audit import auditor  # noqa: E402

from agents.analysis import intent

from agents.rewrite import optimizer

from agents.llm import tokens

from agents.validate import validator

from agents.analysis import vagueness
from agents.llm.calls import LLMCall, tokenPrices, usageCounts, USAGE_KEYS  # noqa: E402
from agents.pipeline.hooks import OrchestrationHooks  # noqa: E402
from agents.rewrite.optimizer import findRewriteProblems  # noqa: E402
from agents.pipeline.orchestrator import fillerOnlyValidation, runPipeline  # noqa: E402
from agents.llm.tokens import DEFAULT_TARGET, TARGETS  # noqa: E402
from agents.observability.tracing import currentTraceId, traceable, traceContext, withoutInputs  # noqa: E402
from scripts.judge import JUDGE_MODEL, JudgeReplyError, judgeRewrite, makeClient as makeJudgeClient  # noqa: E402
#The labels' own bar, so a result is scored by the rule its case was labeled by (expectMet)
from scripts.build_eval_set import measuredLabel  # noqa: E402

DEFAULT_CASES = REPO / "evals" / "prompts.jsonl"
RESULTS_DIR = REPO / "evals" / "results"
PRICES_FILE = REPO / "config" / "prices.yaml"
#Per-process caches runCase clears before each case: token counts, and the local checks' parses by text
LOCAL_CACHES = (tokens.countClaudeTokens, tokens.estimateTokens, tokens.localTokenCount, intent.parseIntent,
                vagueness.optionalMarkers, auditor.maskProtected)
#The modules whose Anthropic client makes the pipeline's LLM calls, by the agent name they're recorded under.
#The Auditor no longer makes its own LLM call (11/4/2026: folded into the Optimizer's own first look, see
#orchestrator.MIN_TOKENS_TO_LET_OPTIMIZER_LOOK), so it's no longer one of these
LLM_AGENTS = {"optimizer": optimizer, "validator": validator}
OUTCOMES = ("optimized", "fillerOnly", "unchanged", "ask", "error", "crash")


#A short hash of what decides an agent's behavior: its model, system prompt and tools or output format
def fingerprint(*parts) -> str:
    text = "\n".join(part if isinstance(part, str) else json.dumps(part, sort_keys=True, default=str) for part in parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


"""
* @brief Which prompts a run measured, stamped on every record and listed in the summary.
* @post
* 1. optimizer and validator are fingerprints of each agent's model, system prompt and tools (or verdict format), so
*    two runs can be told apart by what the agents were sent even with uncommitted edits.
* 2. commit is the short HEAD hash and dirty whether the tree had uncommitted changes; both None outside git.
* 3. Computed once per process: the agent modules are imported once, so it can't change during a run.
"""
@lru_cache(maxsize=1)
def promptVersion() -> dict:
    def git(*args) -> str | None:
        try:
            return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True,
                                  timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    status = git("status", "--porcelain")
    return {
        "optimizer": fingerprint(optimizer.OPTIMIZER_MODEL, optimizer.OPTIMIZER_SYSTEM_PROMPT, optimizer.OPTIMIZER_TOOLS),
        "validator": fingerprint(validator.VALIDATOR_MODEL, validator.VALIDATOR_SYSTEM_PROMPT, validator.VERDICT_FORMAT),
        "commit": git("rev-parse", "--short", "HEAD"),
        "dirty": None if status is None else bool(status),
    }
#--answers: each measured case is sent three times, so the rewrite's effect on the answer can be told apart from how
#much one prompt's answer varies from run to run
ANSWER_ARMS = ("original", "rewrite", "repeat")
#Chat-level effort: the extension's prompts go to chat apps, and "low" keeps the eval's own spend down
ANSWER_EFFORT = "low"
ANSWER_MAX_TOKENS = 16000
#The answer calls are independent of each other and of the pipeline's timing, so they run in parallel
ANSWER_WORKERS = 8
#Fixed, so a rerun of the same eval set measures the same cases, and its confidence intervals come out the same
ANSWER_SAMPLE_SEED = 7
BOOTSTRAP_RESAMPLES = 10_000
#What each "expect" in the eval set accepts as a match
EXPECTED_OUTCOMES = {
    "optimize": {"optimized", "fillerOnly"},
    "unchanged": {"unchanged"},
    "ask": {"ask"},
}


"""
* @brief Loads the prices the eval's costs are computed with, from config/prices.yaml.
* @post
* 1. Returns (prices, savedTokenPrice). prices maps each model to its USD price per token for every
*    USAGE_KEYS field (llm_calls.py): cache reads are the input price less cache_read_discount, cache writes
*    the input price times cache_write_multiplier (5-minute) or cache_write_1h_multiplier (1-hour).
* 2. savedTokenPrice is the input price per token of savedModel, or of the file's saved_token_model:
*    what one token cut from a person's prompt is worth on a single send.
* 3. An unknown savedModel raises a KeyError naming it.
"""
def loadPricing(savedModel: str | None = None, path: Path = PRICES_FILE) -> tuple[dict[str, dict[str, float]], float]:
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    #The same per-token prices the backend records each LLM call's cost with (agents/llm/calls.py)
    prices = tokenPrices(config)
    savedModel = savedModel or config["saved_token_model"]
    if savedModel not in prices:
        raise KeyError(f"No price for {savedModel} in {path.name}")
    return prices, prices[savedModel]["input_tokens"]


#The model a saved token is priced at, which is also the model --answers sends prompts to
def savedTokenModel(savedModel: str | None = None, path: Path = PRICES_FILE) -> str:
    return savedModel or yaml.safe_load(path.read_text(encoding="utf-8"))["saved_token_model"]


#One JSON object per "\n"-separated line. Not splitlines(): it also splits at U+2028, U+2029 and other separators
#that json.dumps(ensure_ascii=False) leaves unescaped inside a string, which cut a prompt in two
def readJsonLines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


def loadCases(path: Path) -> list[dict]:
    cases = readJsonLines(path)
    for case in cases:
        case.setdefault("mustKeep", [])
        case.setdefault("category", "other")
        case.setdefault("expect", None)
    return cases


"""
* @brief Records every LLM call the agents make while a prompt runs.
* @post
* 1. Agent calls (Optimizer turns, Validator reviews) come in through the pipeline's own hook (RecordingHooks
*    .saveLLMCall -> record), the way the backend saves them. Wrapping the agents' clients missed every one: under a
*    run budget, createMessage sends on a copy of the client (calls.budgetedClient), so hf-llm recorded 0 calls and
*    $0 for 125 optimized runs.
* 2. Each call adds the agent, model, latency, stop reason and token usage (cache reads and writes
*    included) to calls, or the error type if it raised.
* 3. With target "claude", count_tokens calls are recorded too, under "count_tokens": tokens.py calls its client
*    directly, so that one is still wrapped (the error is re-raised unchanged).
"""
class CallRecorder:
    def __init__(self, target: str):
        self.calls: list[dict] = []
        if target == tokens.CLAUDE:
            tokens.client.messages.count_tokens = self.wrap("count_tokens", tokens.client.messages.count_tokens)

    #One agent call as the pipeline reported it (calls.LLMCall), in the same form wrap records
    def record(self, call: LLMCall):
        entry = {"agent": call.agent, "model": call.model, "latencyMs": call.latencyMs, "stopReason": call.stopReason}
        if call.errorType:
            entry["error"] = call.errorType
        entry.update({key: call.usage.get(key, 0) for key in USAGE_KEYS})
        self.calls.append(entry)

    def wrap(self, agent: str, create):
        def recorded(*args, **kwargs):
            call = {"agent": agent, "model": kwargs.get("model")}
            start = time.perf_counter()
            try:
                response = create(*args, **kwargs)
            except Exception as error:
                call["error"] = type(error).__name__
                raise
            finally:
                call["latencyMs"] = round((time.perf_counter() - start) * 1000)
                self.calls.append(call)
            usage = getattr(response, "usage", None)
            call["stopReason"] = getattr(response, "stop_reason", None)
            call.update(usageCounts(usage))
            return response
        return recorded


#Records the pipeline's stages and the Optimizer's choices through the orchestrator's own hooks
class RecordingHooks(OrchestrationHooks):
    def __init__(self, recorder: CallRecorder | None = None):
        self.stages: list[str] = []
        self.actions: list[str] = []
        self.recorder = recorder

    def saveLLMCall(self, call: LLMCall):
        if self.recorder is not None:
            self.recorder.record(call)

    def updateStage(self, status: str):
        self.stages.append(status)

    def saveOptimization(self, result):
        self.actions.append(result.action)


#"fillerOnly" is a rewrite accepted by the local deletion-only check with no Validator verdict (the local rewrite,
#or an Optimizer rewrite that only deleted filler); "optimized" is one the Validator passed
def outcomeOf(result) -> str:
    if result.needsClarification:
        return "ask"
    if result.wasOptimized:
        accepted = result.attempts[-1] if result.attempts else None
        if accepted and accepted.reasoning == fillerOnlyValidation("", "").reasoning:
            return "fillerOnly"
        return "optimized"
    return "error" if result.error else "unchanged"


"""
* @brief Whether a case's record matches its expect, by the eval set's own labeling policy (scripts/build_eval_set.py).
* @post
* 1. "ask" also matches an unchanged prompt the vagueness report rates vague, since its questions come back on the
*    result for the extension to ask (backend/schema/orchestration.py takes answers to either kind).
* 2. A changed prompt (optimized or fillerOnly) is labeled the way the case was: measuredLabel on the prompt and
*    the final prompt, counted on o200k_base against POLICY_MIN_TOKENS and POLICY_MIN_PERCENT. So:
*    - "optimize" matches only when the saving clears that bar. A free cut of one "Please" from a prompt that
*      keeps "Many heartfelt thanks!" was counted a hit before, though most of the waste was left (32 of phase9's
*      optimize hits).
*    - "unchanged" also matches a fillerOnly cut under the bar that kept every mustKeep and broke no local check:
*      the policy's "a lone 'Please'" case, which orchestrator step 1b cuts for free anyway. It was counted a miss
*      before (88 of phase9's misses). A cut that dropped a mustKeep or broke a lock is still a miss, and so is an
*      Optimizer reword ("optimized"), which the deletion-only check didn't prove harmless.
* 3. None is returned for a case with no expect.
"""
def expectMet(expect: str | None, record: dict, prompt: str) -> bool | None:
    if not expect:
        return None
    outcome = record.get("outcome")
    if expect == "ask" and outcome == "unchanged" and record.get("vaguenessLevel") == "vague" \
            and record.get("vaguenessQuestions"):
        return True
    if outcome not in ("optimized", "fillerOnly"):
        return outcome in EXPECTED_OUTCOMES[expect]
    measured = measuredLabel(prompt, record["finalPrompt"])
    if expect == "unchanged":
        return (outcome == "fillerOnly" and measured == "unchanged" and not record.get("missingMustKeep")
                and not record.get("rewriteProblems"))
    return expect == "optimize" and measured == "optimize"


#Scores saved records again with expectMet, for --summarize: the rule may have changed since they were run. Records
#whose case isn't in the eval set any more keep their saved expectMet. Returns how many changed
def rescore(records: list[dict], prompts: dict[str, str]) -> int:
    changed = 0
    for record in records:
        if record.get("outcome") == "crash" or record["id"] not in prompts:
            continue
        met = expectMet(record.get("expect"), record, prompts[record["id"]])
        changed += met != record.get("expectMet")
        record["expectMet"] = met
    return changed


"""
* @brief The flow a person goes through in the extension: the free pass, then the LLM pass only where the free
* result offers "Make it clearer", as a second run told the free result was already shown.
* @post
* 1. record gets buttonOffered (the free result's canOptimizeFurther) and llmImproved: None when the button isn't
*    offered, otherwise whether the LLM pass returned a passed rewrite that differs from the free result.
* 2. Returns the result the person ends up with: the LLM pass's when it ran, otherwise the free one.
"""
def runOptInFlow(prompt: str, target: str, hooks: RecordingHooks, record: dict):
    free = runPipeline(prompt, target, hook=hooks, llm=False)
    record["buttonOffered"] = free.canOptimizeFurther
    if not free.canOptimizeFurther:
        record["llmImproved"] = None
        return free
    result = runPipeline(prompt, target, hook=hooks, llm=True, freeResultShown=True)
    record["llmImproved"] = bool(result.wasOptimized and not result.error and result.finalPrompt != free.finalPrompt)
    return result


"""
* @brief Runs one eval case through runPipeline and builds its record.
* @post
* 1. The token caches and the local checks' parse caches are cleared first (LOCAL_CACHES), so every run pays
*    for its own calls and parses, and repeats measure the same thing.
* 2. An exception from runPipeline is recorded as outcome "crash" instead of stopping the eval.
* 3. The record has the outcome and whether it matched the case's expect, savings, every mustKeep
*    string missing from the final prompt (case-insensitive), what findRewriteProblems finds in an
*    optimized prompt, every attempt's score and verdict (Validator, lock check or filler-only check),
*    LLM calls per agent and API tokens per model, and latency.
* 4. With optInFlow, the case runs as the extension runs it (runOptInFlow) instead of one LLM pass from scratch, and
*    the record also says whether the button was offered and whether the LLM pass improved on the free result.
* 5. With llm False (--free), the case gets only the free pass, with no LLM call: the free cleanup measured on its own.
"""
#One eval case as one trace: in the opt-in flow, the free pass and the LLM pass are two runPipeline calls under it.
#With tracing on, the record gets the trace's id, which scripts/traces.py show opens
@traceable(name="evalCase", process_inputs=withoutInputs("hooks", "record"))
def runTracedCase(prompt: str, target: str, hooks, record: dict, optInFlow: bool, llm: bool = True):
    traceId = currentTraceId()
    if traceId:
        record["traceId"] = traceId
    if optInFlow:
        return runOptInFlow(prompt, target, hooks, record)
    return runPipeline(prompt, target, hook=hooks, llm=llm)


def runCase(case: dict, target: str, recorder: CallRecorder, repeat: int = 0, label: str | None = None,
            optInFlow: bool = False, llm: bool = True) -> dict:
    for cached in LOCAL_CACHES:
        cached.cache_clear()
    recorder.calls = []
    hooks = RecordingHooks(recorder)
    record = {"id": case["id"], "category": case["category"], "expect": case["expect"], "repeat": repeat,
              "promptVersion": promptVersion()}

    start = time.perf_counter()
    #With tracing on (agents/observability/tracing.py, LangSmith or local), each case's trace is tagged so one eval run can be filtered
    traceTags = ["eval", label] if label else ["eval"]
    traceMetadata = {"evalLabel": label, "caseId": case["id"], "category": case["category"],
                     "expect": case["expect"], "repeat": repeat}
    try:
        with traceContext(tags=traceTags, metadata=traceMetadata):
            result = runTracedCase(case["prompt"], target, hooks, record, optInFlow, llm)
    except Exception as error:  # pylint: disable=broad-except
        result = None
        record["crash"] = f"{type(error).__name__}: {error}"
    record["latencyMs"] = round((time.perf_counter() - start) * 1000)
    record["stages"] = hooks.stages
    record["optimizerActions"] = hooks.actions
    record.update(summarizeCalls(recorder.calls))

    if result is None:
        record["outcome"] = "crash"
        record["expectMet"] = False
        return record

    finalPrompt = result.finalPrompt
    record["outcome"] = outcomeOf(result)
    record["vaguenessLevel"] = result.vagueness.level
    record["vaguenessQuestions"] = result.vagueness.questions
    record["error"] = result.error
    record["promptTypes"] = result.promptTypes
    record["originalTokens"] = result.auditResult.token_count
    record["tokensSaved"] = result.tokensSaved
    record["percentSaved"] = result.percentSaved
    record["auditIssues"] = len(result.auditResult.issues)
    record["finalPrompt"] = finalPrompt
    record["questions"] = result.questions
    record["missingMustKeep"] = [keep for keep in case["mustKeep"] if keep.lower() not in finalPrompt.lower()]
    record["rewriteProblems"] = findRewriteProblems(case["prompt"], finalPrompt) if result.wasOptimized else []
    #Needs the final prompt, missingMustKeep and rewriteProblems above
    record["expectMet"] = expectMet(case["expect"], record, case["prompt"])
    record["attemptScores"] = [attempt.qualityScore for attempt in result.attempts]
    record["attemptPassed"] = [attempt.passed for attempt in result.attempts]
    #Why each attempt passed or failed, so a rejection can be read without the database
    record["attemptReasons"] = [attempt.reasoning for attempt in result.attempts]
    return record


def summarizeCalls(calls: list[dict]) -> dict:
    perAgent = Counter(call["agent"] for call in calls)
    perModel: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for call in calls:
        usage = perModel[call["model"] or "unknown"]
        for key in USAGE_KEYS:
            usage[key] += call.get(key, 0)
    return {
        "llmCalls": sum(count for agent, count in perAgent.items() if agent != "count_tokens"),
        "callsPerAgent": dict(perAgent),
        "optimizerTurns": perAgent.get("optimizer", 0),
        "validatorCalls": perAgent.get("validator", 0),
        "llmLatencyMs": sum(call["latencyMs"] for call in calls if call["agent"] != "count_tokens"),
        "callErrors": [f'{call["agent"]}: {call["error"]}' for call in calls if "error" in call],
        "tokensPerModel": {model: dict(usage) for model, usage in perModel.items()},
        #Each agent call's usage in order, so the run can be repriced as if its cache were cold (coldCacheUsage)
        "callUsage": [{"agent": call["agent"], "model": call["model"] or "unknown",
                       **{key: call.get(key, 0) for key in USAGE_KEYS}}
                      for call in calls if call["agent"] != "count_tokens" and "error" not in call],
    }


"""
* @brief Works out each agent's fixed cached prefix (system prompt, tools) from records saved without callUsage.
* @post
* 1. Only runs that made one call per agent and wrote nothing to the cache are read: their cache reads are exactly
*    the prefixes of the agents they called (the Optimizer's first turn caches no conversation tail).
* 2. The most common read is taken for each set of agents. A set of one agent gives its prefix; a set of two
*    with one known gives the other (Optimizer alone 4,896 and Optimizer + Validator 6,203 in phase11: Validator 1,307).
* 3. Returns {agent: tokens}; an agent never seen this way is left out.
"""
def inferPrefixes(records: list[dict]) -> dict[str, int]:
    reads: dict[tuple[str, ...], Counter] = defaultdict(Counter)
    for record in records:
        agents = {agent: count for agent, count in record.get("callsPerAgent", {}).items() if agent != "count_tokens"}
        usage = record.get("tokensPerModel", {}).values()
        written = sum(model.get(key, 0) for model in usage
                      for key in ("cache_creation_input_tokens", "cache_creation_1h_input_tokens"))
        read = sum(model.get("cache_read_input_tokens", 0) for model in usage)
        if agents and set(agents.values()) == {1} and not written and read:
            reads[tuple(sorted(agents))][read] += 1
    totals = {agents: counter.most_common(1)[0][0] for agents, counter in reads.items()}
    prefixes = {agents[0]: total for agents, total in totals.items() if len(agents) == 1}
    for agents, total in totals.items():
        unknown = [agent for agent in agents if agent not in prefixes]
        if len(agents) == 2 and len(unknown) == 1 and total > prefixes[next(a for a in agents if a not in unknown)]:
            prefixes[unknown[0]] = total - sum(prefixes[agent] for agent in agents if agent in prefixes)
    return prefixes


"""
* @brief A run's token usage as it would be billed on a cold cache, as production mostly is.
* @post
* 1. The eval sends every run on one API key, so each agent's fixed prefix is written once and read by every later
*    run. In production each person's calls use their own key, so a first send usually finds nothing cached and
*    writes the prefix instead (calls.promptCacheTtl). Here, the first call of each agent in the run has its cache
*    read moved to a cache write; later calls in the run read what it wrote, as they would.
* 2. Moved tokens are priced as 1-hour writes when the run wrote any (a conversation), otherwise 5-minute ones.
* 3. With callUsage (records from this version on) the first call's own read is moved, per model. Without it, each
*    agent the run called moves its prefix (inferPrefixes), never more than the run read; that needs a single model
*    with cache reads, otherwise the usage is returned unchanged and "unavailable".
* 4. Returns ({model: usage}, how it was worked out: "perCall", "inferred", "unavailable" or None with no reads).
"""
def coldCacheUsage(record: dict, prefixes: dict[str, int]) -> tuple[dict[str, dict], str | None]:
    usage = {model: {key: values.get(key, 0) for key in USAGE_KEYS}
             for model, values in record.get("tokensPerModel", {}).items()}
    if not any(values["cache_read_input_tokens"] for values in usage.values()):
        return usage, None
    writeKey = ("cache_creation_1h_input_tokens"
                if any(values["cache_creation_1h_input_tokens"] for values in usage.values())
                else "cache_creation_input_tokens")

    def move(model: str, count: int):
        count = min(count, usage[model]["cache_read_input_tokens"])
        usage[model]["cache_read_input_tokens"] -= count
        usage[model][writeKey] += count

    if "callUsage" in record:
        seen = set()
        for call in record["callUsage"]:
            if call["agent"] not in seen and call["model"] in usage:
                seen.add(call["agent"])
                move(call["model"], call["cache_read_input_tokens"])
        return usage, "perCall"
    cachedModels = [model for model, values in usage.items() if values["cache_read_input_tokens"]]
    agents = [agent for agent in record.get("callsPerAgent", {}) if agent != "count_tokens"]
    if len(cachedModels) != 1 or any(agent not in prefixes for agent in agents):
        return usage, "unavailable"
    for agent in agents:
        move(cachedModels[0], prefixes[agent])
    return usage, "inferred"


"""
* @brief Sends a rewritten prompt and its original to the answering model, to see what the rewrite does to the answer.
* @post
* 1. The original, the rewrite and the original again (ANSWER_ARMS) are each sent once as a single user message,
*    with no system prompt, at ANSWER_EFFORT.
* 2. Returns {"model": model, arm: {"inputTokens", "outputTokens"}} for every arm. Output tokens include thinking,
*    since it's billed.
* 3. A failed call, or an answer cut off or refused, returns {"model": model, "error": reason} instead, and the
*    case is left out of the answer numbers (summarizeAnswers).
"""
def measureAnswers(client, model: str, original: str, rewrite: str) -> dict:
    result = {"model": model}
    for arm, prompt in zip(ANSWER_ARMS, (original, rewrite, original)):
        try:
            response = client.messages.create(model=model, max_tokens=ANSWER_MAX_TOKENS,
                                              output_config={"effort": ANSWER_EFFORT},
                                              messages=[{"role": "user", "content": prompt}])
        except APIError as error:
            return {"model": model, "error": f"{arm}: {type(error).__name__}: {error}"}
        if response.stop_reason in ("max_tokens", "refusal"):
            return {"model": model, "error": f"{arm}: stopped at {response.stop_reason}"}
        result[arm] = {"inputTokens": response.usage.input_tokens, "outputTokens": response.usage.output_tokens}
    return result


"""
* @brief Measures the answers (measureAnswers) for a sample of a run's rewritten prompts, and adds them to their records.
* @post
* 1. Up to count records whose final prompt differs from the case's prompt are picked at random with
*    ANSWER_SAMPLE_SEED, so a rerun of the same eval set measures the same cases.
* 2. Each picked record gets an "answers" entry. The calls run ANSWER_WORKERS at a time on their own client, so the
*    CallRecorder never counts them as pipeline cost.
* 3. Returns how many records were measured.
"""
def addAnswers(records: list[dict], prompts: dict[str, str], count: int, model: str, client=None) -> int:
    picked = pickRewritten(records, prompts, count)
    client = client or Anthropic()
    def measure(record: dict) -> dict:
        return measureAnswers(client, model, prompts[record["id"]], record["finalPrompt"])
    with ThreadPoolExecutor(ANSWER_WORKERS) as pool:
        for record, answers in zip(picked, pool.map(measure, picked)):
            record["answers"] = answers
    return len(picked)


#Up to count records whose final prompt differs from the case's prompt, picked with ANSWER_SAMPLE_SEED, so a rerun
#picks the same ones, and --answers and --judge pick the same cases from the same run
def pickRewritten(records: list[dict], prompts: dict[str, str], count: int) -> list[dict]:
    rewritten = [record for record in records if record.get("finalPrompt")
                 and record["finalPrompt"].strip() != prompts[record["id"]].strip()]
    return random.Random(ANSWER_SAMPLE_SEED).sample(rewritten, min(count, len(rewritten)))


"""
* @brief Asks the independent judge (scripts/judge.py) about a sample of a run's rewritten prompts, and adds its
* verdicts to their records.
* @post
* 1. The records are picked as --answers picks them (pickRewritten).
* 2. Each picked record gets a "judge" entry: the verdict (passed, score, lost, added, model, costUsd), or
*    {"model", "error"} for a failed call or unusable reply, which the summary leaves out of the rates.
* 3. A picked record that already has a verdict from this judge model (a "judge" entry with no error) keeps it, so
*    --summarize LABEL --judge N after a run whose judging stopped partway (m0-baseline: 68 of 128 calls refused for
*    credit) only pays for the ones that failed.
* 4. Returns how many records were judged by this call.
"""
def addJudgements(records: list[dict], prompts: dict[str, str], count: int, client=None) -> int:
    picked = [record for record in pickRewritten(records, prompts, count)
              if not (record.get("judge") and not record["judge"].get("error")
                      and record["judge"].get("model") == JUDGE_MODEL)]
    if not picked:
        return 0
    client = client or makeJudgeClient()
    def judge(record: dict) -> dict:
        try:
            return judgeRewrite(prompts[record["id"]], record["finalPrompt"], client).asRecord()
        except (APIError, JudgeReplyError) as error:
            return {"model": JUDGE_MODEL, "error": f"{type(error).__name__}: {error}"}
    with ThreadPoolExecutor(ANSWER_WORKERS) as pool:
        for record, verdict in zip(picked, pool.map(judge, picked)):
            record["judge"] = verdict
    return len(picked)


"""
* @brief 95% Wilson score interval of a proportion.
* @post
* 1. Returns [low, high], rounded to digits; None for no trials.
* 2. Unlike resampling, it doesn't collapse to [1.0, 1.0] when every trial passed: 20 passes out of 20 still
*    leaves a low end near 0.84, which is what 20 cases can actually show.
"""
def wilsonInterval(successes: int, trials: int, digits: int = 3) -> list[float] | None:
    if not trials:
        return None
    z = 1.959964
    share = successes / trials
    denominator = 1 + z * z / trials
    centre = (share + z * z / (2 * trials)) / denominator
    spread = z * math.sqrt(share * (1 - share) / trials + z * z / (4 * trials * trials)) / denominator
    return [round(max(0.0, centre - spread), digits), round(min(1.0, centre + spread), digits)]


"""
* @brief Summarizes the judge's verdicts (--judge): how many rewritten prompts kept their meaning.
* @post
* 1. Every key is always present (None without verdicts), so two summaries compare key by key.
* 2. judgeMeaningKeptRate is the share the judge passed, with its 95% interval. Every judged rewrite was accepted by
*    the pipeline, so each failure is a rewrite the pipeline's checks let through that the judge says changed the
*    request: judgeFailures lists them, and judgeMeaningKeptByOutcome splits the rate by how it was accepted
*    (optimized: Validator or a local check during the Optimizer's loop; fillerOnly: the filler-only check).
* 3. judgeCostUsd is what the judge's calls cost; failed calls are counted in judgeErrors and nowhere else.
"""
def summarizeJudge(records: list[dict]) -> dict:
    withJudge = [record for record in records if "judge" in record]
    judged = [record for record in withJudge if "error" not in record["judge"]]
    summary = dict.fromkeys(("judgeCases", "judgeErrors", "judgeModel", "judgeMeaningKeptRate",
                             "judgeMeaningKeptCI95", "judgeMeaningKeptByOutcome", "judgeScoreMean", "judgeFailures",
                             "judgeCostUsd"))
    if not judged:
        return summary
    passed = [record["judge"]["passed"] for record in judged]
    byOutcome = defaultdict(list)
    for record in judged:
        byOutcome[record["outcome"]].append(record["judge"]["passed"])
    summary.update({
        "judgeCases": len(judged),
        "judgeErrors": len(withJudge) - len(judged),
        "judgeModel": judged[0]["judge"]["model"],
        "judgeMeaningKeptRate": rate(sum(passed), len(passed)),
        "judgeMeaningKeptCI95": wilsonInterval(sum(passed), len(passed)),
        "judgeMeaningKeptByOutcome": {outcome: rate(sum(values), len(values))
                                      for outcome, values in sorted(byOutcome.items())},
        "judgeScoreMean": mean([record["judge"]["score"] for record in judged]),
        "judgeFailures": sorted({record["id"] for record in judged if not record["judge"]["passed"]}),
        "judgeCostUsd": usd(sum(record["judge"].get("costUsd") or 0 for record in judged)),
    })
    return summary


#95% interval of the mean, by resampling with a fixed seed so the same records always give the same interval
def bootstrapInterval(values: list[float], digits: int = 2) -> list[float]:
    rng = random.Random(ANSWER_SAMPLE_SEED)
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(BOOTSTRAP_RESAMPLES))
    return [round(means[int(0.025 * BOOTSTRAP_RESAMPLES)], digits), round(means[int(0.975 * BOOTSTRAP_RESAMPLES)], digits)]


#The answer keys summarizeAnswers reports, overall and for each outcome
ANSWER_KEYS = ("answerCases", "answerErrors", "answerModel", "answerInputSavedMean", "answerOutputOriginalMean",
               "answerOutputChangeMean", "answerOutputChangeCI95", "answerOutputNoiseMean", "answerInputSavedPerSendUsd",
               "answerOutputCostChangePerSendUsd", "answerCostChangePerSendUsd", "answerCostChangePerSendCI95",
               "answerInputShareOfCost")

"""
* @brief Summarizes the answers measured with --answers, the change a rewrite makes to what a send costs.
* @post
* 1. Every key is always present (None without measured answers), so two summaries compare key by key.
* 2. Changes are the rewrite's answer minus the mean of the two answers to the original. answerOutputNoiseMean is
*    how far apart those two were on average: a change inside the noise isn't a change.
* 3. Costs use the answering model's input and output prices; None if the model has no price.
*    answerCostChangePerSendUsd is the whole change, the input saved (answerInputSavedPerSendUsd, a saving, so
*    positive) taken off the answer's change (answerOutputCostChangePerSendUsd). answerInputShareOfCost is the share
*    of an original send's cost that is the prompt itself.
* 4. answerByOutcome has the same keys for each record outcome (fillerOnly, optimized). In phase12 they differed:
*    filler-only rewrites' answers stayed within noise (+11 tokens), the Optimizer's grew +84 (95% CI +15 to +175), so
*    a send of an Optimizer rewrite cost more than its original. savedValueUsd and breakEvenSends count input only.
"""
def summarizeAnswers(records: list[dict], prices: dict[str, dict[str, float]]) -> dict:
    summary = answerStats([record["answers"] for record in records if "answers" in record], prices)
    outcomes = sorted({record.get("outcome") for record in records if "answers" in record} - {None})
    summary["answerByOutcome"] = {outcome: answerStats([record["answers"] for record in records
                                                        if "answers" in record and record.get("outcome") == outcome],
                                                       prices)
                                  for outcome in outcomes} if summary["answerCases"] else None
    return summary

#summarizeAnswers' keys for one set of answers
def answerStats(withAnswers: list[dict], prices: dict[str, dict[str, float]]) -> dict:
    measured = [answers for answers in withAnswers if "error" not in answers]
    summary = dict.fromkeys(ANSWER_KEYS)
    if not measured:
        return summary
    def tokens(answers: dict, arm: str, kind: str) -> int:
        return answers[arm][f"{kind}Tokens"]
    originalOutput = [(tokens(a, "original", "output") + tokens(a, "repeat", "output")) / 2 for a in measured]
    outputChange = [tokens(a, "rewrite", "output") - original for a, original in zip(measured, originalOutput)]
    inputSaved = [tokens(a, "original", "input") - tokens(a, "rewrite", "input") for a in measured]
    summary.update({
        "answerCases": len(measured),
        "answerErrors": len(withAnswers) - len(measured),
        "answerModel": measured[0]["model"],
        "answerInputSavedMean": mean(inputSaved),
        "answerOutputOriginalMean": mean(originalOutput),
        "answerOutputChangeMean": mean(outputChange),
        "answerOutputChangeCI95": bootstrapInterval(outputChange),
        "answerOutputNoiseMean": mean([abs(tokens(a, "repeat", "output") - tokens(a, "original", "output"))
                                       for a in measured]),
    })
    price = prices.get(summary["answerModel"])
    if price:
        def sendCost(answers: dict, arm: str) -> float:
            return (tokens(answers, arm, "input") * price["input_tokens"]
                    + tokens(answers, arm, "output") * price["output_tokens"])
        costChange = [sendCost(a, "rewrite") - (sendCost(a, "original") + sendCost(a, "repeat")) / 2 for a in measured]
        summary["answerInputSavedPerSendUsd"] = usd(statistics.fmean(inputSaved) * price["input_tokens"])
        summary["answerOutputCostChangePerSendUsd"] = usd(statistics.fmean(outputChange) * price["output_tokens"])
        summary["answerCostChangePerSendUsd"] = usd(statistics.fmean(costChange))
        summary["answerCostChangePerSendCI95"] = bootstrapInterval(costChange, digits=6)
        summary["answerInputShareOfCost"] = rate(sum(tokens(a, "original", "input") * price["input_tokens"] for a in measured),
                                                 sum(sendCost(a, "original") for a in measured))
    return summary


#Nearest-rank percentile, so p95 of 40 runs is a real run's latency
def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


def rate(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 2) if values else None


#USD, rounded so a fraction of a cent still shows
def usd(amount: float) -> float:
    return round(amount, 6)


"""
* @brief Turns every record from a run into the numbers to compare between runs.
* @post Rates are fractions (0-1) rounded to 3 places, None when nothing could be measured. The same
* keys are always present, so two summaries can be compared key by key.
* Costs use pricing (loadPricing, read from config/prices.yaml when not given):
* 1. pipelineCostUsd is what the run's API calls cost, from each model's token usage. A model with usage
*    but no price is listed in unpricedModels and left out of the cost, so the cost is then too low.
*    Calls that raised (timeouts) report no usage, so they're never counted.
* 2. savedValueUsd is totalTokensSaved at the saved-token price, for one send of each prompt.
* 3. netSavingsUsd is savedValueUsd minus pipelineCostUsd, and breakEvenSends how many times each
*    optimized prompt would have to be sent for the savings to cover the pipeline (None if nothing was saved).
* 4. The answer keys (summarizeAnswers) check savedValueUsd's assumption that the answer costs the same either way.
*    It didn't hold in phase12 for the Optimizer's rewrites, whose answers grew, so savedValueUsd, netSavingsUsd and
*    breakEvenSends count the input only: answerByOutcome has what a send of each kind of rewrite really cost.
* 5. The *Cold keys price the same runs as if no prefix was cached when each run started (coldCacheUsage). The eval
*    shares one key, so pipelineCostUsd reads prefixes production mostly has to write; the truth is in between,
*    closer to cold for people who send one prompt and leave.
"""
def summarize(records: list[dict], pricing: tuple[dict[str, dict[str, float]], float] | None = None) -> dict:
    prices, savedTokenPrice = pricing or loadPricing()
    ran = [record for record in records if record["outcome"] != "crash"]
    optimized = [record for record in ran if record["outcome"] in ("optimized", "fillerOnly")]
    withExpect = [record for record in ran if record.get("expect")]
    optimizerRan = [record for record in records if record["optimizerTurns"]]
    llmLatencies = [record["latencyMs"] for record in records if record["llmCalls"]]
    outcomes = Counter(record["outcome"] for record in records)
    #--opt-in-flow only: the cases offered "Make it clearer", and of those, the ones where clicking it changed the result
    optInFlow = any("buttonOffered" in record for record in records)
    clicked = [record for record in records if record.get("llmImproved") is not None]

    byCategory = defaultdict(list)
    for record in withExpect:
        byCategory[record["category"]].append(record["expectMet"])

    tokensPerModel: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for record in records:
        for model, usage in record["tokensPerModel"].items():
            for key, value in usage.items():
                tokensPerModel[model][key] += value

    costPerModel = {model: sum(usage.get(key, 0) * prices[model][key] for key in USAGE_KEYS)
                    for model, usage in tokensPerModel.items() if model in prices}
    unpricedModels = sorted(model for model, usage in tokensPerModel.items()
                            if model not in prices and any(usage.values()))
    pipelineCost = sum(costPerModel.values())
    totalTokensSaved = sum(record["tokensSaved"] for record in ran)
    savedValue = totalTokensSaved * savedTokenPrice

    #The same runs priced on a cold cache (coldCacheUsage), the way most production sends are billed
    prefixes = inferPrefixes([record for record in records if "callUsage" not in record])
    coldCost, coldSources = 0.0, Counter()
    for record in records:
        usage, source = coldCacheUsage(record, prefixes)
        coldSources[source] += source is not None
        coldCost += sum(values.get(key, 0) * prices[model][key]
                        for model, values in usage.items() if model in prices for key in USAGE_KEYS)
    coldSource = (None if not +coldSources else "unavailable" if coldSources["unavailable"]
                  else next(iter(+coldSources)) if len(+coldSources) == 1 else "mixed")

    return {
        "runs": len(records),
        #Every prompt version the records were run with (promptVersion); more than one means a mixed run
        "promptVersions": [json.loads(version) for version in sorted({json.dumps(record["promptVersion"], sort_keys=True)
                                                                      for record in records if record.get("promptVersion")})],
        "outcomes": {outcome: outcomes.get(outcome, 0) for outcome in OUTCOMES},
        "expectMatchRate": rate(sum(record["expectMet"] for record in withExpect), len(withExpect)),
        "expectMatchByCategory": {category: rate(sum(met), len(met)) for category, met in sorted(byCategory.items())},
        "expectMisses": sorted({record["id"] for record in withExpect if not record["expectMet"]}),
        "optimizedRate": rate(len(optimized), len(ran)),
        "totalOriginalTokens": sum(record["originalTokens"] for record in ran),
        "totalTokensSaved": totalTokensSaved,
        "meanPercentSavedAll": mean([record["percentSaved"] for record in ran]),
        "meanPercentSavedOptimized": mean([record["percentSaved"] for record in optimized]),
        "mustKeepViolations": sorted({record["id"] for record in ran if record["missingMustKeep"]}),
        "rewriteProblemCases": sorted({record["id"] for record in ran if record["rewriteProblems"]}),
        "validatorCalls": sum(record["validatorCalls"] for record in records),
        "attemptPassRate": rate(sum(record["attemptPassed"].count(True) for record in ran),
                                sum(len(record["attemptPassed"]) for record in ran)),
        "firstAttemptPassRate": rate(sum(bool(record["attemptPassed"]) and record["attemptPassed"][0]
                                         for record in optimizerRan),
                                     sum(bool(record["attemptPassed"]) for record in optimizerRan)),
        "optimizerRuns": len(optimizerRan),
        "buttonOffered": sum(bool(record.get("buttonOffered")) for record in records) if optInFlow else None,
        "clickYield": rate(sum(record["llmImproved"] for record in clicked), len(clicked)) if clicked else None,
        "optimizerTurnsMean": mean([record["optimizerTurns"] for record in optimizerRan]),
        "optimizerTurnsMax": max((record["optimizerTurns"] for record in optimizerRan), default=None),
        "optimizerTurnsDistribution": dict(sorted(Counter(record["optimizerTurns"] for record in optimizerRan).items())),
        "llmCallsMean": mean([record["llmCalls"] for record in records]),
        "llmCallsTotal": sum(record["llmCalls"] for record in records),
        "latencyMsP50": percentile([record["latencyMs"] for record in records], 50),
        "latencyMsP95": percentile([record["latencyMs"] for record in records], 95),
        "latencyMsP50WithLLM": percentile(llmLatencies, 50),
        "latencyMsP95WithLLM": percentile(llmLatencies, 95),
        "latencyMsMax": max((record["latencyMs"] for record in records), default=None),
        "apiErrors": sum(len(record["callErrors"]) for record in records),
        "crashes": sorted({record["id"] for record in records if record["outcome"] == "crash"}),
        "tokensPerModel": {model: dict(usage) for model, usage in sorted(tokensPerModel.items())},
        "pipelineCostUsd": usd(pipelineCost),
        "pipelineCostPerRunUsd": usd(pipelineCost / len(records)) if records else None,
        "pipelineCostPerLLMRunUsd": usd(pipelineCost / len(llmLatencies)) if llmLatencies else None,
        "pipelineCostPerModelUsd": {model: usd(cost) for model, cost in sorted(costPerModel.items())},
        "unpricedModels": unpricedModels,
        "savedValueUsd": usd(savedValue),
        "netSavingsUsd": usd(savedValue - pipelineCost),
        "breakEvenSends": round(pipelineCost / savedValue, 1) if savedValue else None,
        #Cold-cache pricing: "perCall" (each call's usage saved), "inferred" (from the prefixes below), "mixed",
        #or "unavailable" when some run couldn't be repriced (the cold numbers are then too low)
        "coldCacheSource": coldSource,
        "coldCachePrefixTokens": dict(sorted(prefixes.items())) or None,
        "pipelineCostColdUsd": usd(coldCost),
        "pipelineCostColdPerLLMRunUsd": usd(coldCost / len(llmLatencies)) if llmLatencies else None,
        "netSavingsColdUsd": usd(savedValue - coldCost),
        "breakEvenSendsCold": round(coldCost / savedValue, 1) if savedValue else None,
        **summarizeAnswers(records, prices),
        **summarizeJudge(records),
    }


def printSummary(summary: dict):
    width = max(len(key) for key in summary)
    for key, value in summary.items():
        print(f"{key:<{width}}  {json.dumps(value) if isinstance(value, (dict, list)) else value}")


#Prints each number from two summaries side by side with the change, for the keys whose values are numbers
def compare(beforePath: Path, afterPath: Path):
    before = json.loads(beforePath.read_text(encoding="utf-8"))
    after = json.loads(afterPath.read_text(encoding="utf-8"))
    width = max(len(key) for key in before)
    print(f"{'':<{width}}  {'before':>10}  {'after':>10}  {'change':>10}")
    for key in before:
        old, new = before[key], after.get(key)
        if isinstance(old, (int, float)) and isinstance(new, (int, float)) and not isinstance(old, bool):
            print(f"{key:<{width}}  {old:>10}  {new:>10}  {round(new - old, 3):>+10}")
        elif old != new:
            print(f"{key:<{width}}  before: {json.dumps(old)}\n{'':<{width}}  after:  {json.dumps(new)}")


def main():
    parser = argparse.ArgumentParser(description="Run the eval set through the pipeline and summarize it.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="eval set, one JSON case per line")
    parser.add_argument("--label", default="baseline", help="name for the results files (default: baseline)")
    parser.add_argument("--repeat", type=int, default=1, help="run every case this many times (default: 1)")
    parser.add_argument("--only", nargs="+", help="run only cases with these ids or categories")
    parser.add_argument("--target", choices=TARGETS, default=DEFAULT_TARGET,
                        help=f"LLM whose tokenizer is used for counts (default: {DEFAULT_TARGET})")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"),
                        help="compare two summary files instead of running")
    parser.add_argument("--summarize", metavar="LABEL",
                        help="rewrite LABEL's summary from its saved records instead of running (no API calls), "
                             "e.g. to add costs to an older run or reprice it")
    parser.add_argument("--saved-price-model", metavar="MODEL",
                        help="model in config/prices.yaml whose input price values a saved token, and that "
                             "--answers sends prompts to (default: the file's saved_token_model)")
    parser.add_argument("--answers", type=int, default=0, metavar="N",
                        help="send N rewritten prompts, their originals and the originals again to that model, to "
                             "measure what a rewrite does to the answer's length and cost (3 API calls each)")
    parser.add_argument("--opt-in-flow", action="store_true",
                        help="run each case as the extension does: the free pass, then the LLM pass only where the "
                             "free result offers 'Make it clearer' (reports buttonOffered and clickYield)")
    parser.add_argument("--free", action="store_true",
                        help="run only the free pass (no LLM call), to measure the free cleanup on its own, e.g. on "
                             "a large sample of real prompts (scripts/eval_hf_sample.py)")
    parser.add_argument("--judge", type=int, default=0, metavar="N",
                        help=f"ask the independent judge ({JUDGE_MODEL}) whether N rewritten prompts still ask for "
                             "everything their original did (1 API call each)")
    args = parser.parse_args()

    if args.compare:
        compare(*args.compare)
        return
    if args.free and args.opt_in_flow:
        parser.error("--free and --opt-in-flow can't be used together: the opt-in flow is the free pass plus the LLM pass")

    pricing = loadPricing(args.saved_price_model)
    if args.summarize:
        recordsPath = RESULTS_DIR / f"{args.summarize}.jsonl"
        records = readJsonLines(recordsPath)
        cases = loadCases(args.cases)
        #Saved back, so the records and the summary agree on every expectMet
        rescored = rescore(records, {case["id"]: case["prompt"] for case in cases})
        if rescored:
            print(f"Rescored {rescored} records with the current expect rule.")
            saveRecords(records, recordsPath)
        if args.answers:
            measureAndSave(records, recordsPath, cases, args)
        if args.judge:
            judgeAndSave(records, recordsPath, cases, args.judge)
        writeSummary(records, RESULTS_DIR / f"{args.summarize}.summary.json", pricing)
        return

    cases = loadCases(args.cases)
    if args.only:
        cases = [case for case in cases if case["id"] in args.only or case["category"] in args.only]
    if not cases:
        sys.exit("No cases to run.")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    recordsPath = RESULTS_DIR / f"{args.label}.jsonl"
    summaryPath = RESULTS_DIR / f"{args.label}.summary.json"
    #Written as the run goes and moved into place by commitRun, so a run that stops early never truncates the last
    #finished run's records under its summary (phase10's summary was left describing 1,000 runs over 4 records)
    partialPath = partialPathOf(recordsPath)
    recorder = CallRecorder(args.target)
    records = []
    with partialPath.open("w", encoding="utf-8") as out:
        for repeat in range(args.repeat):
            for index, case in enumerate(cases, start=1):
                record = runCase(case, args.target, recorder, repeat, args.label, optInFlow=args.opt_in_flow,
                                 llm=not args.free)
                records.append(record)
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
                out.flush()
                mark = {True: "ok  ", False: "MISS", None: "    "}[record["expectMet"]]
                print(f"[{repeat + 1}/{args.repeat} {index:>2}/{len(cases)}] {mark} {record['id']:<24} "
                      f"{record['outcome']:<9} saved {record.get('percentSaved', 0):>5}%  "
                      f"llm {record['llmCalls']}  {record['latencyMs']} ms")
                #Every later call would fail the same way, and the fallbacks would make the run look real
                if any(error.endswith("AuthenticationError") for error in record["callErrors"]):
                    sys.exit("\nStopped: the Anthropic API rejected the key (401). If ANTHROPIC_API_KEY is "
                             "exported in your shell, it's used instead of the one in .env. The records so far "
                             f"are in {shown(partialPath)}; {recordsPath.name} is unchanged.")

    if args.answers:
        measureAndSave(records, partialPath, cases, args)
    if args.judge:
        judgeAndSave(records, partialPath, cases, args.judge)
    summary = commitRun(records, partialPath, recordsPath, summaryPath, pricing)
    print(f"\nRecords: {shown(recordsPath)}")
    #A failed call falls back to the original or local rewrite, so the run still finishes and looks plausible
    if summary["apiErrors"]:
        print(f"\nWARNING: {summary['apiErrors']} API calls failed; these numbers don't measure the agents. "
              "See callErrors in the records.")


#Adds --answers measurements to the records and writes them all back, since the picked records are already on disk
def measureAndSave(records: list[dict], recordsPath: Path, cases: list[dict], args):
    model = savedTokenModel(args.saved_price_model)
    print(f"\nMeasuring answers from {model} for up to {args.answers} rewritten prompts...")
    measured = addAnswers(records, {case["id"]: case["prompt"] for case in cases}, args.answers, model)
    saveRecords(records, recordsPath)
    print(f"Measured {measured}.")


#Adds --judge verdicts to the records and writes them all back
def judgeAndSave(records: list[dict], recordsPath: Path, cases: list[dict], count: int):
    print(f"\nJudging up to {count} rewritten prompts with {JUDGE_MODEL}...")
    judged = addJudgements(records, {case["id"]: case["prompt"] for case in cases}, count)
    saveRecords(records, recordsPath)
    print(f"Judged {judged}.")


def saveRecords(records: list[dict], recordsPath: Path):
    recordsPath.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")


#A path as printed: relative to the repo when it's inside it
def shown(path: Path) -> Path:
    try:
        return path.relative_to(REPO)
    except ValueError:
        return path


#Where a run writes its records until it finishes: <label>.jsonl.partial (gitignored)
def partialPathOf(recordsPath: Path) -> Path:
    return recordsPath.with_name(recordsPath.name + ".partial")


"""
* @brief Puts a finished run's records and summary in place together.
* @post
* 1. The summary is worked out first, so if that raises, neither file is replaced.
* 2. Then the partial records replace <label>.jsonl and the summary is written, so the two always describe the same
*    run. A run that stopped before this (Ctrl-C, a rejected key, a crash) leaves the last finished run's pair as it
*    was, and its records in the partial file.
"""
def commitRun(records: list[dict], partialPath: Path, recordsPath: Path, summaryPath: Path,
              pricing: tuple[dict[str, dict[str, float]], float]) -> dict:
    summary = summarize(records, pricing)
    partialPath.replace(recordsPath)
    return writeSummary(records, summaryPath, pricing, summary)


#Summarizes the records (unless given the summary), writes the summary file and prints it, warning about any model it
#couldn't price
def writeSummary(records: list[dict], summaryPath: Path, pricing: tuple[dict[str, dict[str, float]], float],
                 summary: dict | None = None) -> dict:
    summary = summary or summarize(records, pricing)
    summaryPath.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print()
    printSummary(summary)
    print(f"\nSummary: {shown(summaryPath)}")
    if summary["unpricedModels"]:
        print(f"\nWARNING: no price in {PRICES_FILE.name} for {', '.join(summary['unpricedModels'])}; "
              "pipelineCostUsd leaves their calls out.")
    return summary


if __name__ == "__main__":
    main()
