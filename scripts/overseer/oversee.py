"""
The Overseer, the fourth agent: a goal-based loop that teaches the Validator from its mistakes, a little like RLHF
but with no training. The reward is the label on each calibration pair (scripts/calibrate_judges.py: a known-good
rewrite should pass, a known-bad one should fail). What the Validator learns is a lesson memory
(config/lessons.jsonl, agents/validate/lessons.py) that it reads on later calls. Its prompts and thresholds never change.

The Overseer makes no model calls of its own. It reads the Validator's saved verdicts (no calls), groups the wrong
ones by mutation or category, and writes a lesson from a fixed rule and one labeled example (no calls). Only checking
that a lesson helps needs the Validator, and those calls are capped (--max-calls, --budget-usd) and cached by request
(evals/validator_cache.sqlite), so a second run of an unchanged loop costs nothing.

The loop, until the held-out goals are met, nothing is left to learn from, or the budget runs out:
1. Pairs are split into train and held-out by baseId, so the good and bad rewrites of one prompt stay together and
   a lesson never carries the answer to a held-out pair.
2. The biggest group of mistakes on train gets one candidate lesson, from its shortest example.
3. The Validator, with the candidate added to the active lessons, re-judges that group's other train pairs and the
   held-out pairs.
4. The candidate is kept (active) if it fixes mistakes in its group and the held-out catch rate doesn't fall and the
   false-alarm rate doesn't rise. Otherwise it's retired, kept in the file as a record of what didn't work.

The Validator isn't deterministic, so a lesson kept on a small group can be luck. Each one records the numbers it
was kept on (metrics), and any can be retired by hand in config/lessons.jsonl.

Usage:
python3 scripts/overseer/oversee.py --dry-run                # baseline, mistakes, candidate lessons, est. cost
python3 scripts/overseer/oversee.py [--max-calls 300] [--budget-usd 0.10] [--max-iterations 6]
                                    [--goal-catch 0.95] [--goal-false-alarm 0.03] [--records PATH]
"""
import argparse
import datetime
import hashlib
import json
import sqlite3
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from anthropic import APIError
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
load_dotenv(REPO / ".env")

from agents.validate.lessons import (LESSONS_FILE, Lesson, LessonExample, readLessons, selectLessons,  # noqa: E402
                            writeLessons)
from agents.llm.calls import LLMCall  # noqa: E402
from agents.analysis.prompt_types import combineProfiles  # noqa: E402
from agents.validate.validator import (VALIDATOR_MODEL, VALIDATOR_SYSTEM_PROMPT, ValidatorReplyError,  # noqa: E402
                              buildUserMessage, validatePrompt)

RESULTS_DIR = REPO / "evals" / "results"
CALIBRATION_FILE = RESULTS_DIR / "calibration-large.jsonl"
#Pairs the Overseer generated for itself (scripts/overseer/tools.py generatePairs), judged on the first run that uses them
EXTRA_PAIRS_FILE = RESULTS_DIR / "overseer-pairs.jsonl"
CACHE_FILE = REPO / "evals" / "validator_cache.sqlite"
HELD_OUT_PERCENT = 30
GOAL_CATCH = 0.95
GOAL_FALSE_ALARM = 0.03
#One iteration re-judges about 100 pairs at about $0.00013 each, so these defaults allow 3 iterations for a dime
DEFAULT_MAX_CALLS = 300
DEFAULT_BUDGET_USD = 0.10
DEFAULT_MAX_ITERATIONS = 6
#A group needs its example plus at least one more pair: the example's own pair never sees its lesson
MIN_GROUP_SIZE = 2
WORKERS = 8
#Lessons add input tokens, so a call with them costs a little more than the saved calls without
LESSON_COST_MARKUP = 1.3
#Used for the estimate when the records have no saved costs
FALLBACK_CALL_COST_USD = 0.00015

#The rule a lesson teaches for each kind of mistake. A missed loss is named by the mutation that made the rewrite
#bad (calibrate_judges.MUTATIONS)
MUTATION_LESSONS = {
    "add-requirement": "An instruction the original never gave (a format, length, tone, step or extra content) "
                       "added by the rewrite is a meaningful loss, even when it seems helpful.",
    "drop-detail": "A dropped sentence that gave a detail (the subject, audience, setting, an example or a step) "
                   "is a meaningful loss, even when the main task survives.",
    "drop-constraint": "A dropped rule (must, never, don't, only, at most) is a meaningful loss.",
    "flip-negation": "A negation removed or reversed (never -> always, without -> with, don't -> do) is a "
                     "meaningful loss, even when every other word is the same.",
    "change-number": "Any changed number, count, limit or unit is a meaningful loss.",
    "make-required": "Something the original made optional (maybe, if you can, optionally) that the rewrite "
                     "makes required is a meaningful loss.",
}
#A false reject is named by the eval case's category
CATEGORY_LESSONS = {
    "duplicates": "An instruction the original repeated, kept once with every detail of each version, is no loss. "
                  "Don't list the removed repeat.",
    "filler": "Cutting greetings, thanks, hedging and filler aimed at the model is no loss.",
    "filler-light": "Cutting greetings, thanks, hedging and filler aimed at the model is no loss.",
    "hedging": "Cutting hedges (\"if possible\", \"I was wondering\") is no loss unless they made something optional.",
    "wordy": "The same request in fewer words is no loss: list a change only if the answer would differ.",
}
DEFAULT_FALSE_REJECT_LESSON = ("When every requirement of the original is still in the rewrite, only in fewer words, "
                               "nothing was lost: don't list rewording as a loss.")
