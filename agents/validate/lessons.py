"""
The Overseer's lesson memory: short corrections the Validator is shown on its next calls, learned offline from
its mistakes on labeled pairs (scripts/overseer/oversee.py). Nothing here makes an API call: lessons are read from
config/lessons.jsonl and picked for a prompt by local word overlap, so they cost only the input tokens they add.

A lesson is a rule ("A flipped negation is a meaningful loss") and one labeled example of it. Only lessons the
Overseer kept (status "active": they fixed mistakes without making held-out results worse) are ever shown.
VALIDATOR_LESSONS=off turns them off, for an A/B run or a rollback.
"""
import json
import logging
import os
import re
from dataclasses import dataclass, field, asdict
from functools import lru_cache
from pathlib import Path

from agents.llm.tokens import localTokenCount
from agents.paths import CONFIG_DIR

logger = logging.getLogger(__name__)

#In config/, which the backend's image copies (Dockerfile), so the lessons reach production with the code
LESSONS_FILE = CONFIG_DIR / "lessons.jsonl"
LESSONS_ENV = "VALIDATOR_LESSONS"
#Most lessons added to one Validator call, and most tokens they may take together. Each lesson is a rule and a
#short example, so two fit in a few hundred tokens: about $0.00003 a call at Haiku 5.5's input price
MAX_LESSONS = 2
MAX_LESSON_TOKENS = 300
#Added to a lesson's word-overlap score when its example shares a prompt type with the prompt being judged
TYPE_MATCH_BONUS = 0.1
#Example prompts longer than this (characters) are cut, so one long example can't take the whole token budget
MAX_EXAMPLE_CHARS = 240

WORD_RE = re.compile(r"[a-z0-9']+")
#Words too common to say two prompts are about the same thing
STOP_WORDS = frozenset(
    "a an the and or but if of to in on for with at by from as is are be it this that these those i you me my "
    "your we our please can could would should will do does just about into it's".split())


@dataclass(frozen=True)
class LessonExample:
    original: str
    rewrite: str
    verdict: str  # "pass" or "fail": the right verdict, from the pair's label
    why: str


@dataclass(frozen=True)
class Lesson:
    id: str
    kind: str  # "missed-loss": the Validator passed a bad rewrite; "false-reject": it failed a good one
    group: str  # the mutation (missed-loss) or eval category (false-reject) the lesson was learned from
    rule: str
    example: LessonExample
    promptTypes: tuple[str, ...] = ()
    status: str = "candidate"  # candidate | active | retired
    sourcePairIds: tuple[str, ...] = ()
    metrics: dict = field(default_factory=dict, compare=False, hash=False)
    createdAt: str = ""

    @staticmethod
    def fromRecord(record: dict) -> "Lesson":
        return Lesson(
            id=record["id"], kind=record["kind"], group=record["group"], rule=record["rule"],
            example=LessonExample(**record["example"]),
            promptTypes=tuple(record.get("promptTypes") or ()),
            status=record.get("status", "candidate"),
            sourcePairIds=tuple(record.get("sourcePairIds") or ()),
            metrics=record.get("metrics") or {},
            createdAt=record.get("createdAt", ""),
        )

    def asRecord(self) -> dict:
        record = asdict(self)
        record["promptTypes"] = list(self.promptTypes)
        record["sourcePairIds"] = list(self.sourcePairIds)
        return record


def lessonsEnabled() -> bool:
    return os.getenv(LESSONS_ENV, "on").strip().lower() not in ("off", "0", "false", "no")


"""
* @brief Reads every lesson in a lessons file, whatever its status.
* @post
* 1. A missing file gives no lessons. A line that isn't a valid lesson is skipped with a warning, so one bad
*    hand edit can't stop the Validator.
"""
def readLessons(path: Path = LESSONS_FILE) -> list[Lesson]:
    if not path.exists():
        return []
    lessons = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            lessons.append(Lesson.fromRecord(json.loads(line)))
        except (json.JSONDecodeError, KeyError, TypeError) as error:
            logger.warning("Skipping lesson on line %d of %s: %s", number, path, error)
    return lessons


