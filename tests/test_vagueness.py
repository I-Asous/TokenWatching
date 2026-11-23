"""
Offline unit tests for vagueness detection (agents/analysis/vagueness.py). No API calls.
Skipped if the spaCy model en_core_web_sm isn't installed.
"""
import pytest
from agents.audit.auditor import loadNlp
from agents.analysis.vagueness import (SLOT_POINTS, REFERENCE_POINTS, WORD_POINTS, MAX_QUESTIONS,
                              findVagueness, findOptionalMarkers, findDroppedOptions, hasAttachedInput)

pytestmark = pytest.mark.skipif(loadNlp() is None, reason="spaCy model en_core_web_sm is not installed")

def signals(prompt: str) -> list[tuple[str, str]]:
    return [(signal.kind, signal.phrase) for signal in findVagueness(prompt).signals]

#Specific prompts score 0, so the questions only show up when they're needed
@pytest.mark.parametrize("prompt", [
    "Could you please write a 150-word product description for a steel water bottle, friendly tone, as 3 bullet points?",
    "Explain the difference between TCP and UDP to a beginner in 3 sentences.",
    "Write a Python function that returns the nth Fibonacci number.",
    "Rank these laptops by battery life: MacBook Air, Dell XPS 13, ThinkPad X1.",
    "Refactor utils.py to remove the duplicated parsing logic.",
    "Write a SQL query that returns the 10 newest orders from the orders table.",
    "Translate \"good morning\" to French.",
    "Please write a haiku about autumn leaves.",
    "Sort these reviews into positive and negative: great, awful, fine, loved it.",
    "Fix this:\n```python\ndef add(a, b): return a - b\n```\nIt returns -1 for add(1, 2) instead of 3.",
    "What is the capital of France?",
    "Write an email to my boss asking for Friday off.",
])
def test_specific_prompts_are_clear(prompt):
    report = findVagueness(prompt)
    assert report.score == 0, report.signals
    assert report.level == "clear" and report.questions == []

#Each task class has its own missing slot
@pytest.mark.parametrize("prompt, phrase", [
    ("Fix the login bug.", "what goes wrong"),
    ("Write a function that checks passwords.", "which language"),
    ("Write a blog post about remote work for developers.", "length or format"),
    ("Write a 500-word article about remote work.", "audience"),
    ("Improve my cover letter: I am a data analyst with five years of experience in SQL and Tableau.", "what to improve"),
    ("Translate this paragraph: the quick brown fox jumps over the lazy dog again.", "target"),
    ("Compare React and Vue.", "criteria"),
    ("Recommend a laptop.", "criteria"),
    ("Classify the following: great, awful, fine.", "categories"),
    ("Can you help me with my essay?", "what to do with my essay"),
])
def test_missing_slots(prompt, phrase):
    assert ("missing slot", phrase) in signals(prompt)

#A slot that's filled anywhere in the prompt isn't missing
@pytest.mark.parametrize("prompt", [
    "Fix the login bug. It throws a 500 error when the password has a space.",
    "Improve the code for readability.",
    "Make the intro shorter.",
    "Compare React and Vue for a small app.",
])
def test_filled_slots(prompt):
    assert not any(kind == "missing slot" and phrase != "what to fix" for kind, phrase in signals(prompt))

#Pointers with nothing attached are empty references; attached input or an earlier mention fills them
def test_empty_references():
    assert ("empty reference", "it") in signals("Make it better.")
    assert ("empty reference", "my essay") in signals("Proofread my essay.")
    assert ("empty reference", "these reviews") in signals("Classify these reviews.")
    assert ("empty reference", "the data") in signals("Clean the data.") #spaCy lemmatizes data -> datum
    assert not any(kind == "empty reference" for kind, _ in signals("Write a poem about the sea and make it short."))
    assert not any(kind == "empty reference" for kind, _ in signals("Proofread my essay: the cat sat on the mat all day long again."))
    assert not any(kind == "empty reference" for kind, _ in signals("Write my bio for the website."))

