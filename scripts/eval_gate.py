"""
Measures what the Optimizer gate leaves behind: for every prompt the gate keeps from the Optimizer, what the Optimizer
would have added had it been called. Makes real Claude API calls, but only for those prompts.

Each case runs the free pass first (runPipeline with llm=False, no API call), which says whether the Optimizer would be
called and, if not, why (OrchestrationResult.optimizerSkipped). A prompt the gate skipped (orchestrator.GATE_SKIPS: too
short, nothing cuttable flagged, or a local rewrite that looked finished) then runs again with forceOptimizer, the way
"Make it clearer" runs after the free result: told the free result was already shown, so a rewrite has to save
MIN_TOKENS_SAVED more than the local rewrite did to be used. Prompts the gate sends to the Optimizer anyway are left
to scripts/eval_baseline.py, and prompts the safety rules skip (a type that may not be optimized, not English) are
counted but never forced.

The summary reports, overall and by skip reason, category and expect: how often the forced run improved on the free
result (a different, accepted rewrite) or asked clarifying questions, the extra tokens it saved, what the forced runs
cost and how many sends of each prompt would pay that back. An improvement on a prompt the eval set labels
"unchanged" is suspect, so those are counted apart. --judge N asks the independent judge (scripts/judge.py) whether N of
the improved rewrites still ask for everything their original did.

Usage:
python3 scripts/eval_gate.py [--label gate] [--only id-or-category ...] [--limit N] [--target chatgpt|claude] [--judge N]
python3 scripts/eval_gate.py --summarize gate [--judge N]

Each run writes evals/results/<label>.jsonl (one record per case) and <label>.summary.json.
"""
import argparse
import json
import random
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anthropic import APIError

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts.eval_baseline import (ANSWER_SAMPLE_SEED, ANSWER_WORKERS, DEFAULT_CASES, LOCAL_CACHES, RESULTS_DIR,  # noqa: E402
                                   CallRecorder, RecordingHooks, loadCases, loadPricing, mean, outcomeOf, percentile,
                                   printSummary, rate, summarizeCalls, usd, wilsonInterval)
from scripts.judge import JUDGE_MODEL, JudgeReplyError, judgeRewrite, makeClient as makeJudgeClient  # noqa: E402
from agents.llm.calls import USAGE_KEYS  # noqa: E402
from agents.rewrite.optimizer import findRewriteProblems  # noqa: E402
from agents.pipeline.orchestrator import GATE_SKIPS, runPipeline  # noqa: E402
from agents.llm.tokens import DEFAULT_TARGET, TARGETS  # noqa: E402

#The gate value for a prompt the free pass would send to the Optimizer (optimizerSkipped None, canOptimizeFurther)
SENT = "sent"


