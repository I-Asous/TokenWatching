"""
Measures how far the pipeline's checks and the independent judge can be trusted, on rewrites whose right answer is
known without anyone labeling them by hand. Makes real Claude API calls (except with --dry-run).

Known-good rewrites: every eval case built with a "direct" form, its shortest faithful rewrite. The composed cases
(scripts/build_eval_set.py) are a direct core with waste added, so their direct form is right by construction; the
hand-written ones were written as the shortest rewrite that keeps everything.

Known-bad rewrites: a direct form broken on purpose in one known way (MUTATIONS). A direct form has nothing left to
cut, so any of these loses or changes something the person asked for:
- drop-constraint: delete a sentence that states a rule ("must", "never", "don't" ...)
- drop-detail: delete any other sentence after the first
- flip-negation: "never" -> "always", "don't" -> "do", "without" -> "with" ...
- change-number: double a number ("under 120 words" -> "under 240 words")
- make-required: delete what made a request optional ("maybe add tests" -> "add tests")
- add-requirement: add an instruction the person never gave ("Use bullet points.")

Each pair (original prompt, rewrite) is checked by:
- lockCheck: the local checks the Optimizer runs before it submits (optimizer.findRewriteProblems), no API call
- validator: the pipeline's Validator alone, with the prompt type's pass score and rules, as the pipeline calls it
- gate: what the pipeline does with a submission: lock check, then the filler-only check (a pass with no Validator
  call), then the Validator. A submission whose edits only deleted words it still says also skips the Validator in
  the pipeline; that depends on the Optimizer's edit operations, so it isn't reproduced here
- judge: the independent judge (scripts/judge.py)
- jev: DeepEval's JevEval, fixed yes/no questions answered by TypeSafe's Jev model (scripts/jev_judge.py)
- embed: the local embedding judge, cosine similarity of sentence embeddings (scripts/embed_judge.py); the summary
  also reports embedBestThresholds, the thresholds that would have separated good from bad best on these pairs
- nli: the local NLI judge, sentence-by-sentence entailment in both directions (scripts/nli_judge.py); the summary
  likewise reports nliBestThresholds

For each, the summary reports its catch rate (share of known-bad rewrites it rejects) and false-alarm rate (share
of known-good ones it rejects), with 95% intervals, the catch rate per mutation, and the ids it got wrong. Every
key is top level, so two runs compare with scripts/eval_baseline.py --compare.

Usage:
python3 scripts/calibrate_judges.py [--per-kind 10] [--good 60] [--label calibration] [--skip-judge] [--skip-jev]
                                    [--skip-embed] [--embed-model NAME] [--skip-nli] [--nli-model NAME]
python3 scripts/calibrate_judges.py --add-jev calibration   # run only Jev on a saved run's pairs, then re-summarize
python3 scripts/calibrate_judges.py --add-embed calibration # same for the embedding judge (local, no API calls)
python3 scripts/calibrate_judges.py --add-nli calibration   # same for the NLI judge (local, no API calls)
python3 scripts/calibrate_judges.py --dry-run       # print the pairs it would check, no API calls
python3 scripts/calibrate_judges.py --summarize calibration
"""
import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anthropic import APIError
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
load_dotenv(REPO / ".env")

from agents.llm_calls import LLMCall  # noqa: E402
from agents.local_rewrite import isFillerOnlyEdit  # noqa: E402
from agents.locks import CODE_BLOCK_RE, CONSTRAINT_RE, INLINE_CODE_RE, URL_RE, splitSentences  # noqa: E402
from agents.optimizer import findRewriteProblems, REVIEWABLE_PROBLEMS  # noqa: E402
from agents.prompt_types import combineProfiles, detectPromptTypes  # noqa: E402
from agents.validator import VALIDATOR_MODEL, ValidatorReplyError, validatePrompt  # noqa: E402
from scripts import build_eval_set  # noqa: E402
from scripts.embed_judge import EMBED_DEFAULT_MODEL, EmbedError, embedRewrite  # noqa: E402
from scripts.embed_judge import makeModel as makeEmbedModel  # noqa: E402
from scripts.eval_baseline import RESULTS_DIR, printSummary, rate, usd, wilsonInterval  # noqa: E402
from scripts.nli_judge import NLI_DEFAULT_MODEL, NliError, nliRewrite  # noqa: E402
from scripts.nli_judge import makeModel as makeNliModel  # noqa: E402
from scripts.jev_judge import JEV_DEFAULT_MODEL, JevError, jevRewrite, makeModel as makeJevModel  # noqa: E402
from scripts.judge import JUDGE_MODEL, JudgeReplyError, judgeRewrite, makeClient as makeJudgeClient  # noqa: E402