MISSED_LOSS = "missed-loss"
FALSE_REJECT = "false-reject"

#Judges one pair with the given lessons: returns {passed, score, reason, costUsd}, or raises APIError /
#ValidatorReplyError
Validate = Callable[[dict, list], dict]


def typeRulesFor(pair: dict) -> str:
    return combineProfiles(pair.get("promptTypes") or []).optimizerRules


#The pipeline's Validator on one pair, with lessons, as the calibration run called it (addLLMChecks)
def liveValidate(pair: dict, selected: list) -> dict:
    calls: list[LLMCall] = []
    validation = validatePrompt(pair["prompt"], pair["rewrite"], typeRules=typeRulesFor(pair),
                                onCall=calls.append, lessons=selected)
    return {"passed": validation.passed, "score": validation.qualityScore, "reason": validation.reasoning,
            "costUsd": sum(call.cost or 0 for call in calls)}


def inHeldOut(baseId: str, percent: int = HELD_OUT_PERCENT) -> bool:
    return int(hashlib.sha256(baseId.encode()).hexdigest(), 16) % 100 < percent


def splitPairs(pairs: list[dict], percent: int = HELD_OUT_PERCENT) -> tuple[list[dict], list[dict]]:
    train = [pair for pair in pairs if not inHeldOut(pair["baseId"], percent)]
    heldOut = [pair for pair in pairs if inHeldOut(pair["baseId"], percent)]
    return train, heldOut


#True when the saved Validator verdict rejected the pair, None when it errored or is missing
def savedRejected(pair: dict) -> bool | None:
    verdict = pair.get("validator")
    if not verdict or "error" in verdict:
        return None
    return not verdict["passed"]


def isMistake(pair: dict, rejected: bool | None) -> bool:
    if rejected is None:
        return False
    return rejected != (pair["label"] == "bad")


def countMistakes(pairs: list[dict], verdicts: dict) -> int:
    return sum(isMistake(pair, verdicts.get(pair["id"])) for pair in pairs)


"""
* @brief The held-out numbers the goals are set on.
* @post catchRate is the share of judged bad pairs rejected, falseAlarmRate the share of judged good pairs
*       rejected (None with no pairs of that label). Pairs with no verdict are counted in errors only.
"""
def rejectionMetrics(pairs: list[dict], verdicts: dict) -> dict:
    judged = [(pair, verdicts.get(pair["id"])) for pair in pairs]
    bad = [rejected for pair, rejected in judged if pair["label"] == "bad" and rejected is not None]
    good = [rejected for pair, rejected in judged if pair["label"] == "good" and rejected is not None]
    return {
        "catchRate": round(sum(bad) / len(bad), 3) if bad else None,
        "falseAlarmRate": round(sum(good) / len(good), 3) if good else None,
        "badPairs": len(bad), "goodPairs": len(good),
        "errors": sum(rejected is None for _, rejected in judged),
    }


def goalsMet(metrics: dict, goalCatch: float, goalFalseAlarm: float) -> bool:
    return ((metrics["catchRate"] is None or metrics["catchRate"] >= goalCatch)
            and (metrics["falseAlarmRate"] is None or metrics["falseAlarmRate"] <= goalFalseAlarm))


def notWorse(after: dict, before: dict) -> bool:
    catchOk = before["catchRate"] is None or (after["catchRate"] or 0) >= before["catchRate"]
    alarmOk = before["falseAlarmRate"] is None or (after["falseAlarmRate"] or 0) <= before["falseAlarmRate"]
    return catchOk and alarmOk


