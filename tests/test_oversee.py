"""
Offline tests for the Overseer's loop (scripts/overseer/oversee.py). The Validator is faked, so no API calls are made.
"""
from anthropic import APIConnectionError
import httpx
import pytest
from scripts.overseer import oversee
from scripts.overseer.oversee import Evaluator, VerdictCache, runLoop, splitPairs, mistakeGroups, draftLesson


def pair(pairId, label, rejected, mutation=None, category="filler", prompt=None):
    baseId = pairId.split(":", 1)[1]
    return {"id": pairId, "baseId": baseId, "label": label, "mutation": mutation, "category": category,
            "prompt": prompt or f"Write a short note about {baseId}.", "rewrite": f"Note about {baseId}." if label == "good" else f"Note about {baseId}, in French.",
            "promptTypes": [], "validator": {"passed": not rejected, "costUsd": 0.0001}}


#Bases picked so both splits have pairs: the hash decides, so the test finds them instead of guessing
def basesBySplit(count: int):
    train, held = [], []
    n = 0
    while len(train) < count or len(held) < count:
        name = f"case{n}"
        (held if oversee.inHeldOut(name) else train).append(name)
        n += 1
    return train[:count], held[:count]


class FakeValidator:
    """Rejects bad pairs when told to, depending on the lessons it's shown."""

    def __init__(self, fixesWithLesson=True, breaksGood=False, fail=False):
        self.fixesWithLesson = fixesWithLesson
        self.breaksGood = breaksGood
        self.fail = fail
        self.calls = 0

    def __call__(self, item, selected):
        self.calls += 1
        if self.fail:
            raise APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
        if item["label"] == "bad":
            rejected = bool(selected) and self.fixesWithLesson
        else:
            rejected = bool(selected) and self.breaksGood
        return {"passed": not rejected, "score": 4 if rejected else 10, "reason": "", "costUsd": 0.0001}


def dataset():
    train, held = basesBySplit(4)
    pairs = [pair(f"add-requirement:{name}", "bad", False, mutation="add-requirement") for name in train]
    pairs += [pair(f"add-requirement:{name}", "bad", name != held[0], mutation="add-requirement") for name in held]
    pairs += [pair(f"good:{name}", "good", False) for name in train + held]
    return pairs


def evaluator(validate, maxCalls=1000, budget=10.0, cache=None):
    return Evaluator(validate, cache or VerdictCache(None), maxCalls, budget, 0.0001)


def test_split_keeps_a_base_together():
    pairs = dataset()
    train, held = splitPairs(pairs)
    assert {p["baseId"] for p in train}.isdisjoint({p["baseId"] for p in held})
    assert train and held


def test_mistakes_are_grouped_by_mutation_and_category():
    pairs = [pair("drop-detail:a", "bad", False, mutation="drop-detail"),
             pair("drop-detail:b", "bad", False, mutation="drop-detail"),
             pair("good:c", "good", True, category="duplicates"),
             pair("good:d", "good", False)]
    verdicts = {p["id"]: oversee.savedRejected(p) for p in pairs}
    groups = mistakeGroups(pairs, verdicts)
    assert [(key, len(items)) for key, items in groups] == [
        (("missed-loss", "drop-detail"), 2), (("false-reject", "duplicates"), 1)]


def test_draftLesson_uses_the_shortest_unused_example_and_no_model():
    pairs = [pair("drop-detail:a", "bad", False, mutation="drop-detail", prompt="A much longer prompt " * 5),
             pair("drop-detail:b", "bad", False, mutation="drop-detail", prompt="Short.")]
    lesson = draftLesson("missed-loss", "drop-detail", pairs, set(), "2026-11-17", 1)
    assert lesson.sourcePairIds == ("drop-detail:b",)
    assert lesson.rule == oversee.MUTATION_LESSONS["drop-detail"]
    assert lesson.example.verdict == "fail"
    again = draftLesson("missed-loss", "drop-detail", pairs, {"drop-detail:b"}, "2026-11-17", 2)
    assert again.sourcePairIds == ("drop-detail:a",)
    assert draftLesson("missed-loss", "drop-detail", pairs, {"drop-detail:a", "drop-detail:b"}, "d", 3) is None


def test_a_lesson_that_fixes_mistakes_is_kept_and_meets_the_goal():
    validate = FakeValidator()
    lessons, report = runLoop(dataset(), [], evaluator(validate), today="2026-11-17")
    assert [lesson.status for lesson in lessons] == ["active"]
    assert report["lessonsKept"] == 1
    assert report["finalHeldOut"]["catchRate"] == 1.0
    assert report["stopReason"] == "goals met"
    assert lessons[0].metrics["groupMistakesAfter"] < lessons[0].metrics["groupMistakesBefore"]


