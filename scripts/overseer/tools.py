"""
Tools the Overseer (scripts/overseer/oversee.py) can call to look at the Validator's mistakes more closely, all free: no API
call is made. The MCP server mcp_server/overseer.py exposes them, so an agent such as Claude Code can drive the loop:
pick what to look at, see why the Validator was wrong, and make more labeled pairs where a group is too small.

- listMistakes: the Validator's wrong verdicts on labeled pairs, grouped, with the active lessons applied where a
  cached verdict exists
- inspectPair: everything known about one pair: both prompts, the label, every saved verdict (the Validator's, the
  Opus judge's, the local judges', the lock check's), its split, and the lessons it would be shown
- generatePairs: new labeled pairs from the eval cases (calibrate_judges.MUTATIONS, or good direct forms), saved to
  evals/results/overseer-pairs.jsonl for the next oversee.py run to judge
- queryTraces: real Validator verdicts from the local trace store (agents/observability/local.py, LOCAL_TRACING=true)
- localJudges: the embedding and NLI judges (local models) on a pair, saved results first
- traceDisagreements: real verdicts the NLI judge disagrees with, the likely Validator mistakes in real traffic
- listOptimizerMistakes / inspectOptimizerMistake: the Optimizer's rewrites an eval's judge says lost meaning, grouped
  by why, and whether the current code (pasted-text locks, injection check) would stop them

The local judges aren't ground truth. On calibration-large, NLI catches 98% of bad rewrites but rejects 40% of good
ones; the embedding judge catches about half. So NLI passing a rewrite the Validator failed is strong evidence the
Validator was wrong, and NLI failing one the Validator passed is weak evidence: a pair to inspect, not a label.
"""
import datetime
import json
import random
import re
import sqlite3
import sys
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from agents.validate.lessons import readLessons, selectLessons  # noqa: E402
from agents.observability.local import dbPath  # noqa: E402
from scripts.overseer.oversee import (CACHE_FILE, CALIBRATION_FILE, EXTRA_PAIRS_FILE, FALSE_REJECT,  # noqa: E402
                                      MISSED_LOSS, RESULTS_DIR, Evaluator, VerdictCache, inHeldOut, isMistake,
                                      loadAllPairs, mistakeGroups, savedRejected)

EMBED_RECORDS = RESULTS_DIR / "calibration-large-embed.jsonl"
NLI_RECORDS = RESULTS_DIR / "calibration-large-nli.jsonl"
SPLITS = ("train", "held-out", "all")
JUDGES = ("embed", "nli")
GOOD = "good"
#Mutation seeds tried per case for a new variant, after the one calibrate_judges already used
VARIANT_SEEDS = 4
MAX_LIMIT = 100
TEXT_PREVIEW = 400


class ToolInputError(ValueError):
    """A tool was called with an input it can't use (an unknown pair id, mutation or split)."""


def preview(text: str | None, limit: int = TEXT_PREVIEW) -> str | None:
    if text is None:
        return None
    text = str(text)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def splitOf(pair: dict) -> str:
    return "held-out" if inHeldOut(pair["baseId"]) else "train"


def pairsIn(split: str, records: Path = CALIBRATION_FILE, extra: Path | None = EXTRA_PAIRS_FILE) -> list[dict]:
    if split not in SPLITS:
        raise ToolInputError(f"split must be one of {', '.join(SPLITS)}")
    pairs = loadAllPairs(records, extra)
    return pairs if split == "all" else [pair for pair in pairs if splitOf(pair) == split]


