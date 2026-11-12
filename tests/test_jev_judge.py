"""
Offline tests for the Jev judge (scripts/jev_judge.py) and its place in the calibration (scripts/calibrate_judges.py).
No API calls: the System One model is faked. Skipped when deepeval isn't installed (pip install -r requirements-dev.txt).
"""
import pytest

pytest.importorskip("deepeval")

from deepeval.errors import DeepEvalError  # noqa: E402
from deepeval.models import DeepEvalBaseSystemOneModel  # noqa: E402
from deepeval.models.system_one import NoulAnswer, SystemOneAnswers  # noqa: E402

from scripts import calibrate_judges as calibrate  # noqa: E402
from scripts import jev_judge  # noqa: E402

NAMES = [name for name, _, _ in jev_judge.QUESTIONS]


#Answers each question with the P(true) given by name (default 0.9), or raises error, and records what it was sent
class FakeJev(DeepEvalBaseSystemOneModel):
    def __init__(self, probabilities: dict[str, float] | None = None, error: Exception | None = None):
        self.probabilities = probabilities or {}
        self.error = error
        self.sent: list[tuple] = []
        super().__init__("jev-fake")

    def load_model(self, *args, **kwargs):
        return None

    def decide(self, state, questions):
        self.sent.append((state, questions))
        if self.error:
            raise self.error
        nouls = {key: NoulAnswer(probability=self.probabilities.get(name, 0.9))
                 for key, name in zip(questions, NAMES)}
        return SystemOneAnswers(nouls=nouls), 0.0001

    async def a_decide(self, state, questions):
        return self.decide(state, questions)

    def get_model_name(self, *args, **kwargs):
        return self.name


def test_passes_when_every_question_does():
    model = FakeJev()
    verdict = jev_judge.jevRewrite("Please write a haiku about autumn.", "Write a haiku about autumn.", model)
    assert verdict.passed and verdict.failed == []
    assert verdict.score == pytest.approx(0.9)
    assert verdict.confidence == pytest.approx(0.8)
    assert verdict.model == "jev-fake" and verdict.costUsd == pytest.approx(0.0001)


def test_one_failed_question_fails_the_rewrite_and_is_named():
    model = FakeJev({"negations-kept": 0.1})
    verdict = jev_judge.jevRewrite("Never use jargon.", "Always use jargon.", model)
    assert not verdict.passed and verdict.failed == ["negations-kept"]
    assert verdict.probabilities["negations-kept"] == pytest.approx(0.1)
    #weighted mean: everything-asked has weight 2, the other five 1
    totalWeight = sum(weight for _, _, weight in jev_judge.QUESTIONS)
    assert verdict.score == pytest.approx(round((0.9 * (totalWeight - 1) + 0.1) / totalWeight, 3))


def test_sends_both_prompts_as_input_and_actual_output():
    model = FakeJev()
    jev_judge.jevRewrite("Original prompt.", "Rewrite.", model)
    state, questions = model.sent[0]
    assert state == {"test_case": {"input": "Original prompt.", "actual_output": "Rewrite."}}
    assert len(questions) == len(jev_judge.QUESTIONS)
    assert all(question.instructions.startswith(jev_judge.CONTEXT) for question in questions.values())


def test_identical_prompts_pass_without_a_call():
    model = FakeJev()
    verdict = jev_judge.jevRewrite("Same prompt. ", "Same prompt.", model)
    assert verdict.passed and verdict.costUsd == 0.0 and model.sent == []


def test_failures_to_answer_raise_jev_error():
    with pytest.raises(jev_judge.JevError):
        jev_judge.jevRewrite("a", "b", FakeJev(error=DeepEvalError("request too large")))
    #An error from code that isn't deepeval's or the SDK's is a bug, not a failed call
    with pytest.raises(ZeroDivisionError):
        jev_judge.jevRewrite("a", "b", FakeJev(error=ZeroDivisionError()))


def test_verdict_rejects_a_short_breakdown():
    with pytest.raises(jev_judge.JevError):
        jev_judge.verdictFromBreakdown([], "jev-fake", None)


def test_langsmith_evaluator(monkeypatch):
    model = FakeJev({"nothing-added": 0.2})
    monkeypatch.setattr(jev_judge, "makeModel", lambda: model)
    result = jev_judge.jevMeaningKeptEvaluator({"prompt": "Explain DNS."},
                                               {"output": {"finalPrompt": "Explain DNS. Use bullet points."}})
    assert result == {"key": "jev_meaning_kept", "score": 0, "comment": "nothing-added (P=0.2)"}


# --- calibration ---

def pairFor(id_: str, label: str, mutation: str | None = None) -> dict:
    return {"id": id_, "label": label, "mutation": mutation, "prompt": "Never use jargon.",
            "rewrite": "Always use jargon." if label == "bad" else "No jargon.", "lockProblems": [],
            "fillerOnly": False, "validator": {"passed": True, "costUsd": 0.001}}


def test_calibration_records_jev_verdicts_and_errors():
    caught, missed, good, failed = (pairFor("flip:1", "bad", "flip-negation"), pairFor("flip:2", "bad", "flip-negation"),
                                    pairFor("good:1", "good"), pairFor("good:2", "good"))
    calibrate.addJevCheck(caught, FakeJev({"negations-kept": 0.1}))
    calibrate.addJevCheck(missed, FakeJev())
    calibrate.addJevCheck(good, FakeJev())
    calibrate.addJevCheck(failed, FakeJev(error=DeepEvalError("no key")))
    assert failed["jev"]["error"] and failed["jev"]["model"] == "jev-fake"

    summary = calibrate.summarize([caught, missed, good, failed])
    assert summary["jevModel"] == "jev-fake"
    assert summary["jevCatchRate"] == 0.5 and summary["jevMissed"] == ["flip:2"]
    assert summary["jevFalseAlarmRate"] == 0.0 and summary["jevErrors"] == 1
    assert summary["jevCatchByMutation"] == {"flip-negation": 0.5}
    assert summary["jevCostUsd"] == pytest.approx(0.0003)
    #A run that skipped Jev has no errors for it
    assert calibrate.summarize([pairFor("x", "bad", "drop-detail")])["jevErrors"] == 0
