"""
Lessons for the Optimizer: short rules learned from rewrites the eval's judge found changed a prompt's meaning, shown
in the Optimizer's message for prompts they fit. scripts/overseer/tools.listOptimizerMistakes groups those failures
(the MCP server's list_optimizer_mistakes), and a group that keeps recurring becomes a lesson here.

Same format and selection as the Validator's lessons (agents/validate/lessons.py: a rule plus one example, picked by
word overlap and prompt type), in their own file with their own switch, so either set can change or be turned off
without touching the other. No API call: they're picked locally and cost only the input tokens they add.
OPTIMIZER_LESSONS=off turns them off, for an A/B run or a rollback.
"""
import os
from functools import lru_cache
from pathlib import Path

from agents.paths import CONFIG_DIR
from agents.validate.lessons import Lesson, clip, readLessons, selectLessons, similarity

#In config/, which the backend's image copies (Dockerfile), like the Validator's lessons
OPTIMIZER_LESSONS_FILE = CONFIG_DIR / "optimizer-lessons.jsonl"
OPTIMIZER_LESSONS_ENV = "OPTIMIZER_LESSONS"
#Most lessons in one Optimizer message and most tokens they may take together. Every turn resends the message, so
#this is kept below the Validator's budget
MAX_OPTIMIZER_LESSONS = 2
MAX_OPTIMIZER_LESSON_TOKENS = 250
#Least relevance (validate.lessons.similarity: word overlap plus TYPE_MATCH_BONUS for a shared prompt type) for a
#lesson to be shown. Unlike the Validator's, which always shows its best two, a lesson that doesn't fit the prompt
#isn't sent: it would cost tokens on every turn and only make the rewrite more timid. Tune on real runs
MIN_RELEVANCE = 0.05


def optimizerLessonsEnabled() -> bool:
    return os.getenv(OPTIMIZER_LESSONS_ENV, "on").strip().lower() not in ("off", "0", "false", "no")


#The active lessons, read once per process. Empty when OPTIMIZER_LESSONS is off
@lru_cache(maxsize=4)
def loadOptimizerLessons(path: Path = OPTIMIZER_LESSONS_FILE) -> tuple[Lesson, ...]:
    if not optimizerLessonsEnabled():
        return ()
    return tuple(lesson for lesson in readLessons(path) if lesson.status == "active")


"""
* @brief Picks the lessons to show the Optimizer for one prompt.
* @post
* 1. pool defaults to the active lessons (loadOptimizerLessons).
* 2. Only lessons with at least MIN_RELEVANCE (word overlap with the lesson's example, plus a bonus for a shared prompt
*    type) are considered; of those, validate.lessons.selectLessons picks at most MAX_OPTIMIZER_LESSONS within
*    MAX_OPTIMIZER_LESSON_TOKENS, best first.
* 3. A list of (lesson, withExample) is returned, ready for renderOptimizerLessons; empty when none fits.
"""
def selectOptimizerLessons(prompt: str, promptTypes=(), pool=None) -> list[tuple[Lesson, bool]]:
    pool = loadOptimizerLessons() if pool is None else pool
    relevant = [lesson for lesson in pool if similarity(prompt, lesson, tuple(promptTypes)) >= MIN_RELEVANCE]
    return selectLessons(prompt, promptTypes, pool=relevant, k=MAX_OPTIMIZER_LESSONS,
                         maxTokens=MAX_OPTIMIZER_LESSON_TOKENS)


#One lesson as the Optimizer reads it: the rule, and the rewrite that broke it
def renderOptimizerLesson(lesson: Lesson, withExample: bool = True) -> str:
    line = f"- {lesson.rule}"
    if not withExample:
        return line
    example = lesson.example
    return (f"{line}\n  Example: \"{clip(example.original)}\" was cut to \"{clip(example.rewrite)}\", which lost: "
            f"{clip(example.why)}")


#The lessons block for the Optimizer's message, or "" with none
def renderOptimizerLessons(selected) -> str:
    if not selected:
        return ""
    lines = "\n".join(renderOptimizerLesson(lesson, withExample) for lesson, withExample in selected)
    return ("Lessons from earlier rewrites that changed a prompt's meaning. Apply each only where it fits this "
            f"prompt:\n<lessons>\n{lines}\n</lessons>\n\n")