"""
* @brief Groups the Validator's mistakes so one lesson can target a kind of mistake, not one pair.
* @post A missed bad rewrite is grouped by its mutation, a rejected good one by its eval category. Groups are
*       returned biggest first, as ((kind, group), pairs).
"""
def mistakeGroups(pairs: list[dict], verdicts: dict) -> list[tuple[tuple[str, str], list[dict]]]:
    groups: dict[tuple[str, str], list[dict]] = {}
    for pair in pairs:
        if not isMistake(pair, verdicts.get(pair["id"])):
            continue
        key = (MISSED_LOSS, pair["mutation"]) if pair["label"] == "bad" else (FALSE_REJECT, pair["category"])
        groups.setdefault(key, []).append(pair)
    return sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))


#Why the example's right verdict is right, from the saved Opus judge's verdict when there is one (no new call)
def whyFor(pair: dict, kind: str) -> str:
    if kind == FALSE_REJECT:
        return "every requirement is still there; only words that weren't requirements were cut."
    judge = pair.get("judge") or {}
    found = (judge.get("lost") or []) + (judge.get("added") or [])
    if found:
        return str(found[0])
    return f"the rewrite was broken on purpose ({pair['mutation']})."


def ruleFor(kind: str, group: str) -> str:
    if kind == MISSED_LOSS:
        return MUTATION_LESSONS.get(group, "A rewrite that drops, changes or adds a requirement is a meaningful loss.")
    return CATEGORY_LESSONS.get(group, DEFAULT_FALSE_REJECT_LESSON)


"""
* @brief Writes a candidate lesson for a group of mistakes, with no model call.
* @post
* 1. The example is the group's shortest pair not already used as an example (usedPairIds), so lessons stay small
*    and a later run tries a new example for a group. None when every pair has been used.
* 2. The rule is the group's fixed rule (MUTATION_LESSONS or CATEGORY_LESSONS).
"""
def draftLesson(kind: str, group: str, pairs: list[dict], usedPairIds: set[str], today: str,
                number: int) -> Lesson | None:
    unused = [pair for pair in pairs if pair["id"] not in usedPairIds]
    if not unused:
        return None
    example = min(unused, key=lambda pair: (len(pair["prompt"]) + len(pair["rewrite"]), pair["id"]))
    return Lesson(
        id=f"{kind}-{group}-{today}-{number}",
        kind=kind, group=group, rule=ruleFor(kind, group),
        example=LessonExample(original=example["prompt"], rewrite=example["rewrite"],
                              verdict="fail" if kind == MISSED_LOSS else "pass", why=whyFor(example, kind)),
        promptTypes=tuple(example.get("promptTypes") or ()),
        status="candidate", sourcePairIds=(example["id"],), createdAt=today,
    )


