"""
Tests for the judge training set (scripts/build_training_set.py): that it stays separate from the evals, that its
labels hold by construction, and that the written file matches what the script builds. No API calls.
"""
import json
import random
import re

import pytest

from agents.analysis.locks import CODE_BLOCK_RE, INLINE_CODE_RE, QUOTE_RE, URL_RE
from scripts import build_training_set as training


@pytest.fixture(scope="module")
def pairs():
    return training.buildPairs(withLockCheck=False)


def test_the_built_set_has_no_mistakes_or_leaks(pairs):
    assert not training.findMistakes(pairs)
    assert not training.findLeaks(pairs)


def test_the_written_file_matches_the_build(pairs):
    written = [json.loads(line) for line in training.OUTPUT.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [(pair["id"], pair["label"], pair["prompt"], pair["rewrite"], pair.get("reference")) for pair in written] == \
           [(pair["id"], pair["label"], pair["prompt"], pair["rewrite"], pair["reference"]) for pair in pairs], \
           "evals/training/pairs.jsonl is stale: run python3 scripts/build_training_set.py"


def test_the_build_is_deterministic():
    core = training.TRAIN_CORES[0]
    assert training.corePairs(core) == training.corePairs(core)


def test_both_labels_and_every_composed_kind_are_present(pairs):
    kinds = {pair["kind"] for pair in pairs if pair["source"] == "train-composed"}
    assert set(training.DIRECT_MUTATIONS) <= kinds
    assert {"cleanup", "partial-cleanup", "paraphrase", "renumber", "reorder", "drop-under-waste", "context-kept",
            "context-dropped", "polite-kept", "polite-dropped"} <= kinds
    assert {pair["label"] for pair in pairs} == set(training.LABELS)


def test_a_group_never_spans_both_splits(pairs):
    splits = {}
    for pair in pairs:
        splits.setdefault(pair["group"], set()).add(pair["split"])
    assert all(len(both) == 1 for both in splits.values())
    assert {"train", "dev"} <= {pair["split"] for pair in pairs}


def test_good_rewrites_keep_material_word_for_word(pairs):
    #Quoted text, code and URLs are what a faithful rewrite can never change
    for pair in pairs:
        if pair["label"] != "good":
            continue
        for pattern in (QUOTE_RE, CODE_BLOCK_RE, INLINE_CODE_RE, URL_RE):
            for match in pattern.finditer(pair["prompt"]):
                assert match.group(0) in pair["rewrite"], (pair["id"], match.group(0))


def test_contrastive_twins_share_their_prompt(pairs):
    byId = {pair["id"]: pair for pair in pairs}
    for pair in pairs:
        for good, bad in (("context-kept", "context-dropped"), ("polite-kept", "polite-dropped")):
            if pair["kind"] == good:
                twin = byId[pair["id"].replace(good, bad, 1)]
                assert twin["prompt"] == pair["prompt"] and twin["label"] == "bad"


def test_rewording_leaves_material_alone():
    text = 'Proofread this and fix only the grammar:\n"Me and him go there every Tuesday at 2 a.m."'
    for seed in range(20):
        rng = random.Random(seed)
        for reworded in (training.swapOne(text, training.PARAPHRASES, rng), training.renumber(text, rng)):
            if reworded:
                assert reworded.endswith('"Me and him go there every Tuesday at 2 a.m."')
    assert training.renumber("Run it at 2 a.m. and keep 3 copies.", random.Random(0)) == \
           "Run it at 2 a.m. and keep three copies."


def test_a_copied_eval_prompt_is_reported_as_a_leak():
    evalPrompt = training.evalTexts()[0]
    pair = {"id": "leak", "group": "leak", "split": "train", "prompt": evalPrompt, "rewrite": "Something else entirely."}
    assert any(re.search(r"leak prompt is an eval text", problem) for problem in training.findLeaks([pair]))


def test_no_waste_or_addition_is_shared_with_the_evals():
    assert not [problem for problem in training.findLeaks([]) if problem.startswith("waste shared")]


def test_every_composed_bad_pair_has_a_good_twin_it_was_broken_from(pairs):
    #A reference is the faithful rewrite the bad one was made from: it must not be the bad rewrite, and when it is
    #also in the set it must be labeled good
    labels = {(pair["prompt"], pair["rewrite"]): pair["label"] for pair in pairs}
    composed = [pair for pair in pairs if pair["label"] == "bad" and pair["source"] == "train-composed"]
    assert composed
    for pair in composed:
        assert pair["reference"] and pair["reference"].strip() != pair["rewrite"].strip(), pair["id"]
        assert labels.get((pair["prompt"], pair["reference"]), "good") == "good", pair["id"]
    assert all(pair["reference"] is None for pair in pairs if pair["label"] == "good")