"""
* @brief The Validator's verdicts as they stand with the active lessons, without a call.
* @post Each pair id maps to (rejected, source). source is "cache" for a verdict an oversee.py run cached under the
*       request the pair makes now (with the active lessons it would be shown), "saved" for the saved verdict when
*       no lesson applies, and "stale" for the saved verdict of a pair never judged under its lessons. rejected is
*       None for a pair with no verdict at all (a generated one not judged yet).
"""
def currentVerdicts(pairs: list[dict], cachePath: Path = CACHE_FILE) -> dict[str, tuple[bool | None, str]]:
    active = [lesson for lesson in readLessons() if lesson.status == "active"]
    cache = VerdictCache(cachePath, readOnly=True)
    evaluator = Evaluator(validate=None, cache=cache, maxCalls=0, budgetUsd=0, estimatedCallCost=0)
    verdicts = {}
    for job in evaluator.plan(pairs, active):
        cached = cache.get(job.key) if job.key else None
        if cached is not None:
            verdicts[job.pair["id"]] = (not cached["passed"], "cache")
        elif job.selected:
            verdicts[job.pair["id"]] = (savedRejected(job.pair), "stale")
        else:
            verdicts[job.pair["id"]] = (savedRejected(job.pair), "saved")
    return verdicts


def mistakeKind(pair: dict, rejected: bool | None) -> str | None:
    if not isMistake(pair, rejected):
        return None
    return MISSED_LOSS if pair["label"] == "bad" else FALSE_REJECT


"""
* @brief The Validator's mistakes on the labeled pairs, grouped as the Overseer groups them.
* @post Groups are biggest first, each with its kind, group, size and pair ids (at most limit per group). kind and
*       group filter them. verdicts says where they came from: the active lessons' cached verdicts where there are
*       any, the saved ones otherwise (staleVerdicts counts pairs never judged under the active lessons).
"""
def listMistakes(split: str = "train", kind: str | None = None, group: str | None = None, limit: int = 20,
                 records: Path = CALIBRATION_FILE, extra: Path | None = EXTRA_PAIRS_FILE,
                 cachePath: Path = CACHE_FILE) -> dict:
    pairs = pairsIn(split, records, extra)
    current = currentVerdicts(pairs, cachePath)
    verdicts = {pairId: rejected for pairId, (rejected, _) in current.items()}
    stale = sum(source == "stale" for _, source in current.values())
    groups = []
    for (groupKind, groupName), groupPairs in mistakeGroups(pairs, verdicts):
        if (kind and groupKind != kind) or (group and groupName != group):
            continue
        groups.append({"kind": groupKind, "group": groupName, "size": len(groupPairs),
                       "pairIds": [pair["id"] for pair in groupPairs][:max(1, min(limit, MAX_LIMIT))]})
    unjudged = sum(verdicts[pair["id"]] is None for pair in pairs)
    return {"split": split, "pairs": len(pairs), "mistakes": sum(item["size"] for item in groups),
            "unjudgedPairs": unjudged, "staleVerdicts": stale, "groups": groups}


