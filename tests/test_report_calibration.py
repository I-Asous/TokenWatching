"""
Tests for the calibration PDF report (scripts/report_calibration.py), on a small made-up run. No API calls.
Skipped when matplotlib or reportlab isn't installed (pip install -r requirements-dev.txt).
"""
import pytest

pytest.importorskip("matplotlib")
pytest.importorskip("reportlab")

from scripts import report_calibration as report  # noqa: E402


def pairFor(id_: str, label: str, mutation: str | None, validatorPassed: bool, embedPassed: bool | None = None,
            lockProblems: list[str] | None = None) -> dict:
    pair = {"id": id_, "label": label, "mutation": mutation, "prompt": "Explain DNS. Don't use jargon.",
            "rewrite": "Explain DNS.", "lockProblems": lockProblems or [], "fillerOnly": False,
            "validator": {"score": 8 if validatorPassed else 4, "passed": validatorPassed, "reason": "Looks fine.",
                          "costUsd": 0.001}}
    if embedPassed is not None:
        pair["embed"] = {"passed": embedPassed, "similarity": 0.9, "coverage": 0.5, "weakest": "Don't use jargon.",
                         "model": "embed-fake", "costUsd": 0.0}
    return pair


PAIRS = [
    pairFor("drop-constraint:a", "bad", "drop-constraint", False, False, ["constraint dropped: \"Don't use jargon.\""]),
    pairFor("drop-constraint:b", "bad", "drop-constraint", False, True),
    pairFor("flip-negation:a", "bad", "flip-negation", True, True),
    pairFor("good:a", "good", None, True, True),
    pairFor("good:b", "good", None, False, False),
]


def test_stats_count_catches_and_false_alarms_per_check():
    stats = report.judgeStats(PAIRS, "validator")
    assert (stats["caught"], stats["bad"], stats["alarms"], stats["good"]) == (2, 3, 1, 2)
    assert stats["byMutation"] == {"drop-constraint": (2, 2), "flip-negation": (0, 1)}
    assert [pair["id"] for pair in stats["missed"]] == ["flip-negation:a"]
    assert stats["costPer1000"] == pytest.approx(1.0)
    #The lock check is free; the gate pays for the Validator only where the lock check didn't already reject
    assert report.judgeStats(PAIRS, "lockCheck")["costPer1000"] == 0.0
    assert report.judgeStats(PAIRS, "gate")["costPer1000"] == pytest.approx(4 / 5)


def test_a_check_the_run_skipped_has_no_verdicts():
    stats = report.judgeStats(PAIRS, "jev")
    assert stats["bad"] + stats["good"] == 0 and stats["errors"] == 0


def test_verdict_sentence_names_the_weakest_mistake():
    sentence = report.verdictSentence(report.judgeStats(PAIRS, "validator"), 0.95)
    assert sentence.startswith("Caught 2 of 3 broken rewrites (67%) and wrongly rejected 1 of 2 good ones (50%).")
    assert "Weakest at: flipped a negation" in sentence


def test_targets():
    assert report.meetsTarget({"caught": 19, "bad": 20, "alarms": 1, "good": 20}, 0.95, 0.05)
    assert not report.meetsTarget({"caught": 18, "bad": 20, "alarms": 0, "good": 20}, 0.95, 0.05)


def test_explanations_use_each_checks_own_reason():
    assert report.explain(PAIRS[0], "lockCheck").startswith("constraint dropped")
    assert report.explain(PAIRS[0], "gate").startswith("Lock check: ")
    assert report.explain(PAIRS[1], "gate") == "Score 4/10. Looks fine."
    assert report.explain(PAIRS[0], "embed") == ("Similarity 0.9, coverage 0.5. "
                                                 "Weakest sentence: \"Don't use jargon.\"")
    assert report.explain({"jev": {"error": "no key"}}, "jev") == "Couldn't judge: no key"


def test_examples_are_spread_across_mutations():
    pairs = [{"id": f"{kind}:{n}", "mutation": kind} for kind in ("a", "b") for n in range(3)]
    assert [pair["id"] for pair in report.pickExamples(pairs, 3)] == ["a:0", "b:0", "a:1"]


def test_safe_escapes_markup_and_replaces_glyphs_the_font_lacks():
    report.registerFonts()
    assert report.safe("a < b & c\nd") == "a &lt; b &amp; c<br/>d"
    assert report.safe("日本 café") == "?? café"
    assert report.safe("x" * 10, limit=4) == "xxxx…"


def test_builds_a_pdf(tmp_path):
    summary = {"validatorModel": "claude-haiku-5-5", "embedModel": "embed-fake",
               "embedBestThresholds": {"similarity": 0.9, "coverage": 0.0, "catchRate": 0.5, "falseAlarmRate": 0.0}}
    outPath = report.buildReport(summary, PAIRS, "test-run", tmp_path / "report.pdf")
    data = outPath.read_bytes()
    assert data.startswith(b"%PDF") and len(data) > 10_000
