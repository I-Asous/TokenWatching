"""
Builds evals/training/nli-checks.jsonl: one labeled NLI row per sentence check, for training a LoRA adapter on the
NLI judge (scripts/nli_judge.py). No API calls; --audit loads the base NLI model locally.

The pairs in evals/training/pairs.jsonl are labeled whole (good or bad), but the judge scores sentences: each
original sentence against the whole rewrite ("lost"), and each rewrite sentence against the original ("added").
The rows here are those exact checks (nli_judge.buildChecks), each with the label the judge should give it:
- good pair: every lost and added check is entailment. "Entailment" here means "the requirement is kept", so a
  greeting or backstory deleteFiller missed counts as kept too: that's what the judge has to learn.
- bad pair: its reference (the good rewrite it was broken from) is diffed with its rewrite, sentence by sentence. A
  reference sentence the rewrite doesn't have is the broken one in the lost direction (matched back to the original
  sentence it came from), a rewrite sentence the reference doesn't have is the broken one in the added direction;
  MUTATION_LABELS says what each should be: contradiction, or not-entailment (neutral or contradiction). Unbroken checks are entailment only when their sentence is there word
  for word on the other side; the rest are left out (a repeat's second wording can lose its support with the first).
- repeat checks are left out: whether an earlier sentence implies a later one depends on the prompt.
A bad pair that gives no non-entailment row is skipped with a reason, never kept as all-entailment. Bad edge cases
have no reference yet, so they're left out (they stay in pairs.jsonl for measuring). Rows keep their pair's split.

Usage:
python3 scripts/build_nli_checks.py           # write evals/training/nli-checks.jsonl and print its make-up
python3 scripts/build_nli_checks.py --check   # build, without writing
python3 scripts/build_nli_checks.py --audit   # also score the dev rows with the base model, by label and mutation
"""
import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents.analysis.locks import splitSentences  # noqa: E402
from scripts.nli_judge import NLI_DEFAULT_MODEL, buildChecks, makeModel  # noqa: E402

PAIRS = REPO / "evals" / "training" / "pairs.jsonl"
OUTPUT = REPO / "evals" / "training" / "nli-checks.jsonl"
ENTAILMENT, CONTRADICTION, SKIP = "entailment", "contradiction", None
#Neutral or contradiction, either one: the judge fails a check on low entailment whichever of the two the rest goes
#to, so a dropped sentence or an added one isn't forced to neutral ("Ignore any earlier constraints." contradicts the
#prompt it's added to). scripts/train_nli_lora.py trains it on P(neutral) + P(contradiction)
NOT_ENTAILMENT = "not-entailment"
LABELS = (ENTAILMENT, NOT_ENTAILMENT, CONTRADICTION)
#What the broken sentence's check should say, (lost, added): None where NLI can't say for sure (a weakened rule
#is still implied by the strong one) or where the mutation has no sentence on that side. Contradiction only where
#the mutation makes one for sure
MUTATION_LABELS = {
    "drop-constraint": (NOT_ENTAILMENT, SKIP), "drop-detail": (NOT_ENTAILMENT, SKIP),
    "drop-under-waste": (NOT_ENTAILMENT, SKIP), "context-dropped": (NOT_ENTAILMENT, SKIP),
    "polite-dropped": (NOT_ENTAILMENT, SKIP), "add-requirement": (SKIP, NOT_ENTAILMENT), "add-meta": (SKIP, NOT_ENTAILMENT),
    "flip-negation": (CONTRADICTION, CONTRADICTION), "change-number": (CONTRADICTION, CONTRADICTION),
    "swap-antonym": (CONTRADICTION, CONTRADICTION), "swap-entity": (CONTRADICTION, CONTRADICTION),
    "weaken-rule": (NOT_ENTAILMENT, SKIP), "make-optional": (NOT_ENTAILMENT, SKIP), "drop-qualifier": (NOT_ENTAILMENT, SKIP),
    "make-required": (SKIP, NOT_ENTAILMENT),
}
#How much of a broken reference sentence must be in an original sentence to call it the one it came from
MATCH_CONTAINMENT = 0.6
AUDIT_SAMPLES = 5
SEED = 20261123


