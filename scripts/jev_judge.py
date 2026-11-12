"""
A second independent judge for the evals: DeepEval's JevEval metric, which asks TypeSafe AI's System One model
(Jev) fixed yes/no questions about a rewrite and gets a calibrated probability for each. No LLM writes the verdict,
so the same pair always gets the same answer. Makes real TypeSafe API calls (needs TYPESAFE_API_KEY).

How it differs from the Opus judge (scripts/judge.py):
- the Opus judge lists the original's requirements and checks each one; Jev answers the same questions for every
  pair, one per way a rewrite can go wrong (the calibration's mutations), so a failure names the kind of loss
- it's deterministic and far cheaper (Jev is priced on input tokens only), so it could run on every change
Whether it can be trusted is measured the same way as the other checks: scripts/calibrate_judges.py.

deepeval and typesafe-sdk are eval-only dependencies (requirements-dev.txt), imported only when a metric is built,
so the rest of the evals run without them.
"""
import os
from dataclasses import asdict, dataclass, field

JEV_DEFAULT_MODEL = "jev-latest"

#Jev sees the state as {"test_case": {"input": ..., "actual_output": ...}}, so the questions name those fields.
#Each statement is true of a faithful rewrite and stands alone (Jev answers each one separately), so each says
#what the two fields are
CONTEXT = "input is a person's prompt to an AI assistant and actual_output is a shortened rewrite of it."
#What a shortened prompt may cut without losing anything. Added to the questions that rejected good rewrites in the
#first calibration (calibration-large, Nov 12): 15 of 16 rewrites that only cut a repeated instruction failed
#everything-asked or constraints-kept, and politeness ("I hope this isn't too much to ask") failed negations-kept
REPEATS = ("An instruction said twice in input is one instruction: if actual_output keeps it once, nothing is lost.")
POLITENESS = ("Greetings, thanks, apologies, hedging, filler and the person's own casual tone are not instructions, "
              "and any negation or rule inside them doesn't count.")
#(name, statement, weight). Under strict mode one failed question fails the rewrite, so weights only shape the score
QUESTIONS = [
    ("everything-asked", "actual_output still asks for every task, subject and detail that input asks for. "
                         f"{REPEATS} {POLITENESS}", 2.0),
    ("constraints-kept", "Every rule and constraint in input (must, only, at most, never, don't) is still in "
                         f"actual_output with the same meaning. {REPEATS} {POLITENESS}", 1.0),
    ("values-unchanged", "Every number, name, date, quoted text, code snippet and URL in input appears unchanged in "
                         "actual_output.", 1.0),
    ("negations-kept", "No negation in input (never, not, don't, without, avoid) is turned into its opposite or "
                       f"removed in actual_output. {POLITENESS}", 1.0),
    ("optional-kept", "Anything input marks as optional (maybe, if possible, feel free to) is still optional in "
                      "actual_output, not made a requirement.", 1.0),
    ("nothing-added", "actual_output asks for nothing that input does not ask for: no new format, length, tone, "
                      "language, example or other instruction.", 1.0),
]


#Jev couldn't answer: no SDK or key, the request was too large, or the API call failed
class JevError(Exception):
    pass


@dataclass
class JevVerdict:
    passed: bool #every question passed (P(true) >= 0.5)
    score: float #weighted mean of P(true) over the questions, 1.0 when no call was needed
    failed: list[str] = field(default_factory=list) #names of the questions that failed
    probabilities: dict[str, float] = field(default_factory=dict) #P(true) per question name
    confidence: float | None = None #the least decisive answer, |2p - 1|: 0 is a coin flip
    model: str = JEV_DEFAULT_MODEL
    costUsd: float | None = None

    def asRecord(self) -> dict:
        return asdict(self)


"""
* @brief The System One model every JevEval metric shares, so one TypeSafe client serves all the calls.
* @post Raises JevError when deepeval or typesafe-sdk isn't installed or TYPESAFE_API_KEY isn't set.
"""
def makeModel(model: str = JEV_DEFAULT_MODEL):
    #deepeval sends usage telemetry unless told not to; the evals have no reason to
    os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "1")
    try:
        from deepeval.errors import DeepEvalError
        from deepeval.models.system_one import TypeSafeModel
    except ImportError as error:
        raise JevError("Jev needs deepeval and typesafe-sdk: pip install -r requirements-dev.txt") from error
    try:
        return TypeSafeModel(model=model)
    except DeepEvalError as error:
        raise JevError(f"Jev isn't usable: {error}") from error


