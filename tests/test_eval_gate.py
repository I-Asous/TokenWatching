"""
Offline tests for the gate eval (scripts/eval_gate.py). No API calls: runPipeline and the judge are faked.
"""
from types import SimpleNamespace
import pytest
from scripts import eval_baseline, eval_gate
from agents.pipeline import orchestrator
from agents.audit.auditor import AuditResult
from agents.pipeline.orchestrator import OrchestrationResult
from agents.validate.validator import ValidationResult

PROMPT = "Please write a haiku about autumn."
CASE = {"id": "haiku", "category": "filler", "expect": "optimize", "prompt": PROMPT, "mustKeep": ["haiku", "autumn"]}
PRICING = ({"claude-haiku-5-5": {key: 1e-6 for key in eval_gate.USAGE_KEYS}}, 1e-5)


def makeResult(finalPrompt=PROMPT, tokensSaved=0, skipped=None, **overrides) -> OrchestrationResult:
    fields = dict(originalPrompt=PROMPT, finalPrompt=finalPrompt, wasOptimized=finalPrompt != PROMPT,
                  auditResult=AuditResult(token_count=8, localTokenCount=8, estimatedCost=0.0, issues=["filler"]),
                  tokensSaved=tokensSaved, optimizerSkipped=skipped,
                  attempts=[ValidationResult(PROMPT, finalPrompt, 9, True, "Same request.")] if finalPrompt != PROMPT else [])
    fields.update(overrides)
    return OrchestrationResult(**fields)


@pytest.fixture
def recorder(monkeypatch):
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    response = SimpleNamespace(usage=usage, stop_reason="tool_use")
    for module in eval_baseline.LLM_AGENTS.values():
        monkeypatch.setattr(module, "client", SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: response)))
    return eval_baseline.CallRecorder("chatgpt")


#Fakes runPipeline: the free pass (llm=False) returns free, the forced pass returns forced, and every call is kept
@pytest.fixture
def fakePipeline(monkeypatch):
    def install(free, forced=None):
        calls = []
        def runPipeline(prompt, target, hook=None, llm=True, **kwargs):
            calls.append({"llm": llm, **kwargs})
            return free if not llm else forced
        monkeypatch.setattr(eval_gate, "runPipeline", runPipeline)
        return calls
    return install


#A prompt the free pass would send to the Optimizer isn't forced: eval_baseline measures those
def test_runCase_sent_prompt_isnt_forced(fakePipeline, recorder):
    calls = fakePipeline(makeResult(), None)
    record = eval_gate.runCase(CASE, "chatgpt", recorder)

    assert record["gate"] == eval_gate.SENT
    assert record["forced"] is False
    assert [call["llm"] for call in calls] == [False]


#The safety skips (type, not English) are never forced
@pytest.mark.parametrize("skipped", [orchestrator.SKIP_TYPE, orchestrator.SKIP_NOT_ENGLISH])
def test_runCase_safety_skip_isnt_forced(fakePipeline, recorder, skipped):
    calls = fakePipeline(makeResult(skipped=skipped))
    record = eval_gate.runCase(CASE, "chatgpt", recorder)

    assert record["gate"] == skipped
    assert record["forced"] is False
    assert len(calls) == 1


#A gate skip is forced the way "Make it clearer" runs, and an accepted rewrite that differs from the free one improves on it
def test_runCase_gate_skip_is_forced_and_improves(fakePipeline, recorder):
    free = makeResult("Write a haiku about autumn, please.", tokensSaved=1, skipped=orchestrator.SKIP_LOCAL_FINISHED)
    forced = makeResult("Write an autumn haiku.", tokensSaved=4)
    calls = fakePipeline(free, forced)
    record = eval_gate.runCase(CASE, "chatgpt", recorder)

    assert calls[1] == {"llm": True, "freeResultShown": True, "forceOptimizer": True}
    assert record["forced"] is True
    assert record["improved"] is True
    assert record["extraTokensSaved"] == 3
    assert record["missingMustKeep"] == []
    assert record["freeOutcome"] == "optimized" and record["forcedOutcome"] == "optimized"


#A forced run that falls back to the free result, asks, or fails isn't an improvement and saves nothing extra
@pytest.mark.parametrize("forced, asked", [
    pytest.param(makeResult("Write a haiku about autumn.", tokensSaved=1), False, id="same-as-free"),
    pytest.param(makeResult(needsClarification=True, questions=["Which season?"]), True, id="asked"),
    pytest.param(makeResult("Write an autumn haiku.", tokensSaved=4, error="Validator call failed"), False, id="error"),
])
def test_runCase_forced_without_improvement(fakePipeline, recorder, forced, asked):
    free = makeResult("Write a haiku about autumn.", tokensSaved=1, skipped=orchestrator.SKIP_NOTHING_CUTTABLE)
    fakePipeline(free, forced)
    record = eval_gate.runCase(CASE, "chatgpt", recorder)

    assert record["improved"] is False
    assert record["extraTokensSaved"] == 0
    assert record["asked"] is asked


