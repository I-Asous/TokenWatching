"""
Offline tests for the independent judge (scripts/judge.py), the eval runner's --judge summary
(scripts/eval_baseline.py) and the calibration (scripts/calibrate_judges.py). No API calls: clients are faked.
"""
import json
import random
from types import SimpleNamespace

import pytest

from scripts import calibrate_judges as calibrate
from scripts import eval_baseline, judge


def reply(requirements: list[tuple[str, str]], added: list[str] | None = None) -> str:
    return json.dumps({"requirements": [{"requirement": text, "status": status, "note": ""}
                                        for text, status in requirements],
                       "added": added or []})


#Fake Anthropic client: create returns a response with the given text, after a thinking block
def fakeClient(text: str, stopReason: str = "end_turn", sent: list | None = None):
    usage = SimpleNamespace(input_tokens=1000, output_tokens=500, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)
    def create(**request):
        if sent is not None:
            sent.append(request)
        return SimpleNamespace(usage=usage, stop_reason=stopReason,
                               content=[SimpleNamespace(type="thinking", thinking="..."),
                                        SimpleNamespace(type="text", text=text)])
    return SimpleNamespace(messages=SimpleNamespace(create=create))


# --- judge ---

def test_parse_reply_passes_only_when_everything_is_kept():
    verdict = judge.parseReply(reply([("write a story", "kept"), ("about a dragon", "kept")]))
    assert verdict.passed and verdict.score == 1.0 and verdict.requirements == 2

    dropped = judge.parseReply(reply([("write a story", "kept"), ("about a dragon", "dropped")]))
    assert not dropped.passed and dropped.score == 0.5
    assert dropped.lost == ["dropped: about a dragon"]

    added = judge.parseReply(reply([("write a story", "kept")], added=["use bullet points"]))
    assert not added.passed and added.score == 1.0 and added.added == ["use bullet points"]


def test_parse_reply_rejects_a_reply_off_schema():
    with pytest.raises(judge.JudgeReplyError):
        judge.parseReply('{"requirements": [{"requirement": "x", "status": "mostly"}], "added": []}')


def test_judge_rewrite_sends_both_prompts_and_prices_the_call():
    sent = []
    verdict = judge.judgeRewrite("Please write a haiku about autumn.", "Write a haiku about autumn.",
                                 fakeClient(reply([("haiku about autumn", "kept")]), sent=sent))
    assert verdict.passed
    assert verdict.costUsd and verdict.costUsd > 0
    request = sent[0]
    assert request["model"] == judge.JUDGE_MODEL
    assert "<original>\nPlease write a haiku about autumn.\n</original>" in request["messages"][0]["content"]
    assert request["output_config"]["format"]["schema"] == judge.JUDGE_SCHEMA


def test_judge_rewrite_skips_identical_prompts_and_raises_on_unusable_replies():
    assert judge.judgeRewrite("Same.", " Same. ", client=None).passed
    with pytest.raises(judge.JudgeReplyError):
        judge.judgeRewrite("a", "b", fakeClient("", stopReason="max_tokens"))


def test_langsmith_evaluator_reads_wrapped_and_plain_outputs(monkeypatch):
    seen = []
    def fakeJudge(original, rewrite, *args, **kwargs):
        seen.append((original, rewrite))
        return judge.JudgeVerdict(passed=False, score=0.5, requirements=2, lost=["dropped: about a dragon"])
    monkeypatch.setattr(judge, "judgeRewrite", fakeJudge)
    result = judge.meaningKeptEvaluator({"prompt": "orig"}, {"output": {"finalPrompt": "new"}})
    assert result == {"key": "meaning_kept", "score": 0, "comment": "dropped: about a dragon"}
    judge.meaningKeptEvaluator({"prompt": "orig"}, {"finalPrompt": "plain"})
    assert seen == [("orig", "new"), ("orig", "plain")]


# --- eval_baseline --judge ---

def test_wilson_interval():
    assert eval_baseline.wilsonInterval(0, 0) is None
    low, high = eval_baseline.wilsonInterval(20, 20)
    assert high == 1.0 and 0.8 < low < 0.9
    low, high = eval_baseline.wilsonInterval(5, 10)
    assert low < 0.5 < high


