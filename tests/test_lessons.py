"""
Offline tests for the Overseer's lesson memory (agents/validate/lessons.py) and how the Validator reads it. No API calls.
"""
import json
import pytest
from agents.validate import lessons
from agents.validate.lessons import Lesson, LessonExample, selectLessons, renderLessons, readLessons, loadLessons
from agents.validate.validator import buildUserMessage


def makeLesson(lessonId="l1", original="Write a haiku about autumn leaves.", rewrite="Write a haiku about autumn.",
               status="active", promptTypes=("creative",), sourcePairIds=("drop-detail:haiku",),
               rule="A dropped detail is a meaningful loss.") -> Lesson:
    return Lesson(id=lessonId, kind="missed-loss", group="drop-detail", rule=rule,
                  example=LessonExample(original=original, rewrite=rewrite, verdict="fail", why="leaves dropped"),
                  promptTypes=promptTypes, status=status, sourcePairIds=sourcePairIds)


@pytest.fixture
def lessonsFile(tmp_path, monkeypatch):
    def write(*items: Lesson, extra: str = ""):
        path = tmp_path / "lessons.jsonl"
        path.write_text("".join(json.dumps(item.asRecord()) + "\n" for item in items) + extra, encoding="utf-8")
        loadLessons.cache_clear()
        return path
    monkeypatch.delenv(lessons.LESSONS_ENV, raising=False)
    yield write
    loadLessons.cache_clear()


def test_lesson_round_trips_through_its_record():
    lesson = makeLesson()
    assert Lesson.fromRecord(json.loads(json.dumps(lesson.asRecord()))) == lesson


def test_loadLessons_returns_only_active_ones(lessonsFile):
    path = lessonsFile(makeLesson("a"), makeLesson("b", status="retired"), makeLesson("c", status="candidate"))
    assert [lesson.id for lesson in loadLessons(path)] == ["a"]


def test_missing_file_gives_no_lessons(tmp_path):
    assert readLessons(tmp_path / "none.jsonl") == []


def test_bad_line_is_skipped(lessonsFile):
    path = lessonsFile(makeLesson("a"), extra="{not json}\n")
    assert [lesson.id for lesson in readLessons(path)] == ["a"]


@pytest.mark.parametrize("value", ["off", "0", "false", "OFF"])
def test_lessons_can_be_turned_off(lessonsFile, monkeypatch, value):
    path = lessonsFile(makeLesson("a"))
    monkeypatch.setenv(lessons.LESSONS_ENV, value)
    assert loadLessons(path) == ()


def test_selectLessons_ranks_by_word_overlap():
    near = makeLesson("near", original="Write a haiku about autumn leaves falling.")
    far = makeLesson("far", original="Summarize this quarterly revenue report for investors.", promptTypes=())
    chosen = selectLessons("Write a haiku about autumn rain.", pool=[far, near], k=1)
    assert [lesson.id for lesson, _ in chosen] == ["near"]


def test_selectLessons_type_match_breaks_a_tie():
    plain = makeLesson("plain", original="Fix the login bug.", promptTypes=())
    typed = makeLesson("typed", original="Fix the login bug.", promptTypes=("code",))
    chosen = selectLessons("Fix the login bug.", promptTypes=("code",), pool=[plain, typed], k=1)
    assert chosen[0][0].id == "typed"


def test_selectLessons_caps_count_and_tokens():
    pool = [makeLesson(f"l{n}") for n in range(5)]
    assert len(selectLessons("Write a haiku.", pool=pool, k=2)) == 2
    #Room for a rule but not its example: the rule alone is kept
    ruleOnly = selectLessons("Write a haiku.", pool=pool[:1], k=1, maxTokens=15)
    assert ruleOnly == [(pool[0], False)]
    assert selectLessons("Write a haiku.", pool=pool, maxTokens=1) == []


def test_selectLessons_leaves_out_a_pairs_own_lesson():
    own = makeLesson("own", sourcePairIds=("drop-detail:haiku",))
    other = makeLesson("other", sourcePairIds=("drop-detail:essay",))
    chosen = selectLessons("Write a haiku.", pool=[own, other], excludeBaseIds=("haiku",))
    assert [lesson.id for lesson, _ in chosen] == ["other"]


def test_selectLessons_with_an_empty_pool_selects_nothing():
    assert selectLessons("Write a haiku.", pool=[]) == []


def test_validator_message_has_the_lessons_before_the_prompts():
    lesson = makeLesson()
    message = buildUserMessage("Original text.", "Rewrite text.", lessons=[(lesson, True)])
    assert "<lessons>" in message and lesson.rule in message and "should fail" in message
    assert message.index("</lessons>") < message.index("<original>")


def test_validator_message_without_lessons_is_unchanged():
    assert buildUserMessage("A.", "B.") == buildUserMessage("A.", "B.", lessons=())
    assert "<lessons>" not in buildUserMessage("A.", "B.")
    assert renderLessons([]) == ""


def test_long_example_is_clipped():
    lesson = makeLesson(original="word " * 200)
    rendered = renderLessons([(lesson, True)])
    assert len(rendered) < 1000 and "..." in rendered