#"Fix this." is one gap: the empty "this" already asks what to fix
#A file attached alongside the prompt is what "fix this" / "my essay" points to, so neither is asked about
def test_attached_files_fill_empty_references():
    for prompt in ("Fix this.", "Proofread my essay."):
        report = findVagueness(prompt, hasAttachments=True)
        assert not any(signal.kind == "empty reference" for signal in report.signals)
        assert not any(signal.phrase == "what to fix" for signal in report.signals)
    assert any(signal.kind == "empty reference" for signal in findVagueness("Fix this.").signals)

def test_fix_this_is_not_counted_twice():
    phrases = [phrase for _, phrase in signals("Fix this.")]
    assert "this" in phrases and "what to fix" not in phrases

#Judgement words count unless a standard follows, or they're politeness
def test_judgement_words():
    assert ("judgement word", "better") in signals("Make the intro better.")
    assert not any(kind == "judgement word" for kind, _ in signals("Make it cleaner, i.e. no nested ifs."))
    assert not any(kind == "judgement word" for kind, _ in signals("It would be amazing if the names sounded cozy."))

#Fuzzy amounts count unless the sentence has a number; length words are one wish, however often repeated
def test_fuzzy_amounts():
    assert ("fuzzy amount", "a few") in signals("Add a few examples.")
    assert not any(kind == "fuzzy amount" for kind, _ in signals("Add a few examples, at most 3."))
    assert not any(kind == "fuzzy amount" for kind, _ in signals("Write a short story about a dragon for kids, 300 words."))
    lengths = [phrase for kind, phrase in signals("Give me a quick summary. Make it short, nothing too long or detailed.") if kind == "fuzzy amount"]
    assert lengths == ["quick, short, long, detailed"]

#Request verbs with two readings are ambiguous; the same word describing something isn't
def test_ambiguous_words():
    assert ("ambiguous word", "test") in signals("Clean the data and test it.")
    assert ("ambiguous word", "Clean") in signals("Clean the data and test it.") #tagged as an adjective
    assert not any(kind == "ambiguous word" for kind, _ in signals("Write a Python function that checks passwords."))

#"or" between tasks and "anything else you think is relevant" leave the scope open
def test_open_scope():
    assert ("open scope", "fix or rewrite") in signals("Fix the login bug or rewrite the auth module.")
    assert ("open scope", "anything else you think is relevant") in signals("Add tests. Add anything else you think is relevant.")

#Score follows the weights, questions are ordered by points (material first) and capped, and a direction
#question that quotes a judgement word replaces that word's own question
def test_score_and_questions():
    report = findVagueness("Make it better.")
    assert report.score == SLOT_POINTS + REFERENCE_POINTS + WORD_POINTS
    assert report.level == "vague"
    assert report.questions == ['What does "it" refer to? Paste it or name it.',
                                'What should "better" mean here: shorter, clearer, faster, or something else?']
    many = findVagueness("Clean the data and test it, make it better and add some stuff, a few things, etc.")
    assert len(many.questions) == MAX_QUESTIONS

#Each question offers options that fit what the task is about
@pytest.mark.parametrize("prompt, expected", [
    ("Review my PR.", "What should I look for in the PR: bugs, readability, design, performance, or something else?"),
    ("Review my essay.", "What should I look for in the essay: grammar, clarity, tone, structure, or something else?"),
    ("Make the design pop more.", "What should change about it: a simpler layout, bolder colors, more contrast, or something else?"),
    ("Optimize my function.", "Optimize the function for what: speed, memory use, readability, or something else?"),
    ("Rewrite this paragraph.", "What should change about the paragraph: shorter, clearer, more formal, or something else?"),
    ("Make my code cleaner and more professional.",
     'What should "cleaner" and "professional" mean for the code: faster, easier to read, shorter, or something else?'),
    ("Clean up my code.", "Clean it up how: rename things, remove dead code, or split it into smaller pieces?"),
    ("Compare React and Vue.", "What should I compare them on: price, quality, ease of use, or something else?"),
    ("Recommend a laptop.", "What matters most to you: price, quality, ease of use, or something else?"),
    ("Can you check my email before I send it?", "Check it for what: typos and grammar, tone, or clarity?"),
    ("Help me with my homework.",
     "What should I do with your homework: explain the concepts, check your answers, or walk through a problem step by step?"),
    ("Fix the login bug.", "Paste the code where the login bug happens."),
])
def test_questions_fit_the_task(prompt, expected):
    assert expected in findVagueness(prompt).questions