def test_a_lesson_that_raises_false_alarms_is_retired():
    validate = FakeValidator(breaksGood=True)
    lessons, report = runLoop(dataset(), [], evaluator(validate), today="2026-11-17")
    assert [lesson.status for lesson in lessons] == ["retired"]
    assert report["lessonsKept"] == 0
    assert report["stopReason"] == "no mistake group left to learn from"


def test_a_lesson_that_fixes_nothing_is_retired():
    lessons, _ = runLoop(dataset(), [], evaluator(FakeValidator(fixesWithLesson=False)), today="2026-11-17")
    assert [lesson.status for lesson in lessons] == ["retired"]


def test_budget_stops_the_loop_before_any_call():
    validate = FakeValidator()
    lessons, report = runLoop(dataset(), [], evaluator(validate, maxCalls=2), today="2026-11-17")
    assert validate.calls == 0
    assert lessons == []
    assert report["stopReason"] == "budget"


def test_goals_already_met_make_no_calls():
    pairs = [pair("good:a", "good", False), pair("drop-detail:b", "bad", True, mutation="drop-detail")]
    validate = FakeValidator()
    _, report = runLoop(pairs, [], evaluator(validate), today="2026-11-17")
    assert validate.calls == 0 and report["stopReason"] == "goals met"


#A later run re-judges every pair once under the active lessons; after that, an unchanged loop costs nothing
def test_an_unchanged_loop_is_served_from_the_cache(tmp_path):
    path = tmp_path / "cache.sqlite"
    first = FakeValidator()
    lessons, _ = runLoop(dataset(), [], evaluator(first, cache=VerdictCache(path)), today="2026-11-17")
    assert first.calls > 0
    second = FakeValidator()
    lessons, report = runLoop(dataset(), lessons, evaluator(second, cache=VerdictCache(path)), today="2026-11-17")
    assert report["finalHeldOut"]["catchRate"] == 1.0
    third = FakeValidator()
    _, report = runLoop(dataset(), lessons, evaluator(third, cache=VerdictCache(path)), today="2026-11-17")
    assert third.calls == 0
    assert report["cachedCalls"] > 0 and report["liveCalls"] == 0


def test_failed_calls_give_no_verdict_and_are_not_cached(tmp_path):
    path = tmp_path / "cache.sqlite"
    validate = FakeValidator(fail=True)
    lessons, report = runLoop(dataset(), [], evaluator(validate, cache=VerdictCache(path)), today="2026-11-17")
    assert report["failedCalls"] == validate.calls > 0
    assert lessons[0].status == "retired"
    assert VerdictCache(path).db.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0] == 0


def test_read_only_cache_never_creates_a_file(tmp_path):
    path = tmp_path / "cache.sqlite"
    cache = VerdictCache(path, readOnly=True)
    cache.put("key", {"passed": True})
    assert cache.get("key") == {"passed": True}
    assert not path.exists()


def test_a_pair_never_sees_its_own_lesson():
    train, held = basesBySplit(3)
    pairs = [pair(f"drop-detail:{name}", "bad", False, mutation="drop-detail") for name in train + held]
    seen = []
    def validate(item, selected):
        seen.append((item["baseId"], [p for lesson, _ in selected for p in lesson.sourcePairIds]))
        return {"passed": True, "costUsd": 0}
    runLoop(pairs, [], evaluator(validate), today="2026-11-17")
    assert seen and all(not any(source.endswith(base) for source in sources) for base, sources in seen)


@pytest.mark.parametrize("before,after,ok", [
    ({"catchRate": 0.8, "falseAlarmRate": 0.05}, {"catchRate": 0.8, "falseAlarmRate": 0.05}, True),
    ({"catchRate": 0.8, "falseAlarmRate": 0.05}, {"catchRate": 0.75, "falseAlarmRate": 0.0}, False),
    ({"catchRate": 0.8, "falseAlarmRate": 0.05}, {"catchRate": 0.9, "falseAlarmRate": 0.06}, False),
])
def test_notWorse(before, after, ok):
    assert oversee.notWorse(after, before) is ok


#A generated pair has no saved verdict, so it's judged (without lessons) before the loop starts
def test_generated_pairs_are_judged_before_the_loop():
    pairs = dataset()
    generated = pair("add-requirement:extra~2", "bad", False, mutation="add-requirement")
    del generated["validator"]
    validate = FakeValidator()
    _, report = runLoop(pairs + [generated], [], evaluator(validate), today="2026-11-17")
    assert validate.calls > 0
    assert report["iterations"], "the loop still ran after judging it"


