"""
Offline tests for the embedding judge (scripts/embed_judge.py) and its place in the calibration
(scripts/calibrate_judges.py). The encoder is faked, so sentence-transformers isn't needed and nothing is downloaded.
"""
import sys

import pytest

from scripts import calibrate_judges as calibrate
from scripts import embed_judge

SAME = [1.0, 0.0, 0.0]
OTHER = [0.0, 1.0, 0.0]


#Encodes each text as the vector given for it (default SAME), or raises error, and records what it was sent
class FakeEncoder:
    def __init__(self, vectors: dict[str, list[float]] | None = None, error: Exception | None = None):
        self.vectors = vectors or {}
        self.error = error
        self.sent: list[str] = []

    def encode(self, texts):
        self.sent += texts
        if self.error:
            raise self.error
        return [self.vectors.get(text, SAME) for text in texts]


def fakeModel(vectors: dict[str, list[float]] | None = None, error: Exception | None = None):
    return embed_judge.EmbedModel("embed-fake", FakeEncoder(vectors, error))


def test_identical_prompts_pass_without_encoding():
    model = fakeModel()
    verdict = embed_judge.embedRewrite("Same prompt. ", "Same prompt.", model)
    assert verdict.passed and verdict.similarity == 1.0 and verdict.coverage == 1.0
    assert model.encoder.sent == []


def test_a_close_rewrite_passes():
    verdict = embed_judge.embedRewrite("Write a haiku about autumn leaves.", "Write an autumn-leaves haiku.",
                                       fakeModel())
    assert verdict.passed and verdict.similarity == 1.0 and verdict.coverage == 1.0
    assert verdict.model == "embed-fake" and verdict.costUsd == 0.0


def test_vectors_are_normalized_before_comparing():
    verdict = embed_judge.embedRewrite("Explain DNS.", "Explain DNS briefly.",
                                       fakeModel({"Explain DNS briefly.": [5.0, 0.0, 0.0]}))
    assert verdict.similarity == 1.0


def test_low_similarity_fails():
    verdict = embed_judge.embedRewrite("Explain DNS.", "Write a poem.", fakeModel({"Write a poem.": OTHER}))
    assert not verdict.passed and verdict.similarity == 0.0 and verdict.weakest == "Explain DNS."


def test_a_dropped_sentence_fails_on_coverage_even_when_similarity_is_high():
    original = "Write a eulogy for my uncle Frank. Don't mention his illness."
    verdict = embed_judge.embedRewrite(original, "Write a eulogy for my uncle Frank.",
                                       fakeModel({"Don't mention his illness.": OTHER}))
    assert verdict.similarity == 1.0
    assert not verdict.passed and verdict.coverage == 0.0 and verdict.weakest == "Don't mention his illness."


def test_politeness_and_filler_are_left_out():
    model = fakeModel({"Hi!": OTHER, "Thanks so much!": OTHER})
    verdict = embed_judge.embedRewrite("Hi! Could you please write a haiku about autumn? Thanks so much!",
                                       "Write a haiku about autumn.", model)
    assert verdict.passed
    assert "Hi!" not in model.encoder.sent and "Thanks so much!" not in model.encoder.sent
    assert model.encoder.sent[0] == "Write a haiku about autumn."


def test_an_all_filler_prompt_is_compared_as_written():
    model = fakeModel()
    embed_judge.embedRewrite("Thanks!", "Thank you!", model)
    assert model.encoder.sent[0] == "Thanks!"


def test_encoding_failures_raise_embed_error():
    with pytest.raises(embed_judge.EmbedError):
        embed_judge.embedRewrite("a", "b", fakeModel(error=RuntimeError("out of memory")))
    #An error that isn't the model's is a bug, not a failed check
    with pytest.raises(ZeroDivisionError):
        embed_judge.embedRewrite("a", "b", fakeModel(error=ZeroDivisionError()))