#Questions that don't fit aren't asked: no error for formatting, no "what to do" for a described crash, no
#criteria the prompt gives, no overlap between a direction question and its judgement words
@pytest.mark.parametrize("prompt, unwanted", [
    ("Fix the formatting.", "What goes wrong"),
    ("My script keeps crashing and I don't know why. Can you help?", "What should I do"),
    ("Compare the iPhone 15 and the Pixel 8 on battery life and camera.", "compare them on"),
    ("Make my code cleaner and more professional.", 'What would "cleaner"'),
    ("Make my code cleaner and more professional.", '"and more"'),
    ("Make my slides look more professional.", "Should I review it, explain it, or fix it?"),
])
def test_questions_that_dont_fit_are_not_asked(prompt, unwanted):
    assert not any(unwanted in question for question in findVagueness(prompt).questions)

#A programming request without a language asks for one, whatever its task
LANGUAGE_QUESTION = "Which programming language are you using?"

@pytest.mark.parametrize("prompt", [
    "Explain recursion.",
    "How do I reverse a list?",
    "How do I read a file?",
    "Teach me programming.",
    "I want to learn to code.",
    "How do I make an API call?",
])
def test_coding_without_a_language_asks_for_one(prompt):
    assert LANGUAGE_QUESTION in findVagueness(prompt).questions

#A named language, the person's own code (pasting it shows the language), math, or everyday words don't
@pytest.mark.parametrize("prompt", [
    "Explain recursion in Python.",
    "Fix my code.",
    "My script keeps crashing. Can you help?",
    "Explain recursion:\n```js\nconst f = n => n ? n * f(n - 1) : 1;\n```",
    "Explain the Euclidean algorithm in my math class.",
    "Keep me in the loop on the program schedule.",
    "How do I sort my bookshelf?",
    "Write a limerick about a programmer who never sleeps.",
    "Write an IAM policy that lets a Lambda function read from the s3://reports-prod bucket and nothing else.",
    "Summarize the cancellation terms.\n\n1. Term. The member promises to pay monthly fees for twelve months.",
])
def test_language_not_asked_when_known_or_not_code(prompt):
    assert LANGUAGE_QUESTION not in findVagueness(prompt).questions

#Code to write keeps its own wording, and is asked once
def test_language_asked_once_for_code_to_write():
    questions = findVagueness("Write a function.").questions
    assert questions.count("Which programming language should it be in?") == 1 and LANGUAGE_QUESTION not in questions

#A broad subject with no topic asks which topic
@pytest.mark.parametrize("prompt, expected", [
    ("Help me with my math homework.", "Which math topic is it: algebra, geometry, calculus, statistics, or something else?"),
    ("I have a math exam tomorrow, can you help me study?", "Which math topic is it"),
    ("I'm bad at maths. Can you teach me?", "Which math topic is it"),
    ("Help me understand physics.", "Which physics topic is it"),
    ("Teach me the basics of chemistry.", "Which chemistry topic is it"),
])
def test_broad_subject_asks_for_topic(prompt, expected):
    assert any(question.startswith(expected) for question in findVagueness(prompt).questions)

#The topic is asked before what to do with the subject: "Help me with math" needs the part of math first
@pytest.mark.parametrize("prompt, subject", [
    ("help me with math", "math"),
    ("Help me with math homework.", "math"),
    ("help with physics", "physics"),
])
def test_topic_question_comes_first(prompt, subject):
    assert findVagueness(prompt).questions[0].startswith(f"Which {subject} topic is it")