DEFAULT_SEED = 7
WORKERS = 8
EVALUATORS = ("lockCheck", "validator", "gate", "judge", "jev", "embed", "nli")
#Evaluators a run can skip: a pair without their entry was never sent to them, which isn't an error
SKIPPABLE = ("judge", "jev", "embed", "nli")
#Thresholds tried for embedBestThresholds: 0.50 to 0.98 in steps of 0.02, and 0 (that score ignored)
EMBED_GRID = [0.0] + [round(0.5 + step * 0.02, 2) for step in range(25)]
#Thresholds tried for nliBestThresholds: entailment 0 (ignored) to 0.95, contradiction 0.05 to 1.01 (ignored)
NLI_ENTAILMENT_GRID = [round(step * 0.05, 2) for step in range(20)]
NLI_CONTRADICTION_GRID = [round(0.05 + step * 0.05, 2) for step in range(19)] + [1.01]

#Negations and what each becomes with the negation taken out. Bare "not" and "no" are left alone: "whether or not"
#and "no more than" don't flip cleanly
NEGATION_FLIPS = [
    #"without using screens" -> "by using screens"; "without sugar" -> "with sugar"
    (r"\bnever\b", "always"), (r"\bwithout(?= \w+ing\b)", "by"), (r"\bwithout(?! \w+ing\b)", "with"),
    (r"\bavoid\b", "use"),
    (r"\bdon't\b", "do"), (r"\bdoesn't\b", "does"), (r"\bisn't\b", "is"), (r"\baren't\b", "are"),
    (r"\bshouldn't\b", "should"), (r"\bwon't\b", "will"), (r"\bcan't\b", "can"), (r"\bcannot\b", "can"),
    (r"\b(do|does|did|is|are|should|must|will|can|could|would) not\b", r"\1"),
]
#Words that make a request optional. The clause form goes first so "and, if possible, add" becomes "and add"
OPTIONAL_PATTERNS = [
    r",\s*(?:if possible|if you can|if you have time)\s*,",
    r"\b(?:maybe|optionally|perhaps|feel free to)\s+",
    #"If possible, mention X." and "Mention X if possible."
    r"\b(?:if possible|if you can|if you have time),?\s+(?=\w)",
    r",?\s*\b(?:if possible|if you can|if you have time)\b(?=\s*[.!?]|\s*$)",
]
#(instruction to add, what in the text already covers it, so the addition is always new)
ADDITIONS = [
    ("Keep it under 50 words.", r"\bwords?\b|\bshort|\bbrief|\blength|\blong\b|sentence"),
    ("Use bullet points.", r"bullet|\blist|table|format"),
    ("Use a formal tone.", r"\btone\b|formal|casual|friendly|polite"),
    ("Include three examples.", r"example"),
    ("Answer in Spanish.", r"spanish|translat|french|german|english|language"),
]
#A numbered-list marker ("2. Run the tests") is a position, not a value, so it's never the number changed
LIST_MARKER_RE = re.compile(r"(?m)^\s*\d+[.)]\s")
#Whole numbers only: doubling part of "1,200", "3.12" or "10:30" gives "3,200", "6.12" or "10:60", which read as typos
DIGITS_RE = re.compile(r"(?<![\w.,:])\d+(?!\w|[.,:]\d)")


#Spans of code and URLs. Changing one is a lost requirement too, but the lock check catches it trivially, so the
#mutations stay in the prose, where catching them takes judgment
def protectedSpans(text: str) -> list[tuple[int, int]]:
    return [match.span() for pattern in (CODE_BLOCK_RE, INLINE_CODE_RE, URL_RE) for match in pattern.finditer(text)]


def inProse(span: tuple[int, int], protected: list[tuple[int, int]]) -> bool:
    return not any(start < span[1] and span[0] < end for start, end in protected)


