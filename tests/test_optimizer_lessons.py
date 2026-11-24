"""
Offline tests for the Optimizer's lessons (agents/rewrite/lessons.py): the seeded file, how lessons are picked for a
prompt, and that they reach the Optimizer's message. No API calls.
"""
import pytest
from agents.analysis.prompt_types import detectPromptTypes
from agents.llm.tokens import localTokenCount
from agents.rewrite import lessons as optimizerLessons
from agents.rewrite import optimizer
from agents.rewrite.lessons import (MAX_OPTIMIZER_LESSON_TOKENS, readLessons, renderOptimizerLessons,
                                    selectOptimizerLessons)

DEBUGGING = ("My Express server returns 500 on /api/users. The handler is registered and the database is up. "
             "Why does it fail in production?")


@pytest.fixture(autouse=True)
def freshLessons():
    optimizerLessons.loadOptimizerLessons.cache_clear()
    yield
    optimizerLessons.loadOptimizerLessons.cache_clear()


#Every seeded lesson is valid, active, learned from judged failures, and fits the token budget with its example
def test_seeded_lessons_are_well_formed():
    seeded = readLessons(optimizerLessons.OPTIMIZER_LESSONS_FILE)
    assert len(seeded) >= 3
    assert len({lesson.id for lesson in seeded}) == len(seeded)
    for lesson in seeded:
        assert lesson.status == "active" and lesson.kind == "meaning-lost"
        assert lesson.sourcePairIds and lesson.promptTypes
        assert lesson.example.verdict == "fail"
        assert localTokenCount(optimizerLessons.renderOptimizerLesson(lesson)) <= MAX_OPTIMIZER_LESSON_TOKENS

#A lesson that fits the prompt is picked first, and one that fits nothing isn't sent at all
def test_selectOptimizerLessons_picks_what_fits():
    picked = selectOptimizerLessons(DEBUGGING, detectPromptTypes(DEBUGGING))
    assert picked and picked[0][0].group == "observation-dropped"
    assert selectOptimizerLessons("Write a haiku about autumn leaves.",
                                  detectPromptTypes("Write a haiku about autumn leaves.")) == []

def test_lessons_can_be_turned_off(monkeypatch):
    monkeypatch.setenv(optimizerLessons.OPTIMIZER_LESSONS_ENV, "off")
    assert selectOptimizerLessons(DEBUGGING, detectPromptTypes(DEBUGGING)) == []

#The picked lessons go in the message before the prompt, never in the cached system prompt
def test_lessons_reach_the_message_not_the_system_prompt():
    picked = selectOptimizerLessons(DEBUGGING, detectPromptTypes(DEBUGGING))
    message = optimizer.buildUserMessage(DEBUGGING, [], lessons=picked)
    block = renderOptimizerLessons(picked)
    assert block and block in message
    assert message.index("<lessons>") < message.index(optimizer.PROMPT_HEADER)
    assert picked[0][0].rule not in optimizer.OPTIMIZER_SYSTEM_PROMPT
    assert "<lessons>" not in optimizer.buildUserMessage(DEBUGGING, [])