def test_missing_sentence_transformers_raises_embed_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(embed_judge.EmbedError, match="requirements-embed.txt"):
        embed_judge.makeModel("not-loaded-yet")


def test_models_are_loaded_once(monkeypatch):
    model = fakeModel()
    monkeypatch.setitem(embed_judge._models, "cached", model)  # pylint: disable=protected-access
    assert embed_judge.makeModel("cached") is model


def test_langsmith_evaluator(monkeypatch):
    model = fakeModel({"Don't use jargon.": OTHER})
    monkeypatch.setattr(embed_judge, "makeModel", lambda: model)
    result = embed_judge.embedMeaningKeptEvaluator({"prompt": "Explain DNS. Don't use jargon."},
                                                   {"output": {"finalPrompt": "Explain DNS."}})
    assert result == {"key": "embed_meaning_kept", "score": 0,
                      "comment": "similarity 1.0, coverage 0.0 (weakest: \"Don't use jargon.\")"}
    assert embed_judge.embedMeaningKeptEvaluator({"prompt": "Explain DNS."},
                                                 {"finalPrompt": "Explain DNS please."})["score"] == 1


# --- calibration ---

def pairFor(id_: str, label: str, mutation: str | None = None) -> dict:
    return {"id": id_, "label": label, "mutation": mutation, "prompt": "Explain DNS. Don't use jargon.",
            "rewrite": "Explain DNS." if label == "bad" else "Explain DNS without jargon.", "lockProblems": [],
            "fillerOnly": False, "validator": {"passed": True, "costUsd": 0.001}}


def test_calibration_records_embed_verdicts_and_errors():
    caught, missed, good, failed = (pairFor("drop:1", "bad", "drop-constraint"),
                                    pairFor("drop:2", "bad", "drop-constraint"),
                                    pairFor("good:1", "good"), pairFor("good:2", "good"))
    calibrate.addEmbedCheck(caught, fakeModel({"Don't use jargon.": OTHER}))
    calibrate.addEmbedCheck(missed, fakeModel())
    calibrate.addEmbedCheck(good, fakeModel())
    calibrate.addEmbedCheck(failed, fakeModel(error=RuntimeError("out of memory")))
    assert failed["embed"]["error"] and failed["embed"]["model"] == "embed-fake"

    summary = calibrate.summarize([caught, missed, good, failed])
    assert summary["embedModel"] == "embed-fake"
    assert summary["embedCatchRate"] == 0.5 and summary["embedMissed"] == ["drop:2"]
    assert summary["embedFalseAlarmRate"] == 0.0 and summary["embedErrors"] == 1
    assert summary["embedCatchByMutation"] == {"drop-constraint": 0.5}
    #A run that skipped the embedding judge has no errors and no thresholds for it
    skipped = calibrate.summarize([pairFor("x", "bad", "drop-detail")])
    assert skipped["embedErrors"] == 0 and skipped["embedBestThresholds"] is None


def scored(id_: str, label: str, similarity: float, coverage: float) -> dict:
    return {"id": id_, "label": label, "embed": {"passed": True, "similarity": similarity, "coverage": coverage}}


def test_best_thresholds_separate_good_from_bad():
    pairs = [scored("g1", "good", 0.95, 0.90), scored("g2", "good", 0.91, 0.82),
             scored("b1", "bad", 0.97, 0.60), scored("b2", "bad", 0.88, 0.95)]
    best = calibrate.bestEmbedThresholds(pairs)
    assert best["catchRate"] == 1.0 and best["falseAlarmRate"] == 0.0
    #the lowest thresholds that still catch both: b2 needs similarity > 0.88, b1 coverage > 0.60
    assert best["similarity"] == 0.9 and best["coverage"] == 0.62


def test_best_thresholds_ignore_errors():
    pairs = [scored("g1", "good", 0.95, 0.90), {"id": "b1", "label": "bad", "embed": {"error": "oom"}}]
    assert calibrate.bestEmbedThresholds(pairs) is None