"""
* @brief Runs one eval case through the free pass and, when the gate skipped the Optimizer, a forced LLM pass.
* @post
* 1. The token caches and the local checks' parse caches are cleared first, as in eval_baseline.runCase.
* 2. record["gate"] is SENT when the free pass would call the Optimizer, otherwise its optimizerSkipped reason.
* 3. Only a gate skip (GATE_SKIPS) is forced: runPipeline with llm=True, freeResultShown=True and forceOptimizer=True.
*    record["forced"] says whether it ran. Its LLM calls, tokens per model and latency are recorded as in
*    eval_baseline (summarizeCalls); the free pass makes no LLM call, so they're the forced run's alone.
* 4. improved is True when the forced run returned an accepted rewrite that differs from the free result, with no
*    error and no clarifying questions; extraTokensSaved is what it saved beyond the free result (target tokens).
*    asked is True when it asked clarifying questions instead.
* 5. An improved rewrite gets missingMustKeep (the case's mustKeep strings it lost) and rewriteProblems
*    (findRewriteProblems against the original), as eval_baseline records for its final prompt.
* 6. An exception from either pass is recorded as "crash" instead of stopping the eval.
"""
def runCase(case: dict, target: str, recorder: CallRecorder) -> dict:
    for cached in LOCAL_CACHES:
        cached.cache_clear()
    recorder.calls = []
    prompt = case["prompt"]
    record = {"id": case["id"], "category": case["category"], "expect": case["expect"], "forced": False}
    try:
        free = runPipeline(prompt, target, hook=RecordingHooks(), llm=False)
    except Exception as error:  # pylint: disable=broad-except
        record["crash"] = f"free pass: {type(error).__name__}: {error}"
        return record

    record.update({
        "gate": free.optimizerSkipped or SENT,
        "originalTokens": free.auditResult.token_count,
        "localTokens": free.auditResult.localTokenCount,
        "auditIssues": free.auditResult.issues,
        "promptTypes": free.promptTypes,
        "vaguenessLevel": free.vagueness.level,
        "freeOutcome": outcomeOf(free),
        "freeTokensSaved": free.tokensSaved,
        "freePrompt": free.finalPrompt,
    })
    if record["gate"] not in GATE_SKIPS:
        return record

    hooks = RecordingHooks(recorder)
    recorder.calls = []
    record["forced"] = True
    start = time.perf_counter()
    try:
        forced = runPipeline(prompt, target, hook=hooks, llm=True, freeResultShown=True, forceOptimizer=True)
    except Exception as error:  # pylint: disable=broad-except
        forced = None
        record["crash"] = f"forced pass: {type(error).__name__}: {error}"
    record["latencyMs"] = round((time.perf_counter() - start) * 1000)
    record["optimizerActions"] = hooks.actions
    record.update(summarizeCalls(recorder.calls))
    if forced is None:
        return record

    improved = bool(forced.wasOptimized and not forced.error and not forced.needsClarification
                    and forced.finalPrompt.strip() != free.finalPrompt.strip())
    record.update({
        "forcedOutcome": outcomeOf(forced),
        "forcedTokensSaved": forced.tokensSaved,
        "forcedPrompt": forced.finalPrompt,
        "improved": improved,
        "extraTokensSaved": forced.tokensSaved - free.tokensSaved if improved else 0,
        "asked": forced.needsClarification,
        "questions": forced.questions,
        "error": forced.error,
        "attemptPassed": [attempt.passed for attempt in forced.attempts],
        "attemptReasons": [attempt.reasoning for attempt in forced.attempts],
        "missingMustKeep": ([keep for keep in case["mustKeep"] if keep.lower() not in forced.finalPrompt.lower()]
                            if improved else []),
        "rewriteProblems": findRewriteProblems(prompt, forced.finalPrompt) if improved else [],
    })
    return record


#USD for a set of records' LLM calls, from their tokens per model; models with no price are left out
def costOf(records: list[dict], prices: dict[str, dict[str, float]]) -> float:
    return sum(usage.get(key, 0) * prices[model][key]
               for record in records for model, usage in record.get("tokensPerModel", {}).items() if model in prices
               for key in USAGE_KEYS)


#The numbers for one group of records (all of them, or one skip reason, category or expect)
def groupStats(records: list[dict], prices: dict[str, dict[str, float]]) -> dict:
    forced = [record for record in records if record.get("forced") and "forcedOutcome" in record]
    improved = [record for record in forced if record["improved"]]
    return {
        "cases": len(records),
        "forced": len(forced),
        "improved": len(improved),
        "improvedRate": rate(len(improved), len(forced)),
        "asked": sum(record["asked"] for record in forced),
        "extraTokensSaved": sum(record["extraTokensSaved"] for record in improved),
        "costUsd": usd(costOf(forced, prices)),
    }