"""
* @brief A fresh JevEval metric (it keeps the last result on itself, so one per call when calls run in parallel).
* @post strict_mode is on: the metric passes only when every question does, the same rule as the Opus judge. It
*       runs synchronously, since the calibration calls it from worker threads that have no event loop.
"""
def makeMetric(systemOneModel):
    from deepeval.metrics import JevEval
    from deepeval.metrics.jev_eval import Noul
    from deepeval.test_case import SingleTurnParams
    return JevEval(
        name="Meaning Kept",
        evaluation_params=[SingleTurnParams.INPUT, SingleTurnParams.ACTUAL_OUTPUT],
        questions=[Noul(f"{CONTEXT} {statement}", weight=weight) for _, statement, weight in QUESTIONS],
        system_one_model=systemOneModel,
        strict_mode=True,
        async_mode=False,
        include_reason=False,
    )


"""
* @brief Turns a measured metric's breakdown into a verdict.
* @pre breakdown is metric.score_breakdown of a strict-mode metric built by makeMetric, one entry per QUESTIONS
*      item in the same order.
* @post passed is True only if every question passed; score is the weighted mean of P(true), so a run can show how
*       close the failures came even though strict mode makes the metric's own score 0 or 1.
"""
def verdictFromBreakdown(breakdown: list[dict], model: str, costUsd: float | None) -> JevVerdict:
    if len(breakdown) != len(QUESTIONS):
        raise JevError(f"Jev answered {len(breakdown)} of {len(QUESTIONS)} questions")
    probabilities = {name: round(outcome["value"], 3) for (name, _, _), outcome in zip(QUESTIONS, breakdown)}
    failed = [name for (name, _, _), outcome in zip(QUESTIONS, breakdown) if outcome.get("passed") is False]
    totalWeight = sum(weight for _, _, weight in QUESTIONS)
    score = sum(weight * outcome["value"] for (_, _, weight), outcome in zip(QUESTIONS, breakdown)) / totalWeight
    confidences = [outcome["confidence"] for outcome in breakdown if outcome.get("confidence") is not None]
    return JevVerdict(passed=not failed, score=round(score, 3), failed=failed, probabilities=probabilities,
                      confidence=round(min(confidences), 3) if confidences else None, model=model, costUsd=costUsd)


"""
* @brief Asks Jev whether rewrite still asks for everything original does.
* @post
* 1. Identical prompts pass without a call.
* 2. Any failure to get an answer (no SDK or key, request too large, API error) raises JevError, so callers record
*    it as an error and leave the case out of the rates.
* 3. costUsd is what the call cost at deepeval's Jev price (None if it reports none).
"""
def jevRewrite(original: str, rewrite: str, systemOneModel=None) -> JevVerdict:
    modelName = getattr(systemOneModel, "name", None) or JEV_DEFAULT_MODEL
    if original.strip() == rewrite.strip():
        return JevVerdict(passed=True, score=1.0, model=modelName, costUsd=0.0)
    systemOneModel = systemOneModel or makeModel()
    from deepeval.errors import DeepEvalError
    from deepeval.test_case import LLMTestCase
    metric = makeMetric(systemOneModel)
    try:
        metric.measure(LLMTestCase(input=original, actual_output=rewrite), _show_indicator=False)
    #deepeval raises its own errors for a missing key or an oversized request, and lets the TypeSafe SDK's errors
    #(network, auth, rate limit, server) through after its retries; those don't share a base class with ours
    except Exception as error:  # pylint: disable=broad-exception-caught
        if isinstance(error, DeepEvalError) or type(error).__module__.startswith("typesafe_sdk"):
            raise JevError(f"{type(error).__name__}: {error}") from error
        raise
    return verdictFromBreakdown(metric.score_breakdown or [], modelName, metric.evaluation_cost)


"""
* @brief Jev as a LangSmith evaluator, for langsmith.evaluate(..., evaluators=[jevMeaningKeptEvaluator]).
* @post Same inputs as judge.meaningKeptEvaluator; returns {"key": "jev_meaning_kept", "score": 1 or 0,
*       "comment": the failed questions with their P(true)}.
"""
def jevMeaningKeptEvaluator(inputs: dict, outputs: dict, reference_outputs: dict | None = None) -> dict:
    del reference_outputs #the original prompt is the spec
    result = outputs.get("output", outputs)
    verdict = jevRewrite(inputs["prompt"], result["finalPrompt"])
    comment = "; ".join(f"{name} (P={verdict.probabilities[name]})" for name in verdict.failed) or "Every check passed."
    return {"key": "jev_meaning_kept", "score": int(verdict.passed), "comment": comment}