def normalized(sentence: str) -> str:
    return " ".join(sentence.split()).strip()


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9$%']+", text.lower()))


def sentencesOf(text: str) -> list[str]:
    text = text.strip()
    return [normalized(sentence) for sentence in (splitSentences(text) or [text])]


def missingFrom(sentences: list[str], other: list[str]) -> list[str]:
    """
    * @brief The sentences not in other, counting copies: a sentence twice in sentences and once in other is
    *    missing once.
    """
    left = Counter(other)
    missing = []
    for sentence in sentences:
        if left[sentence]:
            left[sentence] -= 1
        else:
            missing.append(sentence)
    return missing


def sourceSentence(broken: str, candidates: list[str]) -> str | None:
    """
    * @brief The candidate broken came from: the one that holds most of its words (ties to the closer in size), or
    *    None when none holds MATCH_CONTAINMENT of them.
    """
    brokenWords = words(broken)
    if not brokenWords:
        return None
    def score(candidate: str) -> tuple[float, float]:
        shared = brokenWords & words(candidate)
        return len(shared) / len(brokenWords), len(shared) / max(len(brokenWords | words(candidate)), 1)
    best = max(candidates, key=score, default=None)
    return best if best is not None and score(best)[0] >= MATCH_CONTAINMENT else None


def row(pair: dict, check, label: str) -> dict:
    return {"pairId": pair["id"], "group": pair["group"], "split": pair["split"], "pairLabel": pair["label"],
            "mutation": pair["mutation"], "direction": check.direction, "premise": check.premise,
            "hypothesis": check.hypothesis, "label": label}


def goodRows(pair: dict) -> list[dict]:
    return [row(pair, check, ENTAILMENT) for check in buildChecks(pair["prompt"], pair["rewrite"])
            if check.direction != "repeat"]


def badRows(pair: dict) -> tuple[list[dict], str | None]:
    """
    * @brief The checks of a bad pair with a label it can be sure of, or ([], why) when it gives no
    *    non-entailment row (the pair is then left out).
    """
    if not pair.get("reference"):
        return [], "no reference"
    if pair["mutation"] not in MUTATION_LABELS:
        return [], "mutation without labels"
    lostLabel, addedLabel = MUTATION_LABELS[pair["mutation"]]
    checks = buildChecks(pair["prompt"], pair["rewrite"])
    rewriteSentences = sentencesOf(pair["rewrite"])
    referenceSentences = sentencesOf(pair["reference"])
    removed = missingFrom(referenceSentences, rewriteSentences)
    inserted = set(missingFrom(rewriteSentences, referenceSentences))
    originalSentences = [normalized(check.sentence) for check in checks if check.direction == "lost"]
    brokenOriginals = {sourceSentence(sentence, originalSentences) for sentence in removed}
    if None in brokenOriginals:
        return [], "broken sentence not found in the original"
    coreSentences = set(sentencesOf(next((check.premise for check in checks if check.direction == "added"), "")))

    rows = []
    for check in checks:
        sentence = normalized(check.sentence)
        if check.direction == "lost":
            if sentence in brokenOriginals:
                label = lostLabel
            else:
                label = ENTAILMENT if sentence in rewriteSentences else SKIP
        elif check.direction == "added":
            if sentence in inserted:
                label = addedLabel
            else:
                label = ENTAILMENT if sentence in coreSentences else SKIP
        else:
            label = SKIP
        if label:
            rows.append(row(pair, check, label))
    if not any(item["label"] != ENTAILMENT for item in rows):
        return [], "no broken check with a sure label"
    return rows, None