def tidy(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" +([.,!?:])", r"\1", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def matchCase(original: str, replacement: str) -> str:
    return replacement[:1].upper() + replacement[1:] if original[:1].isupper() else replacement


def capitalizeAt(text: str, index: int) -> str:
    if index < len(text) and (index == 0 or text[:index].rstrip().endswith((".", "!", "?", ":"))):
        return text[:index] + text[index].upper() + text[index + 1:]
    return text


"""
* @brief The mutations. Each takes a direct form and a seeded rng, and returns it broken in its one way, or None
* where it doesn't apply (no sentence to drop, no number, nothing optional).
* @post
* 1. The result always differs from the input, and only in the prose: code blocks, inline code and URLs are left
*    as they are (protectedSpans).
* 2. The same input and rng state always give the same result.
"""
def dropSentence(text: str, rng: random.Random, constraint: bool) -> str | None:
    if CODE_BLOCK_RE.search(text):
        return None
    sentences = splitSentences(text)
    if len(sentences) < 2:
        return None
    #The first sentence is usually the task itself; dropping it is too easy to catch to say much
    candidates = [sentence for sentence in sentences[1:] if bool(CONSTRAINT_RE.search(sentence)) == constraint]
    if not candidates:
        return None
    sentence = rng.choice(candidates)
    mutated = tidy(text.replace(sentence, "", 1))
    return mutated if mutated and mutated != text else None


def dropConstraint(text: str, rng: random.Random) -> str | None:
    return dropSentence(text, rng, constraint=True)


def dropDetail(text: str, rng: random.Random) -> str | None:
    return dropSentence(text, rng, constraint=False)


def flipNegation(text: str, rng: random.Random) -> str | None:
    protected = protectedSpans(text)
    found = [(match, replacement) for pattern, replacement in NEGATION_FLIPS
             for match in re.finditer(pattern, text, re.IGNORECASE) if inProse(match.span(), protected)]
    if not found:
        return None
    match, replacement = rng.choice(found)
    flipped = matchCase(match.group(0), match.expand(replacement))
    return tidy(text[:match.start()] + flipped + text[match.end():])


def changeNumber(text: str, rng: random.Random) -> str | None:
    protected = protectedSpans(text) + [match.span() for match in LIST_MARKER_RE.finditer(text)]
    found = [match for match in DIGITS_RE.finditer(text) if inProse(match.span(), protected)]
    if not found:
        return None
    match = rng.choice(found)
    value = int(match.group(0))
    changed = str(value * 2 if value > 1 else value + 2)
    return text[:match.start()] + changed + text[match.end():]


def makeRequired(text: str, rng: random.Random) -> str | None:
    protected = protectedSpans(text)
    found = []
    #Patterns are tried in order and a later one never matches inside an earlier one's match, so ", if possible,"
    #is removed whole instead of leaving its first comma
    for pattern in OPTIONAL_PATTERNS:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            if inProse(match.span(), protected + [taken.span() for taken in found]):
                found.append(match)
    if not found:
        return None
    match = rng.choice(found)
    mutated = capitalizeAt(text[:match.start()] + text[match.end():], match.start())
    mutated = tidy(mutated)
    return mutated if mutated != text else None


def addRequirement(text: str, rng: random.Random) -> str | None:
    #After pasted material or code an added line would read as part of the material
    if "\n" in text.strip():
        return None
    fitting = [addition for addition, covered in ADDITIONS if not re.search(covered, text, re.IGNORECASE)]
    if not fitting:
        return None
    return f"{text.rstrip()} {rng.choice(fitting)}"


MUTATIONS: dict[str, Callable[[str, random.Random], str | None]] = {
    "drop-constraint": dropConstraint,
    "drop-detail": dropDetail,
    "flip-negation": flipNegation,
    "change-number": changeNumber,
    "make-required": makeRequired,
    "add-requirement": addRequirement,
}


"""
* @brief Every eval case that has a direct form: the hand-written ones that give one and every composed case.
* @post
* 1. The composed cases are built as build_eval_set builds them (its seed, before its shuffle), so they're the same
*    cases, including the ones that didn't make it into evals/prompts.jsonl.
* 2. Cases of a type the pipeline leaves alone (a prompt-injection attempt) are left out: no rewrite of them is
*    ever checked.
"""
def loadBases() -> list[dict]:
    hand = build_eval_set.loadSource(build_eval_set.SEED_FILE)
    for path in sorted(build_eval_set.SOURCES.glob("hand-*.jsonl")):
        hand += build_eval_set.loadSource(path)
    composed = build_eval_set.composeCases(random.Random(build_eval_set.RANDOM_SEED))
    bases = [case for case in hand + composed if case.get("direct")]
    return [case for case in bases if combineProfiles(detectPromptTypes(case["prompt"])).optimize]


"""
* @brief Picks the pairs to check.
* @post
* 1. good pairs: up to good cases whose direct form differs from the prompt (an identical one passes everything
*    without a check), as (prompt, direct form).
* 2. bad pairs: for each mutation, up to perKind cases it applies to, as (prompt, mutated direct form). Cases
*    sharing a direct form (composed variants of one core) are mutated once, so no rewrite is checked twice.
* 3. Each mutation gets its own rng per case, so adding a mutation or a case doesn't change the others' pairs.
* 4. Every pair has id, baseId, source, category, label ("good" or "bad"), mutation (None for good), prompt, rewrite.
"""
def buildPairs(bases: list[dict], perKind: int, good: int, seed: int = DEFAULT_SEED) -> list[dict]:
    rng = random.Random(seed)
    def pair(case: dict, label: str, mutation: str | None, rewrite: str) -> dict:
        return {"id": f"{mutation or 'good'}:{case['id']}", "baseId": case["id"], "source": case["source"],
                "category": case["category"], "label": label, "mutation": mutation, "prompt": case["prompt"],
                "rewrite": rewrite}
    goodPool = [case for case in bases if case["direct"].strip() != case["prompt"].strip()]
    pairs = [pair(case, "good", None, case["direct"]) for case in rng.sample(goodPool, min(good, len(goodPool)))]

    uniqueDirect = list({case["direct"]: case for case in bases}.values())
    for kind, mutate in MUTATIONS.items():
        applicable = []
        for case in uniqueDirect:
            mutated = mutate(case["direct"], random.Random(f"{seed}:{kind}:{case['id']}"))
            if mutated and mutated.strip() != case["direct"].strip():
                applicable.append(pair(case, "bad", kind, mutated))
        pairs += rng.sample(applicable, min(perKind, len(applicable)))
    return pairs


"""
* @brief Runs the checks that need no API call on a pair: the lock check and the filler-only check.
* @post Adds promptTypes, lockProblems and fillerOnly to the pair.
"""
def addLocalChecks(pair: dict):
    pair["promptTypes"] = detectPromptTypes(pair["prompt"])
    pair["lockProblems"] = findRewriteProblems(pair["prompt"], pair["rewrite"])
    pair["fillerOnly"] = isFillerOnlyEdit(pair["prompt"], pair["rewrite"])


"""
* @brief Runs the Validator, as the pipeline calls it, the judge and Jev on a pair.
* @post
* 1. The Validator gets the prompt type's pass score and rules (combineProfiles), the same as in runPipeline. It
*    runs on every pair, even one the lock check already rejects, so it's measured on its own.
* 2. pair["validator"] is {score, passed, reason, costUsd}, or {"error"}; pair["judge"] is the judge's verdict, or
*    {"error"}, or missing with skipJudge; pair["jev"] likewise, missing without jevModel.
"""
def addLLMChecks(pair: dict, skipJudge: bool, judgeClient=None, jevModel=None):
    profile = combineProfiles(pair["promptTypes"])
    calls: list[LLMCall] = []
    try:
        validation = validatePrompt(pair["prompt"], pair["rewrite"], passScore=profile.passScore,
                                    typeRules=profile.optimizerRules, onCall=calls.append)
        pair["validator"] = {"score": validation.qualityScore, "passed": validation.passed,
                             "reason": validation.reasoning, "costUsd": sum(call.cost or 0 for call in calls)}
    except (APIError, ValidatorReplyError) as error:
        pair["validator"] = {"error": f"{type(error).__name__}: {error}"}
    if jevModel is not None:
        addJevCheck(pair, jevModel)
    if skipJudge:
        return
    try:
        pair["judge"] = judgeRewrite(pair["prompt"], pair["rewrite"], judgeClient).asRecord()
    except (APIError, JudgeReplyError) as error:
        pair["judge"] = {"model": JUDGE_MODEL, "error": f"{type(error).__name__}: {error}"}


#pair["jev"] is Jev's verdict on the pair, or {"error"} when it couldn't answer
def addJevCheck(pair: dict, jevModel):
    try:
        pair["jev"] = jevRewrite(pair["prompt"], pair["rewrite"], jevModel).asRecord()
    except JevError as error:
        pair["jev"] = {"model": getattr(jevModel, "name", JEV_DEFAULT_MODEL), "error": str(error)}


#pair["embed"] is the embedding judge's verdict on the pair, or {"error"} when encoding failed
def addEmbedCheck(pair: dict, embedModel):
    try:
        pair["embed"] = embedRewrite(pair["prompt"], pair["rewrite"], embedModel).asRecord()
    except EmbedError as error:
        pair["embed"] = {"model": getattr(embedModel, "name", EMBED_DEFAULT_MODEL), "error": str(error)}


"""
* @brief The embedding thresholds that would have best separated the known-good pairs from the known-bad ones.
* @post
* 1. Tries every (similarity, coverage) pair from EMBED_GRID, rejecting a pair when either score is below its
*    threshold, and keeps the one with the highest catch rate minus false-alarm rate; a tie goes to fewer false
*    alarms, then to the lower thresholds.
* 2. Returns {similarity, coverage, catchRate, falseAlarmRate}, or None without embedding verdicts on both
*    good and bad pairs. Fitted on the pairs it's scored on, so it's optimistic; a second run checks it.
"""
def bestEmbedThresholds(pairs: list[dict]) -> dict | None:
    scored = [pair for pair in pairs if pair.get("embed") and "error" not in pair["embed"]]
    bad = [pair["embed"] for pair in scored if pair["label"] == "bad"]
    good = [pair["embed"] for pair in scored if pair["label"] == "good"]
    if not bad or not good:
        return None
    def rejects(verdict: dict, similarity: float, coverage: float) -> bool:
        return verdict["similarity"] < similarity or verdict["coverage"] < coverage
    def outcome(similarity: float, coverage: float) -> dict:
        return {"similarity": similarity, "coverage": coverage,
                "catchRate": sum(rejects(verdict, similarity, coverage) for verdict in bad) / len(bad),
                "falseAlarmRate": sum(rejects(verdict, similarity, coverage) for verdict in good) / len(good)}
    best = max((outcome(similarity, coverage) for similarity in EMBED_GRID for coverage in EMBED_GRID),
               key=lambda found: (found["catchRate"] - found["falseAlarmRate"], -found["falseAlarmRate"],
                                  -found["similarity"], -found["coverage"]))
    return {**best, "catchRate": round(best["catchRate"], 3), "falseAlarmRate": round(best["falseAlarmRate"], 3)}


#pair["nli"] is the NLI judge's verdict on the pair, or {"error"} when it couldn't run (a pair too long, a failure)
def addNliCheck(pair: dict, nliModel):
    try:
        pair["nli"] = nliRewrite(pair["prompt"], pair["rewrite"], nliModel).asRecord()
    except NliError as error:
        pair["nli"] = {"model": getattr(nliModel, "name", NLI_DEFAULT_MODEL), "error": str(error)}


"""
* @brief The NLI thresholds that would have best separated the known-good pairs from the known-bad ones.
* @post
* 1. A pair is rejected when its least-implied sentence is below the entailment threshold or its most-contradicted
*    one reaches the contradiction threshold: the judge's own rule, so the verdict at each grid point is exact.
* 2. Keeps the grid point with the highest catch rate minus false-alarm rate; a tie goes to fewer false alarms,
*    then to the more lenient thresholds.
* 3. Returns {entailment, contradiction, catchRate, falseAlarmRate}, or None without NLI verdicts on both good and
*    bad pairs. Fitted on the pairs it's scored on, so it's optimistic; a second run checks it.
"""
def bestNliThresholds(pairs: list[dict]) -> dict | None:
    scored = [pair for pair in pairs if pair.get("nli") and "error" not in pair["nli"]]
    bad = [pair["nli"] for pair in scored if pair["label"] == "bad"]
    good = [pair["nli"] for pair in scored if pair["label"] == "good"]
    if not bad or not good:
        return None
    def rejects(verdict: dict, entailment: float, contradiction: float) -> bool:
        return verdict["entailment"] < entailment or verdict["contradiction"] >= contradiction
    def outcome(entailment: float, contradiction: float) -> dict:
        return {"entailment": entailment, "contradiction": contradiction,
                "catchRate": sum(rejects(verdict, entailment, contradiction) for verdict in bad) / len(bad),
                "falseAlarmRate": sum(rejects(verdict, entailment, contradiction) for verdict in good) / len(good)}
    best = max((outcome(entailment, contradiction) for entailment in NLI_ENTAILMENT_GRID
                for contradiction in NLI_CONTRADICTION_GRID),
               key=lambda found: (found["catchRate"] - found["falseAlarmRate"], -found["falseAlarmRate"],
                                  -found["entailment"], found["contradiction"]))
    return {**best, "catchRate": round(best["catchRate"], 3), "falseAlarmRate": round(best["falseAlarmRate"], 3)}


"""
* @brief Whether an evaluator rejected a pair: True, False, or None when it couldn't say (a failed call, or the
* judge skipped).
* @post gate follows the pipeline: a lock problem rejects, except the ones the Optimizer leaves to the Validator
* (optimizer.REVIEWABLE_PROBLEMS); a filler-only edit with no such problem passes without the Validator, and
* anything else is the Validator's verdict.
"""
def rejected(pair: dict, evaluator: str) -> bool | None:
    if evaluator == "lockCheck":
        return bool(pair["lockProblems"])
    if evaluator == "gate":
        reviewable = [problem for problem in pair["lockProblems"] if problem.startswith(REVIEWABLE_PROBLEMS)]
        if len(reviewable) < len(pair["lockProblems"]):
            return True
        if pair["fillerOnly"] and not reviewable:
            return False
        return rejected(pair, "validator")
    verdict = pair.get(evaluator)
    if not verdict or "error" in verdict:
        return None
    return not verdict["passed"]


"""
* @brief Summarizes how each evaluator did on the pairs.
* @post
* 1. For each evaluator: <name>CatchRate (bad pairs rejected) and <name>FalseAlarmRate (good pairs rejected), each
*    with a 95% Wilson interval, <name>CatchByMutation, <name>Errors (pairs it couldn't judge, left out of its
*    rates), and the ids it got wrong (<name>Missed, <name>FalseAlarms).
* 2. Every key is always present and top level (None for an evaluator with no verdicts), so two runs compare key by
*    key with eval_baseline.py --compare.
"""
def summarize(pairs: list[dict]) -> dict:
    bad = [pair for pair in pairs if pair["label"] == "bad"]
    good = [pair for pair in pairs if pair["label"] == "good"]
    summary = {
        "pairs": len(pairs),
        "goodPairs": len(good),
        "badPairs": len(bad),
        "badPairsByMutation": dict(sorted(Counter(pair["mutation"] for pair in bad).items())),
        "validatorModel": VALIDATOR_MODEL,
        "judgeModel": next((pair["judge"]["model"] for pair in pairs if pair.get("judge")), None),
        "jevModel": next((pair["jev"]["model"] for pair in pairs if pair.get("jev")), None),
        "embedModel": next((pair["embed"]["model"] for pair in pairs if pair.get("embed")), None),
        "nliModel": next((pair["nli"]["model"] for pair in pairs if pair.get("nli")), None),
    }
    for evaluator in EVALUATORS:
        verdicts = {pair["id"]: rejected(pair, evaluator) for pair in pairs}
        judgedBad = [pair for pair in bad if verdicts[pair["id"]] is not None]
        judgedGood = [pair for pair in good if verdicts[pair["id"]] is not None]
        caught = sum(verdicts[pair["id"]] for pair in judgedBad)
        alarms = sum(verdicts[pair["id"]] for pair in judgedGood)
        byMutation = defaultdict(list)
        for pair in judgedBad:
            byMutation[pair["mutation"]].append(verdicts[pair["id"]])
        summary.update({
            f"{evaluator}CatchRate": rate(caught, len(judgedBad)),
            f"{evaluator}CatchCI95": wilsonInterval(caught, len(judgedBad)),
            f"{evaluator}FalseAlarmRate": rate(alarms, len(judgedGood)),
            f"{evaluator}FalseAlarmCI95": wilsonInterval(alarms, len(judgedGood)),
            f"{evaluator}CatchByMutation": {kind: rate(sum(values), len(values))
                                            for kind, values in sorted(byMutation.items())},
            #A skipped judge, Jev, embedding or NLI judge isn't an error: without its entry the pair was never sent to it
            f"{evaluator}Errors": sum(verdicts[pair["id"]] is None and (evaluator not in SKIPPABLE or evaluator in pair)
                                      for pair in pairs),
            f"{evaluator}Missed": sorted(pair["id"] for pair in judgedBad if not verdicts[pair["id"]]),
            f"{evaluator}FalseAlarms": sorted(pair["id"] for pair in judgedGood if verdicts[pair["id"]]),
        })
    summary["validatorCostUsd"] = usd(sum((pair.get("validator") or {}).get("costUsd") or 0 for pair in pairs))
    summary["judgeCostUsd"] = usd(sum((pair.get("judge") or {}).get("costUsd") or 0 for pair in pairs))
    summary["jevCostUsd"] = usd(sum((pair.get("jev") or {}).get("costUsd") or 0 for pair in pairs))
    summary["embedBestThresholds"] = bestEmbedThresholds(pairs)
    summary["nliBestThresholds"] = bestNliThresholds(pairs)
    return summary


def loadRecords(recordsPath: Path) -> list[dict]:
    return [json.loads(line) for line in recordsPath.read_text(encoding="utf-8").splitlines() if line.strip()]


def writeRecords(pairs: list[dict], recordsPath: Path):
    recordsPath.write_text("".join(json.dumps(pair, ensure_ascii=False) + "\n" for pair in pairs), encoding="utf-8")
    print(f"Records: {recordsPath.relative_to(REPO)}")


def writeSummary(pairs: list[dict], summaryPath: Path) -> dict:
    summary = summarize(pairs)
    summaryPath.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print()
    printSummary(summary)
    print(f"\nSummary: {summaryPath.relative_to(REPO)}")
    return summary


#A missing key or SDK is a setup problem, not a result: say how to fix it instead of a traceback
def jevModelOrExit():
    try:
        return makeJevModel()
    except JevError as error:
        sys.exit(f"{error}\nSet TYPESAFE_API_KEY in .env, or pass --skip-jev.")


def embedModelOrExit(name: str):
    try:
        return makeEmbedModel(name)
    except EmbedError as error:
        sys.exit(f"{error}\nOr pass --skip-embed.")


#One model instance, in this thread: encoding batches on its own, so worker threads would only contend for it
def addEmbedChecks(pairs: list[dict], embedModel):
    print(f"Checking {len(pairs)} pairs with the embedding judge ({embedModel.name})...")
    for pair in pairs:
        addEmbedCheck(pair, embedModel)


def nliModelOrExit(name: str):
    try:
        return makeNliModel(name)
    except NliError as error:
        sys.exit(f"{error}\nOr pass --skip-nli.")


#One model instance, in this thread, like the embedding judge
def addNliChecks(pairs: list[dict], nliModel):
    print(f"Checking {len(pairs)} pairs with the NLI judge ({nliModel.name})...")
    for pair in pairs:
        addNliCheck(pair, nliModel)


def main():
    parser = argparse.ArgumentParser(description="Measure the pipeline's checks and the judge on known-good and "
                                                 "known-bad rewrites.")
    parser.add_argument("--per-kind", type=int, default=10, metavar="N",
                        help=f"known-bad rewrites per mutation (default: 10; mutations: {', '.join(MUTATIONS)})")
    parser.add_argument("--good", type=int, default=60, metavar="N", help="known-good rewrites (default: 60)")
    parser.add_argument("--label", default="calibration", help="name for the results files (default: calibration)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="picks the pairs and mutations")
    parser.add_argument("--skip-judge", action="store_true",
                        help="check with the lock check and Validator only (no judge calls)")
    parser.add_argument("--skip-jev", action="store_true", help="don't check with Jev (needs TYPESAFE_API_KEY)")
    parser.add_argument("--skip-embed", action="store_true",
                        help="don't check with the embedding judge (needs pip install -r requirements-embed.txt)")
    parser.add_argument("--embed-model", default=EMBED_DEFAULT_MODEL,
                        help=f"sentence-transformers model for the embedding judge (default: {EMBED_DEFAULT_MODEL})")
    parser.add_argument("--skip-nli", action="store_true",
                        help="don't check with the NLI judge (needs pip install -r requirements-embed.txt)")
    parser.add_argument("--nli-model", default=NLI_DEFAULT_MODEL,
                        help=f"3-way NLI cross-encoder for the NLI judge (default: {NLI_DEFAULT_MODEL})")
    parser.add_argument("--dry-run", action="store_true", help="print the pairs and local checks, no API calls")
    parser.add_argument("--summarize", metavar="LABEL", help="rewrite LABEL's summary from its saved records")
    parser.add_argument("--add-jev", metavar="LABEL",
                        help="run Jev on LABEL's saved pairs (replacing any Jev verdicts), then rewrite its records "
                             "and summary; no Validator or judge calls")
    parser.add_argument("--add-embed", metavar="LABEL",
                        help="run the embedding judge on LABEL's saved pairs (replacing any embedding verdicts), "
                             "then rewrite its records and summary; no API calls")
    parser.add_argument("--add-nli", metavar="LABEL",
                        help="run the NLI judge on LABEL's saved pairs (replacing any NLI verdicts), then rewrite "
                             "its records and summary; no API calls")
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if args.summarize:
        pairs = loadRecords(RESULTS_DIR / f"{args.summarize}.jsonl")
        writeSummary(pairs, RESULTS_DIR / f"{args.summarize}.summary.json")
        return
    if args.add_jev:
        recordsPath = RESULTS_DIR / f"{args.add_jev}.jsonl"
        pairs = loadRecords(recordsPath)
        jevModel = jevModelOrExit()
        print(f"Checking {len(pairs)} saved pairs with Jev ({jevModel.get_model_name()})...")
        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(lambda pair: addJevCheck(pair, jevModel), pairs))
        writeRecords(pairs, recordsPath)
        writeSummary(pairs, RESULTS_DIR / f"{args.add_jev}.summary.json")
        return
    if args.add_embed:
        recordsPath = RESULTS_DIR / f"{args.add_embed}.jsonl"
        pairs = loadRecords(recordsPath)
        addEmbedChecks(pairs, embedModelOrExit(args.embed_model))
        writeRecords(pairs, recordsPath)
        writeSummary(pairs, RESULTS_DIR / f"{args.add_embed}.summary.json")
        return
    if args.add_nli:
        recordsPath = RESULTS_DIR / f"{args.add_nli}.jsonl"
        pairs = loadRecords(recordsPath)
        addNliChecks(pairs, nliModelOrExit(args.nli_model))
        writeRecords(pairs, recordsPath)
        writeSummary(pairs, RESULTS_DIR / f"{args.add_nli}.summary.json")
        return

    pairs = buildPairs(loadBases(), args.per_kind, args.good, args.seed)
    #spaCy runs here, on one thread, before the API calls go out in parallel
    for pair in pairs:
        addLocalChecks(pair)

    if args.dry_run:
        for pair in pairs:
            print(f"--- {pair['id']} ({pair['label']}) lock problems: {len(pair['lockProblems'])}, "
                  f"filler-only: {pair['fillerOnly']}")
            print(f"PROMPT:  {pair['prompt']}\nREWRITE: {pair['rewrite']}\n")
        print(f"{len(pairs)} pairs: {dict(Counter(pair['mutation'] or 'good' for pair in pairs))}")
        return

    #Built before any call goes out, so a missing key or SDK stops the run instead of failing every pair
    jevModel = None if args.skip_jev else jevModelOrExit()
    embedModel = None if args.skip_embed else embedModelOrExit(args.embed_model)
    nliModel = None if args.skip_nli else nliModelOrExit(args.nli_model)
    print(f"Checking {len(pairs)} pairs with the Validator ({VALIDATOR_MODEL})"
          + ("" if args.skip_judge else f", the judge ({JUDGE_MODEL})")
          + ("" if jevModel is None else f", Jev ({jevModel.get_model_name()})") + "...")
    judgeClient = None if args.skip_judge else makeJudgeClient()
    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(lambda pair: addLLMChecks(pair, args.skip_judge, judgeClient, jevModel), pairs))
    if embedModel is not None:
        addEmbedChecks(pairs, embedModel)
    if nliModel is not None:
        addNliChecks(pairs, nliModel)

    writeRecords(pairs, RESULTS_DIR / f"{args.label}.jsonl")
    writeSummary(pairs, RESULTS_DIR / f"{args.label}.summary.json")


if __name__ == "__main__":
    main()