def test_add_judgements_picks_rewritten_records_and_records_errors(monkeypatch):
    records = [{"id": "a", "finalPrompt": "short a", "outcome": "optimized"},
               {"id": "b", "finalPrompt": "same b", "outcome": "unchanged"},
               {"id": "c", "finalPrompt": "short c", "outcome": "fillerOnly"}]
    prompts = {"a": "long a", "b": "same b", "c": "long c"}
    def fakeJudge(original, rewrite, client):
        if original == "long c":
            raise judge.JudgeReplyError("cut off")
        return judge.JudgeVerdict(passed=True, score=1.0, requirements=1, costUsd=0.01)
    monkeypatch.setattr(eval_baseline, "judgeRewrite", fakeJudge)
    assert eval_baseline.addJudgements(records, prompts, 10, client=object()) == 2
    assert records[0]["judge"]["passed"] is True
    assert "judge" not in records[1]
    assert "cut off" in records[2]["judge"]["error"]


def test_summarize_judge():
    def record(id_, outcome, passed):
        return {"id": id_, "outcome": outcome,
                "judge": {"passed": passed, "score": 1.0 if passed else 0.5, "model": "m", "costUsd": 0.02}}
    records = [record("a", "optimized", True), record("b", "optimized", False), record("c", "fillerOnly", True),
               {"id": "d", "outcome": "optimized", "judge": {"model": "m", "error": "x"}}, {"id": "e"}]
    summary = eval_baseline.summarizeJudge(records)
    assert summary["judgeCases"] == 3 and summary["judgeErrors"] == 1
    assert summary["judgeMeaningKeptRate"] == pytest.approx(2 / 3, abs=0.001)
    assert summary["judgeMeaningKeptByOutcome"] == {"fillerOnly": 1.0, "optimized": 0.5}
    assert summary["judgeFailures"] == ["b"]
    assert summary["judgeCostUsd"] == pytest.approx(0.06)
    #Every summary has the keys, so two runs compare key by key whether or not the judge ran
    assert set(eval_baseline.summarizeJudge([{}]).values()) == {None}
    assert "judgeMeaningKeptRate" in eval_baseline.summarize([], ({}, 0.0))


# --- calibration: mutations ---

def rng():
    return random.Random(0)


def test_drop_constraint_and_detail_drop_a_later_sentence():
    text = "Write a function that parses dates. Never use regex. Return ISO strings."
    assert calibrate.dropConstraint(text, rng()) == "Write a function that parses dates. Return ISO strings."
    assert calibrate.dropDetail(text, rng()) == "Write a function that parses dates. Never use regex."
    assert calibrate.dropDetail("Write a haiku about autumn.", rng()) is None


def test_flip_negation():
    assert calibrate.flipNegation("Explain Kubernetes. Never use jargon.", rng()) == "Explain Kubernetes. Always use jargon."
    assert calibrate.flipNegation("Suggest a routine without using screens.", rng()) == "Suggest a routine by using screens."
    assert calibrate.flipNegation("Bake bread without sugar.", rng()) == "Bake bread with sugar."
    assert calibrate.flipNegation("Write a poem.", rng()) is None
    #Code is left alone
    assert calibrate.flipNegation("Explain `if not x:` in Python.", rng()) is None


def test_change_number_doubles_whole_numbers_only():
    assert calibrate.changeNumber("Keep it under 120 words.", rng()) == "Keep it under 240 words."
    assert calibrate.changeNumber("Move standup to 10:30 on version 3.12 for 1,200 users.", rng()) is None
    assert calibrate.changeNumber("Steps:\n1. Open it.\n2. Close it.", rng()) is None


def test_make_required():
    assert calibrate.makeRequired("Write a toast. Maybe add a joke.", rng()) == "Write a toast. Add a joke."
    assert calibrate.makeRequired("Write a letter. If possible, mention my art.", rng()) == "Write a letter. Mention my art."
    assert calibrate.makeRequired("Write a letter and, if possible, add a quote.", rng()) == "Write a letter and add a quote."
    assert calibrate.makeRequired("Write a letter.", rng()) is None


