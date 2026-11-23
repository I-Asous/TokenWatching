"""
Offline unit tests for style requirements (agents/analysis/style.py). No API calls.
Skipped if the spaCy model en_core_web_sm isn't installed.
"""
import pytest
from agents.audit.auditor import loadNlp
from agents.analysis.style import findStyle, describeStyle, findDroppedStyle

pytestmark = pytest.mark.skipif(loadNlp() is None, reason="spaCy model en_core_web_sm is not installed")

TONE_REPEAT = ("Write a cover letter for a marketing role. Keep the tone professional. "
               "Make sure it sounds polished and businesslike. Don't be too casual.")

def requirements(prompt: str) -> list[tuple[str, str, bool, int]]:
    return [(found.family, found.group, found.negated, found.sentences) for found in findStyle(prompt)]

#One requirement per group, with how many sentences asked for it and whether it was negated
def test_findStyle_groups_repeats():
    assert requirements(TONE_REPEAT) == [("tone", "professional", False, 2), ("tone", "casual", True, 1)]

@pytest.mark.parametrize("prompt, expected", [
    ("Keep it short. It shouldn't be long.", [("length", "short", False, 2)]),
    ("Use plain language. Avoid jargon and keep the wording simple.", [("wording", "plain", False, 2)]),
    ("Explain recursion. Use bullet points. Format it as a bulleted list.", [("format", "bullets", False, 2)]),
    ("Write a radio ad. The audience is families with young kids. It's for parents with small children.",
     [("audience", "parents", False, 2), ("audience", "kids", False, 2)]),
    ("Write a 300-word cover letter for a junior data analyst job, professional but warm.",
     [("tone", "professional", False, 1), ("tone", "friendly", False, 1)]),
    ("Write a short intro and a detailed conclusion.", [("length", "short", False, 1), ("length", "short", True, 1)]),
    ("Summarize it briefly in a friendly tone.", [("tone", "friendly", False, 1), ("length", "short", False, 1)]),
    ("Explain TCP to a beginner.", [("audience", "beginners", False, 1)]),
])
def test_findStyle_finds(prompt, expected):
    assert requirements(prompt) == expected

#Words that aren't about the answer: backstory, the person's own message or material, content, exact limits
@pytest.mark.parametrize("prompt", [
    "It's been a really long week, haha. Write a one-page policy brief on reducing food waste.",
    "Quick question, if you don't mind: what's the difference between encryption at rest and in transit?",
    "Hi there, I hope you don't mind me reaching out with this slightly long request.",
    "My kids are driving me crazy. What can I cook tonight?",
    "Make a packing list for staying warm on a winter trip to Oslo.",
    "What is the fastest way to learn basic conversational Spanish?",
    "Write a summary of my long email.",
    "Give me a list of fun things to do in Chicago.",
    "Turn these bullet points into an email.",
    "Please write queries for our `orders` table.",
    "Make it clear that refunds take 5 days.",
    "Make sure every key is no shorter than 32 characters.",
    "That would be so fun, thank you!!",
])
def test_findStyle_ignores(prompt):
    assert findStyle(prompt) == []

def test_findStyle_skips_non_english():
    assert findStyle("Escribe un correo corto y profesional para mi jefe, por favor.") == []

#One line per family, the prompt's own words, and a repeat said as one
def test_describeStyle():
    assert describeStyle(TONE_REPEAT) == [
        "tone: professional / polished / businesslike (asked 2 times, once is enough); not casual"]
    assert describeStyle("Explain TCP to a beginner. Keep it short. It shouldn't be long.") == [
        "length: short / not long (asked 2 times, once is enough)", "audience: beginner"]

#Merging the words of one group passes, and so does a terse rewrite
@pytest.mark.parametrize("original, rewrite", [
    (TONE_REPEAT, "Write a professional cover letter for a marketing role. Don't be too casual."),
    (TONE_REPEAT, "Write a cover letter for a marketing role. Tone: polished, not casual."),
    ("Explain TCP to a beginner. Keep it short. It shouldn't be long.", "Explain TCP briefly for beginners."),
    ("Use plain language. Avoid jargon and keep the wording simple.", "No jargon."),
    ("Write a radio ad. The audience is families with young kids. It's for parents with small children.",
     "Write a radio ad for parents of young kids."),
])
def test_findDroppedStyle_allows_merges(original, rewrite):
    assert findDroppedStyle(original, rewrite) == []

@pytest.mark.parametrize("original, rewrite, expected", [
    (TONE_REPEAT, "Write a cover letter for a marketing role. Not casual.", 'tone dropped: "professional / polished'),
    (TONE_REPEAT, "Write a professional, casual cover letter for a marketing role.",
     'tone flipped to the opposite: "not casual"'),
    ("Keep it short. Explain TCP.", "Explain TCP. Make it detailed.", 'length flipped to the opposite: "short"'),
    ("Explain TCP to a beginner.", "Explain TCP.", 'audience dropped: "beginner"'),
    ("Summarize the report. Use bullet points.", "Summarize the report.", 'format dropped: "bullet"'),
    ("Write a short intro and a detailed conclusion.", "Write a short intro and conclusion.",
     'length dropped: "detailed"'),
])
def test_findDroppedStyle_reports(original, rewrite, expected):
    reasons = findDroppedStyle(original, rewrite)
    assert len(reasons) == 1 and reasons[0].startswith(expected)

def test_findDroppedStyle_unchanged_rewrite():
    assert findDroppedStyle(TONE_REPEAT, TONE_REPEAT) == []