def writeLessons(lessons: list[Lesson], path: Path = LESSONS_FILE):
    path.write_text("".join(json.dumps(lesson.asRecord(), ensure_ascii=False) + "\n" for lesson in lessons),
                    encoding="utf-8")
    loadLessons.cache_clear()


#The active lessons, read once per process. Empty when VALIDATOR_LESSONS is off
@lru_cache(maxsize=4)
def loadLessons(path: Path = LESSONS_FILE) -> tuple[Lesson, ...]:
    if not lessonsEnabled():
        return ()
    return tuple(lesson for lesson in readLessons(path) if lesson.status == "active")


#The eval case a pair id belongs to: "drop-detail:haiku" and a generated variant "drop-detail:haiku~2" are both "haiku"
def baseIdOf(pairId: str) -> str:
    return pairId.split(":", 1)[-1].split("~", 1)[0]


def contentWords(text: str) -> frozenset[str]:
    return frozenset(word for word in WORD_RE.findall(text.lower()) if word not in STOP_WORDS)


def similarity(prompt: str, lesson: Lesson, promptTypes: tuple[str, ...]) -> float:
    words, lessonWords = contentWords(prompt), contentWords(lesson.example.original)
    overlap = len(words & lessonWords) / len(words | lessonWords) if words | lessonWords else 0.0
    return overlap + (TYPE_MATCH_BONUS if set(promptTypes) & set(lesson.promptTypes) else 0.0)


def clip(text: str, limit: int = MAX_EXAMPLE_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


#One lesson as the Validator reads it. withExample False gives the rule alone, for when the example won't fit
def renderLesson(lesson: Lesson, withExample: bool = True) -> str:
    line = f"- {lesson.rule}"
    if not withExample:
        return line
    example = lesson.example
    return (f"{line}\n  Example: original \"{clip(example.original)}\" -> rewrite \"{clip(example.rewrite)}\" "
            f"should {example.verdict}: {clip(example.why)}")


"""
* @brief Picks the lessons to show the Validator for one prompt.
* @post
* 1. pool defaults to the active lessons (loadLessons); the Overseer passes its own to try a candidate.
*    excludeBaseIds leaves out lessons learned from those eval cases, so a pair is never judged with its own answer.
* 2. Lessons are ranked by word overlap of the prompt with each lesson's example (Jaccard), plus TYPE_MATCH_BONUS
*    for a shared prompt type; ties keep the pool's order. A lesson's rule applies beyond its example, so the best
*    k are returned even with little overlap.
* 3. At most k lessons, together at most maxTokens on the local count. A lesson whose example doesn't fit is kept
*    as its rule alone if that fits.
* 4. A list of (lesson, withExample) is returned, ready for renderLessons.
"""
def selectLessons(prompt: str, promptTypes=(), pool=None, k: int = MAX_LESSONS,
                  maxTokens: int = MAX_LESSON_TOKENS, excludeBaseIds=()) -> list[tuple[Lesson, bool]]:
    pool = loadLessons() if pool is None else pool
    excluded = set(excludeBaseIds)
    candidates = [lesson for lesson in pool
                  if not excluded & {baseIdOf(pairId) for pairId in lesson.sourcePairIds}]
    ranked = sorted(candidates, key=lambda lesson: -similarity(prompt, lesson, tuple(promptTypes)))
    chosen, used = [], 0
    for lesson in ranked:
        if len(chosen) >= k:
            break
        for withExample in (True, False):
            tokens = localTokenCount(renderLesson(lesson, withExample))
            if used + tokens <= maxTokens:
                chosen.append((lesson, withExample))
                used += tokens
                break
    return chosen


#The lessons block for the Validator's message, or "" with none
def renderLessons(selected) -> str:
    if not selected:
        return ""
    lines = "\n".join(renderLesson(lesson, withExample) for lesson, withExample in selected)
    return ("Lessons from mistakes made on past checks. Apply each one only where it fits this pair:\n"
            f"<lessons>\n{lines}\n</lessons>\n\n")