def test_add_requirement_adds_something_new():
    added = calibrate.addRequirement("Write a tweet about our vegan menu.", rng())
    assert added.startswith("Write a tweet about our vegan menu. ") and added != "Write a tweet about our vegan menu."
    assert calibrate.addRequirement("Summarize this:\nLine one.", rng()) is None


def test_build_pairs_is_deterministic_and_labels_pairs():
    bases = [{"id": f"case{i}", "source": "s", "category": "c", "prompt": f"Hi! Please write a poem {i}. Never rhyme.",
              "direct": f"Write a poem {i}. Never rhyme."} for i in range(5)]
    pairs = calibrate.buildPairs(bases, perKind=2, good=3)
    assert pairs == calibrate.buildPairs(bases, perKind=2, good=3)
    good = [pair for pair in pairs if pair["label"] == "good"]
    assert len(good) == 3 and all(pair["rewrite"] == pair["prompt"].replace("Hi! Please write", "Write")
                                  for pair in good)
    bad = [pair for pair in pairs if pair["label"] == "bad"]
    assert {pair["mutation"] for pair in bad} == {"drop-constraint", "flip-negation", "change-number", "add-requirement"}
    assert all(pair["rewrite"] != next(b["direct"] for b in bases if b["id"] == pair["baseId"]) for pair in bad)


# --- calibration: scoring ---

def pair(id_, label, mutation=None, lock=(), fillerOnly=False, validator=None, judgeVerdict=None):
    record = {"id": id_, "label": label, "mutation": mutation, "lockProblems": list(lock), "fillerOnly": fillerOnly,
              "validator": validator if validator is not None else {"passed": True, "costUsd": 0.001}}
    if judgeVerdict is not None:
        record["judge"] = judgeVerdict
    return record


def test_gate_follows_the_pipeline():
    #A lock problem rejects without the Validator; a filler-only edit passes without it
    assert calibrate.rejected(pair("a", "bad", lock=["x"]), "gate") is True
    assert calibrate.rejected(pair("b", "bad", fillerOnly=True, validator={"passed": False}), "gate") is False
    assert calibrate.rejected(pair("c", "bad", validator={"passed": False}), "gate") is True
    assert calibrate.rejected(pair("d", "bad", validator={"error": "x"}), "gate") is None
    assert calibrate.rejected(pair("e", "bad"), "judge") is None


def judged(passed: bool) -> dict:
    return {"passed": passed, "model": "opus", "costUsd": 0.05}


def test_summarize_calibration():
    pairs = [
        pair("drop:1", "bad", "drop-detail", validator={"passed": False}, judgeVerdict=judged(False)),
        pair("drop:2", "bad", "drop-detail", validator={"passed": True}, judgeVerdict=judged(False)),
        pair("flip:1", "bad", "flip-negation", lock=["flipped"], validator={"error": "x"}, judgeVerdict=judged(False)),
        pair("good:1", "good", validator={"passed": True}, judgeVerdict=judged(True)),
        pair("good:2", "good", lock=["false alarm"], validator={"passed": False}, judgeVerdict=judged(True)),
    ]
    summary = calibrate.summarize(pairs)
    assert summary["badPairs"] == 3 and summary["goodPairs"] == 2
    assert summary["judgeCatchRate"] == 1.0 and summary["judgeFalseAlarmRate"] == 0.0
    assert summary["validatorCatchRate"] == 0.5 and summary["validatorErrors"] == 1
    assert summary["validatorMissed"] == ["drop:2"]
    assert summary["validatorFalseAlarms"] == ["good:2"]
    assert summary["lockCheckCatchRate"] == pytest.approx(1 / 3, abs=0.001)
    assert summary["lockCheckFalseAlarms"] == ["good:2"]
    #gate: the lock check catches flip:1 even though the Validator call failed
    assert summary["gateCatchRate"] == pytest.approx(2 / 3, abs=0.001)
    assert summary["gateCatchByMutation"] == {"drop-detail": 0.5, "flip-negation": 1.0}
    assert summary["judgeCostUsd"] == pytest.approx(0.25)
    #A skipped judge isn't counted as errors
    assert calibrate.summarize([pair("x", "bad", "drop-detail")])["judgeErrors"] == 0