class FlakyValidator(FakeValidator):
    """Fixes bad pairs with a lesson on its first look at a request only: a lucky sample that doesn't repeat."""

    def __init__(self):
        super().__init__()
        self.seen = set()

    def __call__(self, item, selected):
        first = (item["id"], bool(selected)) not in self.seen
        self.seen.add((item["id"], bool(selected)))
        verdict = super().__call__(item, selected)
        if item["label"] == "bad" and selected and not first:
            verdict = {**verdict, "passed": True}
        return verdict


def test_confirm_drops_a_lesson_that_only_helped_once():
    lessons, report = runLoop(dataset(), [], evaluator(FlakyValidator()), today="2026-11-17", confirm=True)
    assert [lesson.status for lesson in lessons] == ["retired"]
    assert lessons[0].metrics["confirmed"] is False


def test_confirm_keeps_a_lesson_that_holds():
    lessons, _ = runLoop(dataset(), [], evaluator(FakeValidator()), today="2026-11-17", confirm=True)
    assert [lesson.status for lesson in lessons] == ["active"]
    assert lessons[0].metrics["confirmed"] is True


def test_active_lesson_cap_stops_new_lessons():
    existing, _ = runLoop(dataset(), [], evaluator(FakeValidator()), today="2026-11-17")
    #Make the goal unreachable so only the cap can stop it
    _, report = runLoop(dataset(), existing, evaluator(FakeValidator()), today="2026-11-18", goalCatch=1.01,
                        maxActive=1)
    assert report["stopReason"] == "active lesson cap"


def test_audit_retires_a_lesson_the_held_out_pairs_do_better_without():
    existing, _ = runLoop(dataset(), [], evaluator(FakeValidator()), today="2026-11-17")
    #This Validator, shown any lesson, catches nothing more and fails good rewrites: the lesson only hurts
    harmful = FakeValidator(fixesWithLesson=False, breaksGood=True)
    lessons, report = runLoop(dataset(), existing, evaluator(harmful), today="2026-11-18", audit=True,
                              maxIterations=0)
    assert report["audit"]["retired"] is True
    assert lessons[0].status == "retired" and lessons[0].metrics["auditedAt"] == "2026-11-18"
    assert report["lessonsRetiredByAudit"] == 1


def test_audit_keeps_a_lesson_that_helps():
    existing, _ = runLoop(dataset(), [], evaluator(FakeValidator()), today="2026-11-17")
    lessons, report = runLoop(dataset(), existing, evaluator(FakeValidator()), today="2026-11-18", audit=True)
    assert report["audit"]["retired"] is False
    assert lessons[0].status == "active" and lessons[0].metrics["auditedAt"] == "2026-11-18"


def test_guards_pass_on_a_clean_run_and_block_failures():
    _, report = runLoop(dataset(), [], evaluator(FakeValidator()), today="2026-11-17")
    assert report["autoMergeOk"] is True and report["guards"] == []
    _, report = runLoop(dataset(), [], evaluator(FakeValidator(fail=True)), today="2026-11-17")
    assert report["autoMergeOk"] is False
    assert any("calls failed" in problem for problem in report["guards"])


def test_guard_blocks_worse_held_out_results():
    report = {"startHeldOut": {"catchRate": 0.9, "falseAlarmRate": 0.0, "errors": 0},
              "finalHeldOut": {"catchRate": 0.8, "falseAlarmRate": 0.0, "errors": 0},
              "liveCalls": 10, "failedCalls": 0, "stopReason": "goals met"}
    assert any("got worse" in problem for problem in oversee.guardProblems(report))


def test_markdown_report_says_whether_it_merges():
    _, report = runLoop(dataset(), [], evaluator(FakeValidator()), today="2026-11-17")
    text = oversee.renderMarkdown(report)
    assert "| Catch rate" in text and "safe to merge" in text
    report = {**report, "autoMergeOk": False, "guards": ["2 of 10 Validator calls failed"]}
    assert "not merged automatically: 2 of 10" in oversee.renderMarkdown(report)


def test_generateDaily_shares_the_pairs_across_kinds(monkeypatch, tmp_path):
    from scripts.overseer import tools as overseer_tools  # pylint: disable=import-outside-toplevel
    calls = []
    def fake(kind, n, seed, out, records):
        calls.append((kind, n))
        return {"made": n if kind != "make-required" else 0}
    monkeypatch.setattr(overseer_tools, "generatePairs", fake)
    made = oversee.generateDaily(7, tmp_path / "extra.jsonl", tmp_path / "records.jsonl")
    assert [kind for kind, _ in calls] == [*oversee.MUTATION_LESSONS, "good"]
    assert sum(made.values()) == 6 and made["make-required"] == 0