def test_runCase_records_a_crash(monkeypatch, recorder):
    def crash(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(eval_gate, "runPipeline", crash)
    assert eval_gate.runCase(CASE, "chatgpt", recorder)["crash"] == "free pass: RuntimeError: boom"


def forcedRecord(caseId, gate, improved=False, extra=0, expect="optimize", asked=False, category="filler"):
    return {"id": caseId, "category": category, "expect": expect, "gate": gate, "forced": True,
            "forcedOutcome": "optimized" if improved else "unchanged", "improved": improved, "extraTokensSaved": extra,
            "asked": asked, "freeTokensSaved": 2, "originalTokens": 20, "optimizerTurns": 1, "validatorCalls": 1,
            "latencyMs": 3000, "callErrors": [], "missingMustKeep": [], "rewriteProblems": [],
            "tokensPerModel": {"claude-haiku-5-5": {"input_tokens": 1000, "output_tokens": 100}}}


def test_summarize():
    records = [
        {"id": "sent", "category": "filler", "expect": "optimize", "gate": eval_gate.SENT, "forced": False},
        {"id": "german", "category": "filler", "expect": "unchanged", "gate": orchestrator.SKIP_NOT_ENGLISH,
         "forced": False},
        forcedRecord("a", orchestrator.SKIP_TOO_SHORT, improved=True, extra=6),
        forcedRecord("b", orchestrator.SKIP_TOO_SHORT, improved=True, extra=4, expect="unchanged"),
        forcedRecord("c", orchestrator.SKIP_LOCAL_FINISHED),
        forcedRecord("d", orchestrator.SKIP_NOTHING_CUTTABLE, expect="ask", asked=True, category="vague"),
    ]
    summary = eval_gate.summarize(records, PRICING)

    assert summary["gateCounts"] == {orchestrator.SKIP_TOO_SHORT: 2, eval_gate.SENT: 1, orchestrator.SKIP_NOT_ENGLISH: 1,
                                     orchestrator.SKIP_LOCAL_FINISHED: 1, orchestrator.SKIP_NOTHING_CUTTABLE: 1}
    assert summary["forcedRuns"] == 4
    assert summary["improved"] == 2 and summary["improvedRate"] == 0.5
    assert summary["asked"] == 1
    assert summary["extraTokensSaved"] == 10
    assert summary["extraShareOfFreeSaving"] == 1.25
    #4 runs of 1,100 tokens at $1 per million
    assert summary["forcedCostUsd"] == 0.0044
    assert summary["extraValueUsd"] == 0.0001
    assert summary["breakEvenSends"] == 44.0
    assert summary["byGate"][orchestrator.SKIP_TOO_SHORT]["improved"] == 2
    assert summary["byGate"][orchestrator.SKIP_LOCAL_FINISHED]["improvedRate"] == 0.0
    assert summary["byExpect"]["ask"]["asked"] == 1
    assert summary["byCategory"]["vague"]["forced"] == 1
    assert summary["improvedOnUnchanged"] == ["b"]
    assert summary["judgeCases"] is None


def test_summarize_without_forced_runs():
    summary = eval_gate.summarize([{"id": "sent", "category": "x", "expect": None, "gate": eval_gate.SENT,
                                    "forced": False}], PRICING)
    assert summary["forcedRuns"] == 0
    assert summary["improvedRate"] is None
    assert summary["breakEvenSends"] is None


#Only improved rewrites are judged, against the case's original prompt, and the verdicts land in the summary
def test_addJudgements_judges_improved_rewrites(monkeypatch):
    judged = []
    def judgeRewrite(original, rewrite, client):
        judged.append((original, rewrite))
        return SimpleNamespace(asRecord=lambda: {"model": "judge", "passed": rewrite != "bad", "costUsd": 0.01})
    monkeypatch.setattr(eval_gate, "judgeRewrite", judgeRewrite)
    records = [dict(forcedRecord("a", orchestrator.SKIP_TOO_SHORT, improved=True, extra=5), forcedPrompt="good"),
               dict(forcedRecord("b", orchestrator.SKIP_TOO_SHORT, improved=True, extra=5), forcedPrompt="bad"),
               dict(forcedRecord("c", orchestrator.SKIP_TOO_SHORT), forcedPrompt="unchanged")]
    count = eval_gate.addJudgements(records, {"a": "A", "b": "B", "c": "C"}, 10, client=object())

    assert count == 2
    assert sorted(judged) == [("A", "good"), ("B", "bad")]
    summary = eval_gate.summarize(records, PRICING)
    assert summary["judgeCases"] == 2
    assert summary["judgeMeaningKeptRate"] == 0.5
    assert summary["judgeFailures"] == ["b"]
