"""
Offline tests for the NLI judge (scripts/nli_judge.py) and its place in the calibration (scripts/calibrate_judges.py).
The model is faked, so sentence-transformers isn't needed and nothing is downloaded.
"""
import sys

import pytest

from scripts import calibrate_judges as calibrate
from scripts import nli_judge
from scripts import report_calibration as report


def normalized(text: str) -> str:
    return " ".join(text.lower().replace("?", ".").replace("!", ".").split()).strip(" .")


#Entailment when the premise contains the hypothesis (ignoring case and end punctuation), contradiction for the
#(premise, hypothesis) pairs given; records every pair it was sent
class FakeNli:
    def __init__(self, contradictions: set[tuple[str, str]] | None = None, error: Exception | None = None):
        self.contradictions = contradictions or set()
        self.error = error
        self.sent: list[tuple[str, str]] = []

    def __call__(self, pairs):
        self.sent += pairs
        if self.error:
            raise self.error
        scores = []
        for premise, hypothesis in pairs:
            if (premise, hypothesis) in self.contradictions:
                scores.append({"entailment": 0.02, "neutral": 0.08, "contradiction": 0.9})
            elif normalized(hypothesis) in normalized(premise):
                scores.append({"entailment": 0.95, "neutral": 0.04, "contradiction": 0.01})
            else:
                scores.append({"entailment": 0.1, "neutral": 0.85, "contradiction": 0.05})
        return scores


def fakeModel(contradictions=None, error=None) -> nli_judge.NliModel:
    return nli_judge.NliModel("nli-fake", FakeNli(contradictions, error))


def test_identical_prompts_pass_without_running_the_model():
    model = fakeModel()
    verdict = nli_judge.nliRewrite("Same prompt. ", "Same prompt.", model)
    assert verdict.passed and verdict.entailment == 1.0 and model.predict.sent == []


def test_a_faithful_shortening_passes():
    verdict = nli_judge.nliRewrite("Hi! Could you please explain DNS? Thanks so much!", "Explain DNS.", fakeModel())
    assert verdict.passed and verdict.failed == []
    assert verdict.model == "nli-fake" and verdict.costUsd == 0.0


def test_politeness_is_left_out_of_both_directions():
    model = fakeModel()
    nli_judge.nliRewrite("Hi! Could you please explain DNS? Thanks so much!", "Explain DNS.", model)
    hypotheses = [hypothesis for _, hypothesis in model.predict.sent]
    assert "Hi!" not in hypotheses and "Thanks so much!" not in hypotheses


def test_a_dropped_sentence_fails_as_lost():
    verdict = nli_judge.nliRewrite("Write a eulogy for Frank. Don't mention his illness.",
                                   "Write a eulogy for Frank.", fakeModel())
    assert not verdict.passed
    assert verdict.failed == [{"direction": "lost", "sentence": "Don't mention his illness.", "entailment": 0.1,
                               "contradiction": 0.05}]


def test_an_added_instruction_fails_as_added():
    verdict = nli_judge.nliRewrite("Explain DNS.", "Explain DNS. Use bullet points.", fakeModel())
    assert not verdict.passed
    assert [(item["direction"], item["sentence"]) for item in verdict.failed] == [("added", "Use bullet points.")]


def test_a_contradiction_fails_even_when_the_rest_is_implied():
    original = "Suggest five snacks. Don't include nuts."
    rewrite = "Suggest five snacks. Do include nuts."
    verdict = nli_judge.nliRewrite(original, rewrite, fakeModel({(original, "Do include nuts.")}))
    assert not verdict.passed and verdict.contradiction == 0.9
    assert ("added", "Do include nuts.") in [(item["direction"], item["sentence"]) for item in verdict.failed]


def test_a_repeated_instruction_can_be_cut_but_not_every_copy():
    original = "Explain DNS. Keep it brief. Keep it brief."
    assert nli_judge.nliRewrite(original, "Explain DNS. Keep it brief.", fakeModel()).passed
    #Dropping both copies: the first copy has nothing before it that implies it
    verdict = nli_judge.nliRewrite(original, "Explain DNS.", fakeModel())
    assert not verdict.passed and verdict.failed[0]["sentence"] == "Keep it brief."