#A topic, a number or an equation, or attached material says which part of the subject
@pytest.mark.parametrize("prompt", [
    "Help me with my math homework on fractions.",
    "Explain what a variable is in math.",
    "Solve this math problem: 2x + 3 = 7",
    "Write a history essay about the French Revolution.",
])
def test_topic_not_asked_when_given(prompt):
    assert not any(signal.phrase.endswith(" topic") for signal in findVagueness(prompt).signals)

#"Solve" is about a problem to solve, not a bug: no error message, no code
def test_solve_is_not_a_bug_fix():
    assert findVagueness("Solve this math problem: 2x + 3 = 7").questions == []
    assert findVagueness("Solve the problem.").questions == ["Which problem? Paste it or name it."]

#"Help me understand X" asks to explain X, not "what should I do?"
def test_learning_is_not_unclear():
    assert not any(question.startswith("What should I do") for question in findVagueness("Help me understand physics.").questions)

#Greetings, wishes and reactions aren't standards for the answer
@pytest.mark.parametrize("prompt", [
    "Good morning! Write a haiku about rain.",
    "I hope your day is going great. Write a haiku about rain.",
    "Thanks, that's perfect!",
    "Have a great day! Write a haiku about rain.",
])
def test_small_talk_is_not_judgement(prompt):
    assert not any(kind == "judgement word" for kind, _ in signals(prompt))

def test_judgement_words_still_count_outside_small_talk():
    assert ("judgement word", "great") in signals("Plan a great day in Paris.")
    assert ("judgement word", "better") in signals("This is good but should be better.")

#Non-English prompts get an empty report rather than nonsense
def test_non_english_is_skipped():
    report = findVagueness("¿Podrías ayudarme a escribir un poema sobre el mar?")
    assert report.score == 0 and report.signals == []

def test_hasAttachedInput():
    assert hasAttachedInput("Fix `getName`.")
    assert hasAttachedInput("Summarize https://example.com/report")
    assert hasAttachedInput("Rank these: A, B, C")
    assert not hasAttachedInput("Fix this.")

#Hedges on the request make it optional; hedges on a polite wrapper are just politeness
def test_findOptionalMarkers():
    assert findOptionalMarkers("Write the parser. Maybe add tests.") == ["Maybe add tests."]
    assert findOptionalMarkers("If possible, use TypeScript. Feel free to add comments.") == [
        "If possible, use TypeScript.", "Feel free to add comments."]
    assert findOptionalMarkers("I was wondering if you could maybe help me name my bakery?") == []

#Optional parts are reported with 0 points
def test_optional_parts_are_not_scored():
    report = findVagueness("Write a Python script that renames files. Maybe add logging.")
    assert report.optionalParts == ["Maybe add logging."]
    assert all(signal.points == 0 for signal in report.signals if signal.kind == "optional")

#A rewrite must keep an option optional, and keep it at all
@pytest.mark.parametrize("rewrite, expected", [
    ("Write the parser and add tests.", "made required"),
    ("Write the parser.", "dropped"),
])
def test_findDroppedOptions_reports(rewrite, expected):
    reasons = findDroppedOptions("Please write the parser. Maybe add tests.", rewrite)
    assert len(reasons) == 1 and expected in reasons[0]

@pytest.mark.parametrize("rewrite", [
    "Write the parser. Optionally add tests.",
    "Write the parser; add tests if possible.",
    "Write the parser. You can add tests.",
])
def test_findDroppedOptions_allows_kept_options(rewrite):
    assert findDroppedOptions("Please write the parser. Maybe add tests.", rewrite) == []

#Cached by text, and every caller gets its own list
def test_findOptionalMarkers_cached_copies():
    first = findOptionalMarkers("Write the parser. Maybe add tests.")
    first.clear()
    assert findOptionalMarkers("Write the parser. Maybe add tests.") == ["Maybe add tests."]