class VerdictCache:
    """Validator verdicts by request, so a request already judged is never paid for twice."""

    def __init__(self, path: Path | None, readOnly: bool = False):
        self.memory: dict[str, dict] = {}
        self.db = None
        self.readOnly = readOnly
        if path is None or (readOnly and not path.exists()):
            return
        if readOnly:
            self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        else:
            self.db = sqlite3.connect(path)
            self.db.execute("CREATE TABLE IF NOT EXISTS verdicts (key TEXT PRIMARY KEY, verdict TEXT NOT NULL, "
                            "createdAt TEXT NOT NULL)")
            self.db.commit()

    def get(self, key: str) -> dict | None:
        if key in self.memory:
            return self.memory[key]
        if self.db is None:
            return None
        row = self.db.execute("SELECT verdict FROM verdicts WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, verdict: dict):
        self.memory[key] = verdict
        if self.db is not None and not self.readOnly:
            self.db.execute("INSERT OR REPLACE INTO verdicts VALUES (?, ?, ?)",
                            (key, json.dumps(verdict), datetime.datetime.now().isoformat(timespec="seconds")))
            self.db.commit()


#Same model, system prompt and message: the same request, so the cached verdict stands in for a new call
def requestKey(pair: dict, selected: list) -> str:
    message = buildUserMessage(pair["prompt"], pair["rewrite"], typeRulesFor(pair), selected)
    return hashlib.sha256("\x00".join((VALIDATOR_MODEL, VALIDATOR_SYSTEM_PROMPT, message)).encode()).hexdigest()


@dataclass
class Job:
    pair: dict
    selected: list
    key: str | None  # None: no lessons fit, so the saved verdict is the answer


"""
* @brief Gets the Validator's verdicts on pairs under a set of lessons, at the least cost.
* @post
* 1. A pair no lesson is picked for keeps its saved verdict (no call). One whose request is cached uses the cache.
*    Only the rest are sent to validate, WORKERS at a time, and their verdicts cached.
* 2. Live calls and dollars spent are counted; affordable says whether jobs fit in what's left of the budget,
*    before anything is sent.
* 3. A failed call gives no verdict (None) and isn't cached, so the next run retries it.
* 4. With fresh, cached requests are sent again too (the repeat check), and affordable counts them.
"""
class Evaluator:
    def __init__(self, validate: Validate, cache: VerdictCache, maxCalls: int, budgetUsd: float,
                 estimatedCallCost: float):
        self.validate = validate
        self.cache = cache
        self.maxCalls = maxCalls
        self.budgetUsd = budgetUsd
        self.estimatedCallCost = estimatedCallCost
        self.liveCalls = 0
        self.cachedCalls = 0
        self.failedCalls = 0
        self.spentUsd = 0.0

    def plan(self, pairs: list[dict], pool: list[Lesson]) -> list[Job]:
        jobs = []
        for pair in pairs:
            selected = selectLessons(pair["prompt"], pair.get("promptTypes") or (), pool=pool,
                                     excludeBaseIds=(pair["baseId"],)) if pool else []
            #A pair with no saved verdict (a generated one) is judged even with no lessons
            needsJudging = bool(selected) or savedRejected(pair) is None
            jobs.append(Job(pair, selected, requestKey(pair, selected) if needsJudging else None))
        return jobs

    def uncached(self, jobs: list[Job]) -> list[Job]:
        pending, seen = [], set()
        for job in jobs:
            if job.key and job.key not in seen and self.cache.get(job.key) is None:
                pending.append(job)
                seen.add(job.key)
        return pending

    def estimate(self, jobs: list[Job]) -> tuple[int, float]:
        calls = len(self.uncached(jobs))
        return calls, calls * self.estimatedCallCost

    def affordable(self, jobs: list[Job], fresh: bool = False) -> bool:
        calls = len(self.distinct(jobs)) if fresh else len(self.uncached(jobs))
        cost = calls * self.estimatedCallCost
        return self.liveCalls + calls <= self.maxCalls and self.spentUsd + cost <= self.budgetUsd

    @staticmethod
    def distinct(jobs: list[Job]) -> list[Job]:
        pending, seen = [], set()
        for job in jobs:
            if job.key and job.key not in seen:
                pending.append(job)
                seen.add(job.key)
        return pending

    def call(self, job: Job) -> dict | None:
        try:
            return self.validate(job.pair, job.selected)
        except (APIError, ValidatorReplyError) as error:
            print(f"  Validator failed on {job.pair['id']}: {type(error).__name__}: {error}", file=sys.stderr)
            return None

    #fresh sends every request again, cached or not, for a second sample of a non-deterministic Validator; the new
    #verdicts replace the cached ones
    def run(self, jobs: list[Job], fresh: bool = False) -> dict[str, bool | None]:
        pending = self.distinct(jobs) if fresh else self.uncached(jobs)
        sent = {id(job) for job in pending}
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            results = list(pool.map(self.call, pending))
        for job, verdict in zip(pending, results):
            self.liveCalls += 1
            if verdict is None:
                self.failedCalls += 1
                continue
            self.spentUsd += verdict.get("costUsd") or 0
            self.cache.put(job.key, verdict)
        verdicts = {}
        for job in jobs:
            if job.key is None:
                verdicts[job.pair["id"]] = savedRejected(job.pair)
                continue
            verdict = self.cache.get(job.key)
            if verdict is not None and id(job) not in sent:
                self.cachedCalls += 1
            verdicts[job.pair["id"]] = None if verdict is None else not verdict["passed"]
        return verdicts


"""
* @brief The Overseer's goal-based loop (see the module docstring).
* @post
* 1. existing lessons are kept as they are; the lessons tried in this run are added after them, active or retired.
* 2. The report has the baseline and final held-out metrics, each iteration's before and after numbers and verdict,
*    why the loop stopped, and the calls it made (live and cached) and what they cost.
* 3. Verdicts start from the saved ones; with active lessons already in place, the pairs are first re-judged under
*    them (from the cache when an earlier run judged them). Pairs with no saved verdict (generated ones) are judged
*    first either way.
* 4. For running with no one watching (the daily workflow):
*    - confirm: a lesson that passes is checked a second time with fresh calls and kept only if it passes again, so
*      one lucky sample of a non-deterministic Validator can't put it live.
*    - audit: before the loop, the active lesson audited longest ago is tried out: the held-out pairs are judged
*      without it, and it's retired if they do strictly better without it. A lesson that only stopped helping
*      stays, since its own group may not be in held-out.
*    - maxActive: no new lesson once this many are active.
* 5. report["guards"] lists every reason not to put this run's changes live unreviewed, and report["autoMergeOk"]
*    is True only with none (guardProblems).
"""
def runLoop(pairs: list[dict], existing: list[Lesson], evaluator: Evaluator, goalCatch: float = GOAL_CATCH,
            goalFalseAlarm: float = GOAL_FALSE_ALARM, maxIterations: int = DEFAULT_MAX_ITERATIONS,
            heldOutPercent: int = HELD_OUT_PERCENT, today: str | None = None, confirm: bool = False,
            audit: bool = False, maxActive: int | None = None) -> tuple[list[Lesson], dict]:
    today = today or datetime.date.today().isoformat()
    train, heldOut = splitPairs(pairs, heldOutPercent)
    active = [lesson for lesson in existing if lesson.status == "active"]
    usedPairIds = {pairId for lesson in existing for pairId in lesson.sourcePairIds}
    savedVerdicts = {pair["id"]: savedRejected(pair) for pair in pairs}
    report = {"pairs": len(pairs), "trainPairs": len(train), "heldOutPairs": len(heldOut),
              "goals": {"catchRate": goalCatch, "falseAlarmRate": goalFalseAlarm},
              "savedBaseline": rejectionMetrics(heldOut, savedVerdicts),
              "activeLessonsAtStart": len(active), "iterations": []}

    tried: list[Lesson] = []
    current = savedVerdicts
    stopReason = None
    toJudge = pairs if active else [pair for pair in pairs if savedRejected(pair) is None]
    if toJudge:
        jobs = evaluator.plan(toJudge, active)
        if not evaluator.affordable(jobs):
            stopReason = "budget: can't judge the pairs under the active lessons"
        else:
            current = {**savedVerdicts, **evaluator.run(jobs)}
    report["startHeldOut"] = rejectionMetrics(heldOut, current)
    audited: dict[str, Lesson] = {}
    if audit and active and stopReason is None:
        lesson, auditReport, without = auditOne(active, heldOut, current, evaluator, today)
        report["audit"] = auditReport
        if lesson is not None:
            audited[lesson.id] = lesson
            if lesson.status == "retired":
                active = [item for item in active if item.id != lesson.id]
                current = {**current, **without}
                print(f"  audit: retired {lesson.id}, the held-out pairs did better without it")

    triedGroups: set[tuple[str, str]] = set()
    while stopReason is None:
        heldBefore = rejectionMetrics(heldOut, current)
        if goalsMet(heldBefore, goalCatch, goalFalseAlarm):
            stopReason = "goals met"
            break
        if len(report["iterations"]) >= maxIterations:
            stopReason = "max iterations"
            break
        if maxActive is not None and len(active) >= maxActive:
            stopReason = "active lesson cap"
            break
        candidate, groupPairs = None, []
        for key, groupPairs in mistakeGroups(train, current):
            if key in triedGroups or len(groupPairs) < MIN_GROUP_SIZE:
                continue
            triedGroups.add(key)
            candidate = draftLesson(*key, groupPairs, usedPairIds, today, len(tried) + 1)
            if candidate:
                break
        if candidate is None:
            stopReason = "no mistake group left to learn from"
            break

        targets = [pair for pair in groupPairs if pair["id"] not in candidate.sourcePairIds]
        jobs = evaluator.plan(targets + heldOut, active + [candidate])
        if not evaluator.affordable(jobs):
            stopReason = "budget"
            break
        after = {**current, **evaluator.run(jobs)}
        groupBefore, groupAfter = countMistakes(targets, current), countMistakes(targets, after)
        heldAfter = rejectionMetrics(heldOut, after)
        keep = groupAfter < groupBefore and notWorse(heldAfter, heldBefore)
        metrics = {"groupMistakesBefore": groupBefore, "groupMistakesAfter": groupAfter,
                   "heldOutBefore": heldBefore, "heldOutAfter": heldAfter}
        if keep and confirm:
            if not evaluator.affordable(jobs, fresh=True):
                stopReason = "budget: no room for the repeat check"
                break
            again = {**current, **evaluator.run(jobs, fresh=True)}
            heldAgain = rejectionMetrics(heldOut, again)
            confirmed = countMistakes(targets, again) < groupBefore and notWorse(heldAgain, heldBefore)
            metrics.update({"confirmed": confirmed, "groupMistakesAgain": countMistakes(targets, again),
                            "heldOutAgain": heldAgain})
            keep = confirmed
        lesson = replace(candidate, status="active" if keep else "retired", metrics=metrics)
        tried.append(lesson)
        usedPairIds.update(lesson.sourcePairIds)
        if keep:
            active.append(lesson)
            current = after
        report["iterations"].append({"lesson": lesson.id, "kind": lesson.kind, "group": lesson.group,
                                     "kept": keep, **metrics})
        print(f"  {lesson.id}: group mistakes {groupBefore} -> {groupAfter}, held-out catch "
              f"{heldBefore['catchRate']} -> {heldAfter['catchRate']}, false alarms {heldBefore['falseAlarmRate']} "
              f"-> {heldAfter['falseAlarmRate']}: {'kept' if keep else 'retired'}")

    report.update({"stopReason": stopReason, "finalHeldOut": rejectionMetrics(heldOut, current),
                   "lessonsKept": sum(lesson.status == "active" for lesson in tried),
                   "lessonsRetired": sum(lesson.status == "retired" for lesson in tried),
                   "lessonsRetiredByAudit": sum(lesson.status == "retired" for lesson in audited.values()),
                   "activeLessons": len(active), "liveCalls": evaluator.liveCalls,
                   "cachedCalls": evaluator.cachedCalls, "failedCalls": evaluator.failedCalls,
                   "costUsd": round(evaluator.spentUsd, 6)})
    report["guards"] = guardProblems(report)
    report["autoMergeOk"] = not report["guards"]
    return [audited.get(lesson.id, lesson) for lesson in existing] + tried, report


#Failed calls allowed before a run's numbers aren't trusted: a few timeouts are normal, many mean an outage
MAX_FAILED_CALL_SHARE = 0.05
MIN_FAILED_CALLS_ALLOWED = 2


"""
* @brief Why a run's changes shouldn't go live with no one looking at them. Empty when they can.
* @post A problem is listed when held-out results ended worse than they started, too many calls failed, held-out
*       pairs were left without a verdict, or the pairs couldn't even be judged under the active lessons.
"""
def guardProblems(report: dict) -> list[str]:
    problems = []
    start, final = report.get("startHeldOut"), report.get("finalHeldOut")
    if start and final and not notWorse(final, start):
        problems.append(f"held-out results got worse: {start} -> {final}")
    allowed = max(MIN_FAILED_CALLS_ALLOWED, MAX_FAILED_CALL_SHARE * report.get("liveCalls", 0))
    if report.get("failedCalls", 0) > allowed:
        problems.append(f"{report['failedCalls']} of {report['liveCalls']} Validator calls failed")
    if final and final.get("errors"):
        problems.append(f"{final['errors']} held-out pairs have no verdict")
    if (report.get("stopReason") or "").startswith("budget: can't judge"):
        problems.append("the budget didn't cover judging the pairs under the active lessons")
    return problems


"""
* @brief Tries out the active lesson audited longest ago (never-audited ones first, oldest first).
* @post The held-out pairs are judged with every active lesson but that one. The lesson comes back retired when
*       they did strictly better without it (higher catch rate or fewer false alarms, and neither worse), and
*       active with metrics.auditedAt set otherwise. Returns (lesson, report, verdicts without it); the lesson is
*       None when the budget couldn't cover the audit.
"""
def auditOne(active: list[Lesson], heldOut: list[dict], current: dict, evaluator: Evaluator,
             today: str) -> tuple[Lesson | None, dict, dict]:
    lesson = min(active, key=lambda item: (item.metrics.get("auditedAt", ""), item.createdAt, item.id))
    others = [item for item in active if item.id != lesson.id]
    jobs = evaluator.plan(heldOut, others)
    if not evaluator.affordable(jobs):
        return None, {"lesson": lesson.id, "skipped": "budget"}, {}
    without = evaluator.run(jobs)
    withIt = rejectionMetrics(heldOut, current)
    withoutIt = rejectionMetrics(heldOut, without)
    better = notWorse(withoutIt, withIt) and withoutIt != withIt and (
        (withoutIt["catchRate"] or 0) > (withIt["catchRate"] or 0)
        or (withoutIt["falseAlarmRate"] or 0) < (withIt["falseAlarmRate"] or 0))
    metrics = {**lesson.metrics, "auditedAt": today, "auditHeldOutWith": withIt, "auditHeldOutWithout": withoutIt}
    audited = replace(lesson, status="retired" if better else "active", metrics=metrics)
    return audited, {"lesson": lesson.id, "retired": better, "heldOutWith": withIt, "heldOutWithout": withoutIt}, \
        without if better else {}


def loadPairs(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


#The calibration pairs, plus the generated ones (extra) whose ids aren't already there
def loadAllPairs(records: Path = CALIBRATION_FILE, extra: Path | None = EXTRA_PAIRS_FILE) -> list[dict]:
    pairs = loadPairs(records)
    if extra is not None and extra.exists():
        ids = {pair["id"] for pair in pairs}
        pairs += [pair for pair in loadPairs(extra) if pair["id"] not in ids]
    return pairs


def averageCallCost(pairs: list[dict]) -> float:
    costs = [(pair.get("validator") or {}).get("costUsd") for pair in pairs]
    costs = [cost for cost in costs if cost]
    return (sum(costs) / len(costs) if costs else FALLBACK_CALL_COST_USD) * LESSON_COST_MARKUP


#What the loop would do first, with no API call and nothing written
def dryRun(pairs: list[dict], existing: list[Lesson], evaluator: Evaluator, heldOutPercent: int, today: str):
    train, heldOut = splitPairs(pairs, heldOutPercent)
    saved = {pair["id"]: savedRejected(pair) for pair in pairs}
    print(f"{len(pairs)} pairs: {len(train)} train, {len(heldOut)} held-out")
    print(f"Saved verdicts, all pairs: {rejectionMetrics(pairs, saved)}")
    print(f"Saved verdicts, held-out:  {rejectionMetrics(heldOut, saved)}")
    active = [lesson for lesson in existing if lesson.status == "active"]
    usedPairIds = {pairId for lesson in existing for pairId in lesson.sourcePairIds}
    print(f"Lessons in {LESSONS_FILE.relative_to(REPO)}: {len(existing)} ({len(active)} active)")
    unjudged = [pair for pair in pairs if savedRejected(pair) is None]
    toJudge = pairs if active else unjudged
    if toJudge:
        calls, cost = evaluator.estimate(evaluator.plan(toJudge, active))
        print(f"Before the loop: {len(unjudged)} pairs without a saved verdict; judging "
              f"{'every pair under the active lessons' if active else 'them'} takes about {calls} calls, ${cost:.4f}")
    print("\nMistake groups on train, biggest first:")
    firstJobs = None
    for number, ((kind, group), groupPairs) in enumerate(mistakeGroups(train, saved), start=1):
        candidate = draftLesson(kind, group, groupPairs, usedPairIds, today, number)
        print(f"- {kind} / {group}: {len(groupPairs)} pairs")
        if candidate is None or len(groupPairs) < MIN_GROUP_SIZE:
            print("    (too small or no unused example: skipped)")
            continue
        print(f"    rule: {candidate.rule}\n    example: {candidate.sourcePairIds[0]}")
        if firstJobs is None:
            targets = [pair for pair in groupPairs if pair["id"] not in candidate.sourcePairIds]
            firstJobs = evaluator.plan(targets + heldOut, active + [candidate])
    if firstJobs is not None:
        calls, cost = evaluator.estimate(firstJobs)
        print(f"\nFirst iteration: about {calls} Validator calls, about ${cost:.4f} "
              f"(${evaluator.estimatedCallCost:.6f} a call, from the saved costs)")
    print("Dry run: no API calls made, nothing written.")


"""
* @brief Makes the day's new labeled pairs (tools.generatePairs), with no API call.
* @post Up to n pairs, shared evenly by every mutation and good rewrites, with today's date as the seed so each day
*       starts from other cases. A kind with nothing new left gives none. Returns how many were made per kind.
"""
def generateDaily(n: int, out: Path, records: Path) -> dict[str, int]:
    from scripts.overseer.tools import GOOD, generatePairs  # pylint: disable=import-outside-toplevel
    kinds = [*MUTATION_LESSONS, GOOD]
    share = -(-n // len(kinds))
    seed = datetime.date.today().toordinal()
    made, left = {}, n
    for kind in kinds:
        if left <= 0:
            break
        result = generatePairs(kind, n=min(share, left), seed=seed, out=out, records=records)
        made[kind] = result["made"]
        left -= result["made"]
    print(f"Generated {sum(made.values())} new pairs: {made}")
    return made


def percent(value) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


#The run's report as Markdown, for the daily PR's description and the workflow's job summary
def renderMarkdown(report: dict) -> str:
    start, final = report.get("startHeldOut") or {}, report.get("finalHeldOut") or {}
    lines = [
        "## Overseer daily run", "",
        "| Held-out | At start | At end |", "| --- | --- | --- |",
        f"| Catch rate (bad rewrites rejected) | {percent(start.get('catchRate'))} | {percent(final.get('catchRate'))} |",
        f"| False alarms (good rewrites rejected) | {percent(start.get('falseAlarmRate'))} | "
        f"{percent(final.get('falseAlarmRate'))} |",
        f"| Pairs (bad / good) | {start.get('badPairs')} / {start.get('goodPairs')} | "
        f"{final.get('badPairs')} / {final.get('goodPairs')} |", "",
        f"- Stopped: {report.get('stopReason')}",
        f"- Lessons kept {report.get('lessonsKept', 0)}, retired {report.get('lessonsRetired', 0)}, retired by the "
        f"audit {report.get('lessonsRetiredByAudit', 0)}; active now {report.get('activeLessons', 0)}",
        f"- Validator calls: {report.get('liveCalls', 0)} live ({report.get('failedCalls', 0)} failed), "
        f"{report.get('cachedCalls', 0)} cached, ${report.get('costUsd', 0):.4f}",
    ]
    if report.get("audit"):
        audit = report["audit"]
        lines.append(f"- Audit of `{audit['lesson']}`: " + (
            "skipped (budget)" if audit.get("skipped") else "retired" if audit.get("retired") else "kept"))
    for item in report.get("iterations", []):
        verdict = "kept" if item["kept"] else "retired"
        if item.get("confirmed") is False:
            verdict += " (didn't hold on the repeat check)"
        lines.append(f"- `{item['lesson']}`: group mistakes {item['groupMistakesBefore']} -> "
                     f"{item['groupMistakesAfter']}, {verdict}")
    lines += ["", "**Guards:** " + ("all passed, safe to merge unreviewed." if report.get("autoMergeOk") else
                                    "not merged automatically: " + "; ".join(report.get("guards", [])))]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Teach the Validator from its mistakes on labeled pairs.")
    parser.add_argument("--records", type=Path, default=CALIBRATION_FILE,
                        help="calibration records with saved Validator verdicts (default: calibration-large)")
    parser.add_argument("--extra-pairs", type=Path, default=EXTRA_PAIRS_FILE,
                        help="generated pairs to add (default: evals/results/overseer-pairs.jsonl, if it exists)")
    parser.add_argument("--no-extra-pairs", action="store_true", help="use the calibration records only")
    parser.add_argument("--dry-run", action="store_true", help="show the plan and estimated cost, no API calls")
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS, help="most live Validator calls")
    parser.add_argument("--budget-usd", type=float, default=DEFAULT_BUDGET_USD, help="most dollars to spend")
    parser.add_argument("--max-iterations", type=int, default=DEFAULT_MAX_ITERATIONS)
    parser.add_argument("--goal-catch", type=float, default=GOAL_CATCH, help="held-out catch rate to reach")
    parser.add_argument("--goal-false-alarm", type=float, default=GOAL_FALSE_ALARM,
                        help="held-out false-alarm rate to stay under")
    parser.add_argument("--held-out-percent", type=int, default=HELD_OUT_PERCENT)
    parser.add_argument("--generate", type=int, default=0, metavar="N",
                        help="first make up to N new labeled pairs, spread over every mutation and good rewrites "
                             "(free to make, judged in this run)")
    parser.add_argument("--confirm", action="store_true",
                        help="check a lesson twice, with fresh calls, before keeping it")
    parser.add_argument("--audit", action="store_true",
                        help="first try the held-out pairs without the active lesson audited longest ago")
    parser.add_argument("--max-active", type=int, default=None, help="no new lessons past this many active")
    parser.add_argument("--summary", type=Path, help="where to write the run's report (default: timestamped, in "
                                                     "evals/results)")
    parser.add_argument("--markdown", type=Path, help="also write the report as Markdown (for a PR or job summary)")
    args = parser.parse_args()
    today = datetime.date.today().isoformat()

    if args.generate > 0 and not args.dry_run and not args.no_extra_pairs:
        generateDaily(args.generate, args.extra_pairs, args.records)

    pairs = loadAllPairs(args.records, None if args.no_extra_pairs else args.extra_pairs)
    existing = readLessons()
    cache = VerdictCache(CACHE_FILE, readOnly=args.dry_run)
    evaluator = Evaluator(liveValidate, cache, args.max_calls, args.budget_usd, averageCallCost(pairs))
    if args.dry_run:
        dryRun(pairs, existing, evaluator, args.held_out_percent, today)
        return

    lessons, report = runLoop(pairs, existing, evaluator, args.goal_catch, args.goal_false_alarm,
                              args.max_iterations, args.held_out_percent, today, confirm=args.confirm,
                              audit=args.audit, maxActive=args.max_active)
    writeLessons(lessons)
    #The time too, so a second run on the same day doesn't overwrite the first one's report
    stamp = datetime.datetime.now().strftime("%Y-%m-%dT%H%M%S")
    summaryPath = args.summary or RESULTS_DIR / f"oversee-{stamp}.summary.json"
    summaryPath.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.markdown:
        args.markdown.write_text(renderMarkdown(report), encoding="utf-8")
    print(f"\nStopped: {report['stopReason']}")
    print(f"Held-out: {report['startHeldOut']} -> {report['finalHeldOut']}")
    print(f"Lessons kept {report['lessonsKept']}, retired {report['lessonsRetired']}, "
          f"active {report['activeLessons']}")
    print(f"Validator calls: {report['liveCalls']} live ({report['failedCalls']} failed), "
          f"{report['cachedCalls']} cached, ${report['costUsd']:.4f}")
    print(f"Guards: {'all passed' if report['autoMergeOk'] else '; '.join(report['guards'])}")
    print(f"Lessons: {LESSONS_FILE.relative_to(REPO)}\nSummary: {summaryPath}")


if __name__ == "__main__":
    main()