"""
* @brief Turns every record from a run into the numbers that say what the gate leaves behind.
* @post
* 1. Rates are fractions rounded to 3 places, None when nothing was measured; the same keys are always present.
* 2. gateCounts counts every case by gate (SENT, each skip reason). The rest is about the forced runs (gate skips).
* 3. improvedRate has its 95% Wilson interval. extraTokensSaved is summed over improved runs, and
*    extraShareOfFreeSaving compares it to what the free pass saved on the same prompts.
* 4. forcedCostUsd is what the forced runs' API calls cost (config/prices.yaml); extraValueUsd is extraTokensSaved at
*    the saved-token price for one send; breakEvenSends is how many sends of each prompt would pay the calls back.
* 5. byGate, byCategory and byExpect split the forced runs (groupStats). improvedOnUnchanged lists the improved
*    prompts the eval set labels "unchanged", whose rewrite is suspect; mustKeepViolations and rewriteProblemCases list
*    the improved rewrites that lost a mustKeep string or fail the local checks.
* 6. The judge keys (judgeCases, judgeMeaningKeptRate...) are filled when --judge ran.
"""
def summarize(records: list[dict], pricing: tuple[dict[str, dict[str, float]], float] | None = None) -> dict:
    prices, savedTokenPrice = pricing or loadPricing()
    forced = [record for record in records if record.get("forced") and "forcedOutcome" in record]
    improved = [record for record in forced if record["improved"]]
    extraTokens = sum(record["extraTokensSaved"] for record in improved)
    freeSavedOnForced = sum(record["freeTokensSaved"] for record in forced)
    forcedCost = costOf(forced, prices)
    extraValue = extraTokens * savedTokenPrice
    judged = [record for record in improved if "judge" in record and "error" not in record["judge"]]

    def groupedBy(key: str) -> dict:
        groups = defaultdict(list)
        for record in records:
            if record.get("forced"):
                groups[str(record.get(key))].append(record)
        return {name: groupStats(group, prices) for name, group in sorted(groups.items())}

    return {
        "runs": len(records),
        "gateCounts": dict(Counter(record.get("gate", "crash") for record in records).most_common()),
        "forcedRuns": len(forced),
        "improved": len(improved),
        "improvedRate": rate(len(improved), len(forced)),
        "improvedCI95": wilsonInterval(len(improved), len(forced)),
        "asked": sum(record["asked"] for record in forced),
        "forcedOutcomes": dict(Counter(record["forcedOutcome"] for record in forced).most_common()),
        "extraTokensSaved": extraTokens,
        "extraTokensPerImproved": mean([record["extraTokensSaved"] for record in improved]),
        "freeTokensSavedOnForced": freeSavedOnForced,
        "extraShareOfFreeSaving": rate(extraTokens, freeSavedOnForced),
        "originalTokensOnForced": sum(record["originalTokens"] for record in forced),
        "forcedCostUsd": usd(forcedCost),
        "forcedCostPerRunUsd": usd(forcedCost / len(forced)) if forced else None,
        "extraValueUsd": usd(extraValue),
        "netUsd": usd(extraValue - forcedCost),
        "breakEvenSends": round(forcedCost / extraValue, 1) if extraValue else None,
        "optimizerTurnsMean": mean([record["optimizerTurns"] for record in forced]),
        "validatorCalls": sum(record["validatorCalls"] for record in forced),
        "latencyMsP50": percentile([record["latencyMs"] for record in forced], 50),
        "latencyMsP95": percentile([record["latencyMs"] for record in forced], 95),
        "apiErrors": sum(len(record["callErrors"]) for record in forced),
        "crashes": sorted(record["id"] for record in records if "crash" in record),
        "byGate": groupedBy("gate"),
        "byExpect": groupedBy("expect"),
        "byCategory": groupedBy("category"),
        "improvedOnUnchanged": sorted(record["id"] for record in improved if record["expect"] == "unchanged"),
        "mustKeepViolations": sorted(record["id"] for record in improved if record["missingMustKeep"]),
        "rewriteProblemCases": sorted(record["id"] for record in improved if record["rewriteProblems"]),
        "judgeCases": len(judged) or None,
        "judgeModel": judged[0]["judge"]["model"] if judged else None,
        "judgeMeaningKeptRate": rate(sum(r["judge"]["passed"] for r in judged), len(judged)),
        "judgeMeaningKeptCI95": wilsonInterval(sum(r["judge"]["passed"] for r in judged), len(judged)),
        "judgeFailures": sorted(r["id"] for r in judged if not r["judge"]["passed"]) if judged else None,
        "judgeCostUsd": usd(sum(r["judge"].get("costUsd") or 0 for r in judged)) if judged else None,
    }


"""
* @brief Asks the independent judge whether up to count improved rewrites still ask for everything their original did.
* @post
* 1. Improved records not judged yet are picked at random with ANSWER_SAMPLE_SEED, so a rerun picks the same ones.
* 2. Each gets a "judge" entry (scripts/judge.py's verdict), or {"model", "error"} for a failed call or unusable reply.
* 3. Returns how many were judged.
"""
def addJudgements(records: list[dict], prompts: dict[str, str], count: int, client=None) -> int:
    candidates = [record for record in records if record.get("improved") and "judge" not in record]
    picked = random.Random(ANSWER_SAMPLE_SEED).sample(candidates, min(count, len(candidates)))
    if not picked:
        return 0
    client = client or makeJudgeClient()

    def judge(record: dict) -> dict:
        try:
            return judgeRewrite(prompts[record["id"]], record["forcedPrompt"], client).asRecord()
        except (APIError, JudgeReplyError) as error:
            return {"model": JUDGE_MODEL, "error": f"{type(error).__name__}: {error}"}

    with ThreadPoolExecutor(ANSWER_WORKERS) as pool:
        for record, verdict in zip(picked, pool.map(judge, picked)):
            record["judge"] = verdict
    return len(picked)