def test_failures_to_run_raise_nli_error():
    with pytest.raises(nli_judge.NliError):
        nli_judge.nliRewrite("a", "b", fakeModel(error=nli_judge.NliError("Too long")))


def test_missing_sentence_transformers_raises_nli_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(nli_judge.NliError, match="requirements-embed.txt"):
        nli_judge.makeModel("not-loaded-yet")


def test_models_are_loaded_once(monkeypatch):
    model = fakeModel()
    monkeypatch.setitem(nli_judge._models, "cached", model)  # pylint: disable=protected-access
    assert nli_judge.makeModel("cached") is model


def test_langsmith_evaluator(monkeypatch):
    monkeypatch.setattr(nli_judge, "makeModel", fakeModel)
    result = nli_judge.nliMeaningKeptEvaluator({"prompt": "Explain DNS."},
                                               {"output": {"finalPrompt": "Explain DNS. Use bullet points."}})
    assert result == {"key": "nli_meaning_kept", "score": 0,
                      "comment": "not asked for: \"Use bullet points.\" (implied 0.1, contradicted 0.05)"}
    assert nli_judge.nliMeaningKeptEvaluator({"prompt": "Please explain DNS."},
                                             {"finalPrompt": "Explain DNS."})["score"] == 1


def test_report_explains_nli_verdicts_in_words():
    verdict = nli_judge.nliRewrite("Explain DNS.", "Explain DNS. Use bullet points.", fakeModel()).asRecord()
    assert report.explain({"nli": verdict}, "nli").startswith("Not asked for: \"Use bullet points.\"")
    assert report.explain({"nli": {"failed": []}}, "nli") == "Every sentence kept in both directions."


# --- calibration ---

def pairFor(id_: str, label: str, mutation: str | None = None) -> dict:
    return {"id": id_, "label": label, "mutation": mutation, "prompt": "Explain DNS. Don't use jargon.",
            "rewrite": "Explain DNS." if label == "bad" else "Explain DNS. Don't use jargon!", "lockProblems": [],
            "fillerOnly": False, "validator": {"passed": True, "costUsd": 0.001}}


def test_calibration_records_nli_verdicts_and_errors():
    caught, good, failed = pairFor("drop:1", "bad", "drop-constraint"), pairFor("good:1", "good"), \
        pairFor("drop:2", "bad", "drop-constraint")
    calibrate.addNliCheck(caught, fakeModel())
    calibrate.addNliCheck(good, fakeModel())
    calibrate.addNliCheck(failed, fakeModel(error=nli_judge.NliError("Too long for nli-fake")))
    assert caught["nli"]["passed"] is False and good["nli"]["passed"] is True
    assert failed["nli"] == {"model": "nli-fake", "error": "Too long for nli-fake"}

    summary = calibrate.summarize([caught, good, failed])
    assert summary["nliModel"] == "nli-fake"
    assert summary["nliCatchRate"] == 1.0 and summary["nliFalseAlarmRate"] == 0.0 and summary["nliErrors"] == 1
    skipped = calibrate.summarize([pairFor("x", "bad", "drop-detail")])
    assert skipped["nliErrors"] == 0 and skipped["nliBestThresholds"] is None


def scored(id_: str, label: str, entailment: float, contradiction: float) -> dict:
    return {"id": id_, "label": label, "nli": {"passed": True, "entailment": entailment, "contradiction": contradiction}}


def test_best_thresholds_separate_good_from_bad():
    pairs = [scored("g1", "good", 0.9, 0.05), scored("g2", "good", 0.4, 0.1),
             scored("b1", "bad", 0.2, 0.05), scored("b2", "bad", 0.95, 0.6)]
    best = calibrate.bestNliThresholds(pairs)
    assert best["catchRate"] == 1.0 and best["falseAlarmRate"] == 0.0
    #b1 needs entailment > 0.2 and g2 needs at most 0.4; b2 needs contradiction <= 0.6 and g2 more than 0.1
    assert best["entailment"] == 0.25 and best["contradiction"] == 0.6
