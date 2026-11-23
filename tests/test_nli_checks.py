"""
Tests for the NLI training rows (scripts/build_nli_checks.py): that each pair's checks get the label the judge should
give them, that a bad pair never turns into an all-entailment one, and that the rows keep their pair's split. No
model is loaded.
"""
import json

import pytest

from scripts import build_nli_checks as checks
from scripts.nli_judge import buildChecks


def pair(label: str, prompt: str, rewrite: str, mutation: str | None = None, reference: str | None = None,
         split: str = "train", source: str = "train-composed") -> dict:
    return {"id": f"{mutation or 'good'}:{split}", "group": f"g-{split}", "split": split, "source": source,
            "label": label, "mutation": mutation, "prompt": prompt, "rewrite": rewrite, "reference": reference}


def labeled(rows: list[dict]) -> list[tuple[str, str, str]]:
    return [(row["direction"], row["hypothesis"], row["label"]) for row in rows]


def test_build_checks_are_the_pairs_the_judge_scores():
    found = buildChecks("Hi! Explain DNS. Keep it brief. Thanks!", "Explain DNS.")
    assert [(check.direction, check.premise, check.hypothesis) for check in found] == [
        ("lost", "Explain DNS.", "Explain DNS."), ("lost", "Explain DNS.", "Keep it brief."),
        ("repeat", "Explain DNS.", "Keep it brief."), ("added", "Explain DNS. Keep it brief.", "Explain DNS.")]


def test_a_good_pair_is_entailment_in_both_directions_without_repeats():
    rows = checks.goodRows(pair("good", "Hi! Explain DNS. Keep it brief. Thanks!", "Explain DNS. Keep it brief."))
    assert {row["label"] for row in rows} == {checks.ENTAILMENT}
    assert {row["direction"] for row in rows} == {"lost", "added"}


def test_a_dropped_sentence_is_the_one_not_entailment_row():
    reference = "Write a eulogy for Frank. Don't mention his illness."
    rows, why = checks.badRows(pair("bad", f"Hi! {reference}", "Write a eulogy for Frank.", "drop-constraint", reference))
    assert why is None
    assert labeled(rows) == [("lost", "Write a eulogy for Frank.", "entailment"),
                             ("lost", "Don't mention his illness.", "not-entailment"),
                             ("added", "Write a eulogy for Frank.", "entailment")]


def test_a_flipped_negation_contradicts_in_both_directions():
    reference = "Suggest five snacks. Don't include nuts."
    rows, _ = checks.badRows(pair("bad", reference, "Suggest five snacks. Do include nuts.", "flip-negation", reference))
    broken = [(direction, label) for direction, hypothesis, label in labeled(rows) if label != "entailment"]
    assert broken == [("lost", "contradiction"), ("added", "contradiction")]
    assert ("lost", "Don't include nuts.", "contradiction") in labeled(rows)
    assert ("added", "Do include nuts.", "contradiction") in labeled(rows)


def test_an_added_requirement_is_not_entailment_only_in_the_added_direction():
    rows, _ = checks.badRows(pair("bad", "Explain DNS.", "Explain DNS. Use bullet points.", "add-requirement",
                                  "Explain DNS."))
    assert ("added", "Use bullet points.", "not-entailment") in labeled(rows)
    assert all(label == "entailment" for direction, _, label in labeled(rows) if direction == "lost")


def test_a_weakened_rule_leaves_the_weaker_sentence_unlabeled():
    #"Try not to X" is still implied by "Don't X", so only the lost direction is sure
    reference = "Explain DNS. Don't use jargon."
    rows, _ = checks.badRows(pair("bad", reference, "Explain DNS. Try not to use jargon.", "weaken-rule", reference))
    assert ("lost", "Don't use jargon.", "not-entailment") in labeled(rows)
    assert all(hypothesis != "Try not to use jargon." for _, hypothesis, _ in labeled(rows))


def test_a_bad_pair_with_no_sure_broken_check_is_left_out():
    assert checks.badRows(pair("bad", "Explain DNS.", "Explain it.", "drop-task", None, source="train-edge")) == \
        ([], "no reference")
    assert checks.badRows(pair("bad", "Explain DNS.", "Explain DNS. Be nice.", "tone-changed", "Explain DNS."))[1] == \
        "mutation without labels"
    #make-required's broken sentence is only sure in the added direction; with nothing added, nothing is sure
    reference = "Explain DNS. Maybe add an example."
    assert checks.badRows(pair("bad", reference, "Explain DNS.", "make-required", reference))[1] == \
        "no broken check with a sure label"


def test_rows_keep_their_pairs_split_and_conflicts_are_dropped():
    good = pair("good", "Explain DNS. Be brief.", "Explain DNS. Be brief.", split="dev")
    bad = pair("bad", "Explain DNS. Be brief.", "Explain DNS.", "drop-detail", "Explain DNS. Be brief.")
    #Same prompt as the good pair: "Explain DNS." against "Explain DNS." is entailment in both, kept once per split
    rows, skipped, conflicts = checks.buildRows([good, bad])
    assert not skipped and not conflicts
    assert {row["split"] for row in rows if row["pairId"] == good["id"]} == {"dev"}
    assert {row["split"] for row in rows if row["pairId"] == bad["id"]} == {"train"}
    #The same check labeled two ways (here the same rewrite called good and bad) is dropped, not guessed
    mislabeled = dict(bad, id="mislabeled", label="good", reference=None)
    rows, _, conflicts = checks.buildRows([bad, mislabeled])
    assert conflicts and all(row["hypothesis"] != "Be brief." for row in rows if row["direction"] == "lost")


@pytest.fixture(scope="module")
def written():
    return [json.loads(line) for line in checks.OUTPUT.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_the_written_file_matches_the_build(written):
    rows, _, _ = checks.buildRows(checks.loadPairs())
    assert written == rows, "evals/training/nli-checks.jsonl is stale: run python3 scripts/build_nli_checks.py"


def test_every_bad_pair_with_a_reference_gives_a_broken_row(written):
    pairs = checks.loadPairs()
    broken = {row["pairId"] for row in written if row["label"] != checks.ENTAILMENT}
    assert {item["id"] for item in pairs if item["label"] == "bad" and item.get("reference")} <= broken
    assert {row["label"] for row in written} == set(checks.LABELS)