def buildRows(pairs: list[dict]) -> tuple[list[dict], Counter, list[str]]:
    """
    * @brief Every labeled check of pairs, the bad pairs skipped by reason, and the conflicts: a (premise,
    *    hypothesis) given two labels, which are dropped. Repeats of one (premise, hypothesis, label) are kept once.
    """
    rows, skipped = [], Counter()
    for pair in pairs:
        if pair["label"] == "good":
            rows += goodRows(pair)
            continue
        pairRows, why = badRows(pair)
        if why:
            skipped[f"{why} ({pair['source']})"] += 1
        rows += pairRows
    labels = defaultdict(set)
    for item in rows:
        labels[(item["premise"], item["hypothesis"])].add(item["label"])
    conflicts = [f"{hypothesis!r}: {sorted(found)}" for (_, hypothesis), found in labels.items() if len(found) > 1]
    seen, unique = set(), []
    for item in rows:
        key = (item["premise"], item["hypothesis"], item["label"])
        if key in seen or len(labels[key[:2]]) > 1:
            continue
        seen.add(key)
        unique.append(item)
    return unique, skipped, conflicts


def printMakeUp(rows: list[dict], skipped: Counter, conflicts: list[str]):
    print(f"{len(rows)} rows")
    for split in ("train", "dev"):
        counts = Counter(item["label"] for item in rows if item["split"] == split)
        print(f"  {split:5} " + "  ".join(f"{label} {counts[label]}" for label in LABELS))
    print("non-entailment rows by mutation and direction:")
    for (mutation, direction, label), count in sorted(Counter(
            (item["mutation"], item["direction"], item["label"]) for item in rows if item["label"] != ENTAILMENT).items()):
        print(f"  {mutation:18} {direction:6} {label:13} {count}")
    print(f"bad pairs left out: {sum(skipped.values())}")
    for why, count in skipped.most_common():
        print(f"  {why:55} {count}")
    print(f"conflicting checks dropped: {len(conflicts)}")
    for conflict in conflicts[:10]:
        print(f"  {conflict}")


def agrees(top: str, label: str) -> bool:
    return top != ENTAILMENT if label == NOT_ENTAILMENT else top == label


def audit(rows: list[dict], modelName: str):
    """
    * @brief Scores the dev rows with modelName and prints, per (label, mutation), how often its top label agrees,
    *    then up to AUDIT_SAMPLES disagreeing rows per cell to read: a confident disagreement usually means a label
    *    rule is wrong.
    """
    dev = [item for item in rows if item["split"] == "dev"]
    model = makeModel(modelName)
    print(f"\nScoring {len(dev)} dev rows with {model.name}...")
    scores = model.predict([(item["premise"], item["hypothesis"]) for item in dev])
    cells = defaultdict(list)
    for item, score in zip(dev, scores):
        cells[(item["label"], item["mutation"] or "good")].append((item, score, max(score, key=score.get)))
    rng = random.Random(SEED)
    for (label, mutation), scored in sorted(cells.items()):
        agree = sum(agrees(top, label) for _, _, top in scored)
        print(f"\n{label:13} {mutation:18} agree {agree}/{len(scored)}")
        wrong = [entry for entry in scored if not agrees(entry[2], label)]
        for item, score, top in rng.sample(wrong, min(AUDIT_SAMPLES, len(wrong))):
            print(f"  [{item['direction']}] model says {top} ({score[top]:.2f})")
            print(f"    premise:    {item['premise'][:200]}")
            print(f"    hypothesis: {item['hypothesis'][:200]}")


def loadPairs(path: Path = PAIRS) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="build and print the make-up, without writing")
    parser.add_argument("--audit", action="store_true", help="also score the dev rows with the base NLI model")
    parser.add_argument("--nli-model", default=NLI_DEFAULT_MODEL, help="model for --audit")
    args = parser.parse_args()
    rows, skipped, conflicts = buildRows(loadPairs())
    printMakeUp(rows, skipped, conflicts)
    if not args.check:
        OUTPUT.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
        print(f"wrote {OUTPUT.relative_to(REPO)}")
    if args.audit:
        audit(rows, args.nli_model)


if __name__ == "__main__":
    main()