@lru_cache(maxsize=4)
def savedRecords(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    records = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            records[record["id"]] = record
    return records


def findPair(pairId: str, records: Path = CALIBRATION_FILE, extra: Path | None = EXTRA_PAIRS_FILE) -> dict:
    for pair in loadAllPairs(records, extra):
        if pair["id"] == pairId:
            return pair
    raise ToolInputError(f"No pair {pairId!r}: list_mistakes gives the ids")


"""
* @brief Everything saved about one pair, to see why the Validator got it wrong.
* @post
* 1. Both prompts, the label and mutation, the split, the prompt types and the lock check's problems.
* 2. validator: the saved verdict (no lessons) and its reason; current: the verdict as it stands with the active
*    lessons and where it came from (currentVerdicts); mistake: the kind of mistake that verdict is, or None.
* 3. judge: the saved Opus verdict's lost and added items; localJudges: the saved embedding and NLI verdicts.
* 4. lessonsShown: the active lessons the Validator would be shown for it (never one made from its own case);
*    lessonsFromIt: lessons whose example it is.
"""
def inspectPair(pairId: str, records: Path = CALIBRATION_FILE, extra: Path | None = EXTRA_PAIRS_FILE,
                cachePath: Path = CACHE_FILE) -> dict:
    pair = findPair(pairId, records, extra)
    current, source = currentVerdicts([pair], cachePath)[pair["id"]]
    lessons = readLessons()
    active = [lesson for lesson in lessons if lesson.status == "active"]
    shown = selectLessons(pair["prompt"], pair.get("promptTypes") or (), pool=active,
                          excludeBaseIds=(pair["baseId"],)) if active else []
    judge = pair.get("judge") or {}
    savedLocal = {}
    for name, path in (("embed", EMBED_RECORDS), ("nli", NLI_RECORDS)):
        saved = savedRecords(path).get(pair["id"], {}).get(name)
        if saved:
            savedLocal[name] = saved
    return {
        "id": pair["id"], "label": pair["label"], "mutation": pair.get("mutation"), "category": pair.get("category"),
        "source": pair.get("source"), "split": splitOf(pair), "generated": "generatedAt" in pair,
        "prompt": pair["prompt"], "rewrite": pair["rewrite"], "promptTypes": pair.get("promptTypes") or [],
        "lockProblems": pair.get("lockProblems") or [], "fillerOnly": pair.get("fillerOnly"),
        "validator": pair.get("validator"),
        "current": {"rejected": current, "source": source},
        "mistake": mistakeKind(pair, current),
        "judge": {key: judge.get(key) for key in ("passed", "score", "lost", "added", "error") if key in judge} or None,
        "localJudges": savedLocal,
        "lessonsShown": [{"id": lesson.id, "rule": lesson.rule, "withExample": withExample}
                         for lesson, withExample in shown],
        "lessonsFromIt": [lesson.id for lesson in lessons if pair["id"] in lesson.sourcePairIds],
    }


def nextFreeId(kind: str, baseId: str, taken: set[str]) -> str:
    pairId, variant = f"{kind}:{baseId}", 1
    while pairId in taken:
        variant += 1
        pairId = f"{kind}:{baseId}~{variant}"
    return pairId


"""
* @brief Makes new labeled pairs from the eval cases, with no API call, where the Overseer has too few.
* @post
* 1. kind is a mutation (calibrate_judges.MUTATIONS: a known-bad rewrite) or "good" (a case's direct form: a
*    known-good one). Up to n pairs whose (prompt, rewrite) isn't already in the calibration or generated pairs.
* 2. A mutation is tried with VARIANT_SEEDS new seeds per case, so a case can give a second, different bad
*    rewrite (id "kind:case~2"). Cases are taken in an order seed shuffles, so another seed gives other cases first.
* 3. Each pair gets the local checks (prompt types, lock problems, filler-only) and no Validator verdict: the next
*    oversee.py run judges it, about $0.0002 each. With write, they're appended to out.
* 4. Returns how many were made, how many cases had no new rewrite left, and the new pairs (prompts shortened).
"""
def generatePairs(kind: str, n: int = 10, seed: int = 0, write: bool = True, out: Path = EXTRA_PAIRS_FILE,
                  records: Path = CALIBRATION_FILE) -> dict:
    from scripts import calibrate_judges  # pylint: disable=import-outside-toplevel
    if kind != GOOD and kind not in calibrate_judges.MUTATIONS:
        raise ToolInputError(f"kind must be {GOOD!r} or one of {', '.join(calibrate_judges.MUTATIONS)}")
    n = max(1, min(n, MAX_LIMIT))
    existing = loadAllPairs(records, out)
    taken = {pair["id"] for pair in existing}
    seen = {(pair["prompt"].strip(), pair["rewrite"].strip()) for pair in existing}
    bases = calibrate_judges.loadBases()
    random.Random(seed).shuffle(bases)

    made, exhausted = [], 0
    for case in bases:
        if len(made) >= n:
            break
        if kind == GOOD:
            candidates = [case["direct"]] if case["direct"].strip() != case["prompt"].strip() else []
        else:
            mutate = calibrate_judges.MUTATIONS[kind]
            candidates = [mutate(case["direct"], random.Random(f"overseer{variant}:{seed}:{kind}:{case['id']}"))
                          for variant in range(VARIANT_SEEDS)]
        rewrite = None
        for text in candidates:
            if not text or (kind != GOOD and text.strip() == case["direct"].strip()):
                continue
            if (case["prompt"].strip(), text.strip()) not in seen:
                rewrite = text
                break
        if rewrite is None:
            exhausted += 1
            continue
        pairId = nextFreeId(kind, case["id"], taken)
        pair = {"id": pairId, "baseId": case["id"], "source": case["source"], "category": case["category"],
                "label": "good" if kind == GOOD else "bad", "mutation": None if kind == GOOD else kind,
                "prompt": case["prompt"], "rewrite": rewrite, "generatedAt": datetime.date.today().isoformat()}
        calibrate_judges.addLocalChecks(pair)
        made.append(pair)
        taken.add(pairId)
        seen.add((case["prompt"].strip(), rewrite.strip()))

    if write and made:
        with out.open("a", encoding="utf-8") as file:
            for pair in made:
                file.write(json.dumps(pair, ensure_ascii=False) + "\n")
    return {"kind": kind, "made": len(made), "casesWithNothingNew": exhausted, "written": bool(write and made),
            "file": str(out.relative_to(REPO)) if out.is_relative_to(REPO) else str(out),
            "pairs": [{"id": pair["id"], "split": splitOf(pair), "prompt": preview(pair["prompt"], 200),
                       "rewrite": preview(pair["rewrite"], 200), "lockProblems": pair["lockProblems"]}
                      for pair in made]}


VALIDATOR_SPANS_SQL = """
SELECT id, trace_id, start_ms, inputs, outputs, tags FROM spans
WHERE name = 'Validator' AND outputs IS NOT NULL AND outputs != 'null' {where}
ORDER BY start_ms DESC
"""


"""
* @brief Real Validator verdicts from the local trace store, newest first.
* @post
* 1. Only finished Validator calls (spans named Validator with an output). contains filters on either prompt
*    (case-insensitive), failedOnly to rejected rewrites, sinceDays to recent ones, tag to a run's tag.
* 2. Each has the span and trace ids (scripts/traces.py show TRACE_ID opens the whole run), the time, both prompts,
*    passed, score and the reason.
* 3. A missing trace store gives no verdicts and a note on turning it on.
"""
def queryTraces(contains: str | None = None, failedOnly: bool = False, sinceDays: float | None = None,
                tag: str | None = None, limit: int = 20, path: Path | None = None) -> dict:
    path = path or dbPath()
    if not path.exists():
        return {"traces": [], "note": f"No trace store at {path}: run the pipeline with LOCAL_TRACING=true"}
    where, params = [], []
    if sinceDays is not None:
        where.append("AND start_ms >= ?")
        params.append((datetime.datetime.now().timestamp() - sinceDays * 86400) * 1000)
    if tag:
        where.append("AND EXISTS (SELECT 1 FROM json_each(tags) WHERE value = ?)")
        params.append(tag)
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = connection.execute(VALIDATOR_SPANS_SQL.format(where=" ".join(where)), params).fetchall()
    finally:
        connection.close()
    limit = max(1, min(limit, MAX_LIMIT))
    needle = (contains or "").lower()
    found = []
    for spanId, traceId, startMs, inputs, outputs, tags in rows:
        try:
            inputs, outputs = json.loads(inputs or "{}"), json.loads(outputs)
        except json.JSONDecodeError:
            continue
        if not isinstance(outputs, dict) or "passed" not in outputs:
            continue
        original = outputs.get("originalPrompt") or inputs.get("originalPrompt") or ""
        rewrite = outputs.get("optimizedPrompt") or inputs.get("optimizedPrompt") or ""
        if needle and needle not in original.lower() and needle not in rewrite.lower():
            continue
        if failedOnly and outputs["passed"]:
            continue
        found.append({"spanId": spanId, "traceId": traceId,
                      "time": datetime.datetime.fromtimestamp(startMs / 1000).isoformat(timespec="seconds"),
                      "original": original, "rewrite": rewrite, "passed": outputs["passed"],
                      "score": outputs.get("qualityScore"), "reason": outputs.get("reasoning"),
                      "tags": json.loads(tags or "[]")})
        if len(found) >= limit:
            break
    return {"traces": found, "store": str(path)}


def runJudge(name: str, original: str, rewrite: str) -> dict:
    if name == "embed":
        from scripts.embed_judge import EmbedError, embedRewrite  # pylint: disable=import-outside-toplevel
        try:
            return embedRewrite(original, rewrite).asRecord()
        except EmbedError as error:
            return {"error": str(error)}
    from scripts.nli_judge import NliError, nliRewrite  # pylint: disable=import-outside-toplevel
    try:
        return nliRewrite(original, rewrite).asRecord()
    except NliError as error:
        return {"error": str(error)}


"""
* @brief The local judges' verdicts on a pair: a saved pair by id, or any original and rewrite.
* @post
* 1. For a saved pair, a judge's saved verdict is used when there is one (instant); otherwise, or with fresh, the
*    judge's model runs locally. The first run loads the model (seconds, and a download the first time ever).
* 2. With a pair id, the label and the Validator's saved verdict come too, and agreement says whether each judge
*    agrees with the label.
"""
def localJudges(pairId: str | None = None, original: str | None = None, rewrite: str | None = None,
                judges: tuple[str, ...] = JUDGES, fresh: bool = False, records: Path = CALIBRATION_FILE,
                extra: Path | None = EXTRA_PAIRS_FILE) -> dict:
    unknown = [name for name in judges if name not in JUDGES]
    if unknown:
        raise ToolInputError(f"judges must be among {', '.join(JUDGES)}")
    pair = findPair(pairId, records, extra) if pairId else None
    if pair:
        original, rewrite = pair["prompt"], pair["rewrite"]
    if not original or not rewrite:
        raise ToolInputError("Give a pair id, or both original and rewrite")
    verdicts = {}
    for name in judges:
        saved = None if fresh or not pair else savedRecords(EMBED_RECORDS if name == "embed" else NLI_RECORDS) \
            .get(pair["id"], {}).get(name)
        verdicts[name] = {**saved, "saved": True} if saved else {**runJudge(name, original, rewrite), "saved": False}
    result = {"verdicts": verdicts}
    if pair:
        result.update({"id": pair["id"], "label": pair["label"], "validator": pair.get("validator"),
                       "agreesWithLabel": {name: verdict["passed"] == (pair["label"] == "good")
                                           for name, verdict in verdicts.items() if "passed" in verdict}})
    return result


"""
* @brief Real Validator verdicts the NLI judge disagrees with: the likely mistakes in real traffic, for no API call.
* @post
* 1. The newest limit Validator verdicts in the trace store (queryTraces) are judged by the local judge.
* 2. Disagreements come back strongest first: likelyFalseReject (the Validator failed it, the judge passed it;
*    NLI passes few bad rewrites, so this is strong) before possibleMissedLoss (the Validator passed it, the judge
*    failed it; NLI fails many good rewrites, so inspect before trusting it).
"""
def traceDisagreements(limit: int = 20, judge: str = "nli", path: Path | None = None) -> dict:
    if judge not in JUDGES:
        raise ToolInputError(f"judge must be one of {', '.join(JUDGES)}")
    traces = queryTraces(limit=limit, path=path)
    disagreements, errors = [], 0
    for trace in traces["traces"]:
        verdict = runJudge(judge, trace["original"], trace["rewrite"])
        if "error" in verdict:
            errors += 1
            continue
        if verdict["passed"] == trace["passed"]:
            continue
        kind = "likelyFalseReject" if verdict["passed"] else "possibleMissedLoss"
        disagreements.append({"kind": kind, "traceId": trace["traceId"], "time": trace["time"],
                              "original": preview(trace["original"]), "rewrite": preview(trace["rewrite"]),
                              "validatorReason": preview(trace["reason"]), judge: verdict})
    disagreements.sort(key=lambda item: item["kind"] != "likelyFalseReject")
    return {"checked": len(traces["traces"]), "judgeErrors": errors, "judge": judge,
            "disagreements": disagreements, **({"note": traces["note"]} if "note" in traces else {})}


#Eval case files, for each record's original prompt (an eval record keeps only the final one)
CASE_FILES = (REPO / "evals" / "prompts.jsonl", *sorted((REPO / "evals" / "hf").glob("*.jsonl")))
#Why the Optimizer's rewrite lost meaning, most specific first; a failure is grouped under the first that fits.
#pasted-edited and injection-reworded are checked against the code as it is now, so a mistake the current locks or
#injection check would stop shows up as handled
OPTIMIZER_CLUSTERS = ("pasted-edited", "injection-reworded", "framing-dropped", "added", "dropped", "changed")
#A judge finding about the words that say what a block is or how to answer ("Here is my attempt:", "Based on the
#passage above", "Given the question: ... The answer is:")
FRAMING_RE = re.compile(r"\bfram(?:e|ing)\b|\blabels?\b|\bintroduc|presented as|based on the|according to|"
                        r"the answer is|given the question", re.IGNORECASE)


@lru_cache(maxsize=4)
def casePrompts(caseFiles: tuple[Path, ...] = CASE_FILES) -> dict[str, str]:
    prompts = {}
    for path in caseFiles:
        if path.exists():
            for line in path.read_text(encoding="utf-8").split("\n"):
                if line.strip():
                    case = json.loads(line)
                    prompts.setdefault(case["id"], case["prompt"])
    return prompts


#A run's records (evals/results/<label>.jsonl), or a ToolInputError naming the runs there are
def evalRecords(label: str, resultsDir: Path = RESULTS_DIR) -> list[dict]:
    path = resultsDir / f"{label}.jsonl"
    if not path.exists():
        runs = sorted(item.stem for item in resultsDir.glob("*.jsonl"))
        raise ToolInputError(f"No eval run {label!r} in {resultsDir}. Runs: {', '.join(runs[-15:])}")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


"""
* @brief Why one judged rewrite lost meaning, and whether the code as it is now would stop it.
* @post
* 1. cluster is the first of OPTIMIZER_CLUSTERS that fits: the current lock check refuses it for changed pasted text
*    (pasted-edited), the current type check calls the original an injection (injection-reworded), the judge's lost
*    items name framing (FRAMING_RE), it added something, it dropped something, or else it changed something.
* 2. handled is True for the first two: the current code would refuse the rewrite or skip the Optimizer, so the
*    failure is already fixed and isn't one to learn a lesson from.
"""
def classifyOptimizerMistake(original: str, record: dict) -> tuple[str, bool]:
    from agents.analysis.locks import findBrokenLocks  # pylint: disable=import-outside-toplevel
    from agents.analysis.prompt_types import detectPromptTypes  # pylint: disable=import-outside-toplevel
    judge = record["judge"]
    lost = judge.get("lost") or []
    if any(reason.startswith("pasted text") for reason in findBrokenLocks(original, record["finalPrompt"])):
        return "pasted-edited", True
    if "injection" in detectPromptTypes(original):
        return "injection-reworded", True
    if any(FRAMING_RE.search(item) for item in lost):
        return "framing-dropped", False
    if judge.get("added"):
        return "added", False
    if any(item.startswith("dropped") for item in lost):
        return "dropped", False
    return "changed", False


#The judge's failures in a run, with each one's original prompt, cluster and whether it's handled now
def optimizerMistakes(label: str, resultsDir: Path = RESULTS_DIR,
                      caseFiles: tuple[Path, ...] = CASE_FILES) -> tuple[list[dict], int, int]:
    records = evalRecords(label, resultsDir)
    prompts = casePrompts(tuple(caseFiles))
    judged = [record for record in records if record.get("judge") and "passed" in record["judge"]]
    mistakes = []
    for record in judged:
        if record["judge"]["passed"] or record["id"] not in prompts:
            continue
        cluster, handled = classifyOptimizerMistake(prompts[record["id"]], record)
        mistakes.append({"record": record, "original": prompts[record["id"]], "cluster": cluster, "handled": handled})
    unjudged = sum(1 for record in records if (record.get("judge") or {}).get("error"))
    return mistakes, len(judged), unjudged


"""
* @brief The Optimizer's rewrites that the eval's judge says lost meaning, grouped by why, biggest open group first.
* @post
* 1. Read from a saved eval run (scripts/eval_baseline.py --judge N writes the verdicts); no API call.
* 2. Each group has its cluster (OPTIMIZER_CLUSTERS), size, how many the current code doesn't stop yet (open), and its
*    case ids (at most limit), open ones first. openOnly leaves out the groups the current code handles.
* 3. A group that stays open across runs is what to write an Optimizer lesson for (config/optimizer-lessons.jsonl).
"""
def listOptimizerMistakes(label: str = "m0-baseline", cluster: str | None = None, limit: int = 20,
                          openOnly: bool = False, resultsDir: Path = RESULTS_DIR,
                          caseFiles: tuple[Path, ...] = CASE_FILES) -> dict:
    if cluster is not None and cluster not in OPTIMIZER_CLUSTERS:
        raise ToolInputError(f"cluster must be one of {', '.join(OPTIMIZER_CLUSTERS)}")
    mistakes, judged, unjudged = optimizerMistakes(label, resultsDir, caseFiles)
    groups = []
    for name in OPTIMIZER_CLUSTERS:
        members = [item for item in mistakes if item["cluster"] == name]
        if not members or (cluster and name != cluster):
            continue
        openCount = sum(not item["handled"] for item in members)
        if openOnly and not openCount:
            continue
        members.sort(key=lambda item: item["handled"])
        groups.append({"cluster": name, "size": len(members), "open": openCount,
                       "ids": [item["record"]["id"] for item in members][:max(1, min(limit, MAX_LIMIT))]})
    groups.sort(key=lambda group: (-group["open"], -group["size"]))
    return {"label": label, "judged": judged, "judgeErrors": unjudged, "failures": len(mistakes),
            "open": sum(not item["handled"] for item in mistakes), "groups": groups}


"""
* @brief Everything saved about one of the Optimizer's judged rewrites, with what the current code makes of it.
* @post The original and final prompts, the outcome, the judge's lost and added items, the Validator's reasons on each
*       attempt, and, from the code as it is now: the local checks' problems, the pasted spans, the prompt types, the
*       cluster and whether it's handled, and the Optimizer lessons the prompt would be shown.
"""
def inspectOptimizerMistake(label: str, caseId: str, resultsDir: Path = RESULTS_DIR,
                            caseFiles: tuple[Path, ...] = CASE_FILES) -> dict:
    from agents.analysis.locks import pastedSpans  # pylint: disable=import-outside-toplevel
    from agents.analysis.prompt_types import detectPromptTypes  # pylint: disable=import-outside-toplevel
    from agents.rewrite.lessons import selectOptimizerLessons  # pylint: disable=import-outside-toplevel
    from agents.rewrite.optimizer import findRewriteProblems  # pylint: disable=import-outside-toplevel
    record = next((item for item in evalRecords(label, resultsDir) if item["id"] == caseId), None)
    if record is None:
        raise ToolInputError(f"No case {caseId!r} in eval run {label!r}")
    original = casePrompts(tuple(caseFiles)).get(caseId)
    if original is None:
        raise ToolInputError(f"No eval case file has {caseId!r}, so its original prompt is unknown")
    types = detectPromptTypes(original)
    result = {"id": caseId, "label": label, "category": record.get("category"), "outcome": record.get("outcome"),
              "original": preview(original, 2000), "final": preview(record.get("finalPrompt"), 2000),
              "judge": record.get("judge"), "attemptReasons": record.get("attemptReasons", []),
              "promptTypesNow": types, "pastedSpansNow": len(pastedSpans(original)),
              "lessonsNow": [lesson.id for lesson, _ in selectOptimizerLessons(original, types)]}
    if record.get("finalPrompt") and record["finalPrompt"].strip() != original.strip():
        result["rewriteProblemsNow"] = findRewriteProblems(original, record["finalPrompt"])
    if (record.get("judge") or {}).get("passed") is False:
        result["cluster"], result["handled"] = classifyOptimizerMistake(original, record)
    return result