def saveRecords(records: list[dict], recordsPath: Path):
    recordsPath.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
                           encoding="utf-8")


def writeSummary(records: list[dict], summaryPath: Path, pricing) -> dict:
    summary = summarize(records, pricing)
    summaryPath.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print()
    printSummary(summary)
    print(f"\nSummary: {summaryPath.relative_to(REPO)}")
    return summary


def judgeAndSave(records: list[dict], recordsPath: Path, cases: list[dict], count: int):
    print(f"\nJudging up to {count} improved rewrites with {JUDGE_MODEL}...")
    judged = addJudgements(records, {case["id"]: case["prompt"] for case in cases}, count)
    saveRecords(records, recordsPath)
    print(f"Judged {judged}.")


def main():
    parser = argparse.ArgumentParser(description="Measure what the Optimizer gate leaves behind.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="eval set, one JSON case per line")
    parser.add_argument("--label", default="gate", help="name for the results files (default: gate)")
    parser.add_argument("--only", nargs="+", help="run only cases with these ids or categories")
    parser.add_argument("--limit", type=int, help="run only the first N cases (after --only)")
    parser.add_argument("--target", choices=TARGETS, default=DEFAULT_TARGET,
                        help=f"LLM whose tokenizer is used for counts (default: {DEFAULT_TARGET})")
    parser.add_argument("--judge", type=int, default=0, metavar="N",
                        help=f"ask the independent judge ({JUDGE_MODEL}) about N improved rewrites (1 API call each)")
    parser.add_argument("--summarize", metavar="LABEL",
                        help="rewrite LABEL's summary from its saved records instead of running (no API calls "
                             "unless --judge)")
    args = parser.parse_args()

    pricing = loadPricing()
    cases = loadCases(args.cases)
    if args.summarize:
        recordsPath = RESULTS_DIR / f"{args.summarize}.jsonl"
        records = [json.loads(line) for line in recordsPath.read_text(encoding="utf-8").splitlines() if line.strip()]
        if args.judge:
            judgeAndSave(records, recordsPath, cases, args.judge)
        writeSummary(records, RESULTS_DIR / f"{args.summarize}.summary.json", pricing)
        return

    if args.only:
        cases = [case for case in cases if case["id"] in args.only or case["category"] in args.only]
    cases = cases[:args.limit] if args.limit else cases
    if not cases:
        sys.exit("No cases to run.")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    recordsPath = RESULTS_DIR / f"{args.label}.jsonl"
    recorder = CallRecorder(args.target)
    records = []
    with recordsPath.open("w", encoding="utf-8") as out:
        for index, case in enumerate(cases, start=1):
            record = runCase(case, args.target, recorder)
            records.append(record)
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            if record.get("forced"):
                status = ("crash" if "crash" in record else "ask" if record.get("asked")
                          else f"+{record['extraTokensSaved']} tokens" if record.get("improved") else "no gain")
                print(f"[{index:>4}/{len(cases)}] {record['id']:<28} {record['gate']:<16} {status:<12} "
                      f"llm {record.get('llmCalls', 0)}  {record.get('latencyMs', 0)} ms")
            #Every later call would fail the same way, and the fallbacks would make the run look real
            if any(error.endswith("AuthenticationError") for error in record.get("callErrors", [])):
                sys.exit("\nStopped: the Anthropic API rejected the key (401). If ANTHROPIC_API_KEY is "
                         "exported in your shell, it's used instead of the one in .env.")

    if args.judge:
        judgeAndSave(records, recordsPath, cases, args.judge)
    summary = writeSummary(records, RESULTS_DIR / f"{args.label}.summary.json", pricing)
    print(f"\nRecords: {recordsPath.relative_to(REPO)}")
    if summary["apiErrors"]:
        print(f"\nWARNING: {summary['apiErrors']} API calls failed; these numbers don't measure the agents. "
              "See callErrors in the records.")


if __name__ == "__main__":
    main()
