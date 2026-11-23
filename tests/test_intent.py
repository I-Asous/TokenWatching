"""
Offline unit tests for intent detection (agents/analysis/intent.py). No API calls.
Skipped if the spaCy model en_core_web_sm isn't installed.
"""
import pytest
from agents.audit.auditor import loadNlp
from agents.analysis.intent import QUESTION, UNCLEAR, VERB_CLASS, ACTION_CLASSES, detectIntent, describeIntent, findIntentChanges

pytestmark = pytest.mark.skipif(loadNlp() is None, reason="spaCy model en_core_web_sm is not installed")

def actions(prompt: str) -> list[tuple[str, str, str | None]]:
    return [(action.actionClass, action.verb, action.object) for action in detectIntent(prompt).actions]

#Plain commands: class, verb and object
@pytest.mark.parametrize("prompt, expected", [
    ("Write a Python function that checks passwords.", ("generate", "write", "a Python function")),
    ("Summarize this article.", ("extract", "summarize", "this article")),
    ("Translate this email into French.", ("transform", "translate", "this email")),
    ("Generate 5 names for my bakery.", ("generate", "generate", "5 names")),
    ("Tell me about black holes.", ("explain", "tell", "black holes")),
])
def test_plain_commands(prompt, expected):
    assert actions(prompt) == [expected]

#Polite wrappers are walked past to the real request
@pytest.mark.parametrize("prompt, expected", [
    ("Could you please help me fix this bug?", ("fix", "fix", "this bug")),
    ("I need you to summarize this article.", ("extract", "summarize", "this article")),
    ("I'd like you to translate this email into French.", ("transform", "translate", "this email")),
    ("Hey, could you create a workout plan for beginners?", ("generate", "create", "a workout plan")),
    ("Help me write a poem about the sea.", ("generate", "write", "a poem")),
])
def test_wrappers_are_skipped(prompt, expected):
    assert actions(prompt) == [expected]

#The small model tags these command verbs as nouns, the first-word fallback still finds them
@pytest.mark.parametrize("prompt, expected", [
    ("List 5 common causes of a slow laptop and how to fix each.", ("extract", "list", "5 common causes")),
    ("Debug this code.", ("fix", "debug", "this code")),
])
def test_mistagged_command_verbs(prompt, expected):
    assert actions(prompt) == [expected]

#Questions are QUESTION, but "can you X?" is a request
def test_questions_vs_polite_requests():
    assert actions("How do I reverse a list in Python?")[0][0] == QUESTION
    assert actions("What is the capital of France?")[0][0] == QUESTION
    assert actions("Is Python faster than Java?") == [(QUESTION, "be", "Python")]
    assert actions("Can you explain recursion to a 10-year-old?")[0][:2] == ("explain", "explain")

#A request whose action isn't stated is UNCLEAR, with what it's about kept
def test_unclear_request():
    assert actions("Can you help me with my essay?") == [(UNCLEAR, "help", "my essay")]

#"I need / want X" with no verb asks for X to be produced
def test_want_noun_is_generate():
    assert actions("I need a 3-day itinerary for Rome.") == [("generate", "need", "a 3-day itinerary")]

#Constraints, negated verbs and context aren't actions
@pytest.mark.parametrize("prompt", [
    "Keep it short.",
    "Make sure to mention SQL.",
    "Don't write any code.",
    "I have a knee injury.",
    "Thanks so much!",
])
def test_constraints_and_context_add_nothing(prompt):
    assert actions(prompt) == []

#"make it shorter" transforms "it", but "make sure" is a constraint
def test_make_with_adjective():
    assert actions("Make it better.") == [("transform", "make", "it")]

#Joined verbs are separate actions; "or" marks them as alternatives
def test_multiple_actions():
    intent = detectIntent("Summarize the report and list the key risks.")
    assert [action.verb for action in intent.actions] == ["summarize", "list"]
    assert intent.isMultiIntent and not intent.hasAlternatives

    intent = detectIntent("Fix the login bug or rewrite the auth module.")
    assert [action.verb for action in intent.actions] == ["fix", "rewrite"]
    assert intent.hasAlternatives

#A constraint joined to a wrapped request isn't a second, unclear action
def test_joined_constraint_is_not_unclear():
    assert actions("Could you help me fix this and keep it short?") == [("fix", "fix", "this")]

#Actions across sentences are all found; greetings and constraints in between are skipped
def test_actions_across_sentences():
    prompt = "Hi there! Please rewrite my cover letter. Keep it under 300 words. Then translate it into Spanish."
    assert [action.verb for action in detectIntent(prompt).actions] == ["rewrite", "translate"]

#Every compared item stays in the object
def test_joined_objects_are_kept():
    assert actions("I want you to compare React and Vue for a small app.") == [("compare", "compare", "React and Vue")]

#Code blocks aren't parsed as English; a clause is the object when there's no noun
def test_code_block_is_ignored():
    prompt = "Explain why this returns undefined:\n```javascript\nfunction getName(user) { user.name; }\n```"
    assert actions(prompt) == [("explain", "explain", "why this returns undefined")]

def test_empty_prompt():
    intent = detectIntent("   ")
    assert intent.actions == [] and intent.primary is None and not intent.isMultiIntent

#Each verb belongs to one class only
def test_verb_classes_dont_overlap():
    assert len(VERB_CLASS) == sum(len(verbs) for verbs in ACTION_CLASSES.values())

#Polite requests buried in a longer sentence still count, and aren't questions because of the "?"
@pytest.mark.parametrize("prompt, expected", [
    ("Hey, could you please help me fix this, it's really bugging me:", ("fix", "fix", "this")),
    ("I was wondering if you could help me come up with some names for my bakery?", ("generate", "come up", "some names")),
])
def test_buried_polite_requests(prompt, expected):
    assert actions(prompt) == [expected]

#Idioms the dependency parse doesn't unwrap are requests to the model: not a question, not a "love it" task
@pytest.mark.parametrize("prompt, actionClass, verb, objectWord", [
    ("I'd love it if you could compare Postgres and MongoDB for a small e-commerce app.", "compare", "compare", "Postgres"),
    ("Hi! Is it possible for you to suggest gift ideas under $50 for a dad who likes jazz?", "generate", "suggest", "gift"),
    ("I would really appreciate it if you could translate this email into French.", "transform", "translate", "email"),
    ("I was wondering if you could please summarize them in a tidy list.", "extract", "summarize", "them"),
])
def test_request_idioms_are_requests(prompt, actionClass, verb, objectWord):
    intent = detectIntent(prompt)
    assert [(action.actionClass, action.verb) for action in intent.actions] == [(actionClass, verb)]
    assert objectWord in (intent.primary.object or "")

#Without "for you", "is it possible to" asks whether something can be done
def test_is_it_possible_to_is_a_question():
    assert detectIntent("Is it possible to write a for loop in bash?").primary.actionClass == QUESTION

#"Give me a summary of X": the noun is the action, X is what it acts on
def test_nominal_action():
    action = detectIntent("Give me a quick summary of the French Revolution.").primary
    assert action.actionClass == "extract"
    assert action.objectHead == "revolution" and "french" in action.objectNames

#"make it short" next to a real task is a constraint on it
def test_make_short_next_to_a_task_is_a_constraint():
    assert [a.verb for a in detectIntent("Give me a summary of the report. Make it short.").actions] == ["give"]

#Prompts in other languages aren't parsed as broken English
def test_non_english_prompt_is_skipped():
    intent = detectIntent("¿Podrías por favor ayudarme a escribir un poema sobre el mar? ¡Muchas gracias!")
    assert intent.isEnglish is False and intent.actions == []

#A non-Latin script (Japanese here) is caught too, even though none of its words can appear in FOREIGN_WORDS
#(a Latin-script list). Without this, looksEnglish defaulted a script it can't match against to "English"
def test_non_latin_script_prompt_is_skipped():
    intent = detectIntent("すみませんが、再帰関数について簡単に説明していただけますか?よろしくお願いします。")
    assert intent.isEnglish is False and intent.actions == []

#Every non-Latin script counts, not just a listed few: Greek and Thai used to pass as English and reach the Optimizer
@pytest.mark.parametrize("prompt", [
    "Γεια σου! Μπορείς σε παρακαλώ να μου εξηγήσεις τι είναι η δημοκρατία; Ευχαριστώ πολύ!",
    "สวัสดีครับ ช่วยอธิบายเรื่องภาวะโลกร้อนให้หน่อยได้ไหมครับ ขอบคุณมากครับ",
    "Բարև, կարող եք բացատրել, թե ինչ է ռեկուրսիան:",
])
def test_any_non_latin_script_prompt_is_skipped(prompt):
    assert detectIntent(prompt).isEnglish is False

#A Greek letter or a unit sign in an English prompt is a symbol, not a language
def test_english_prompt_with_greek_symbols_is_english():
    assert detectIntent("Explain what the α and β parameters do in this 5µs timing model.").isEnglish is True

#A couple of foreign words or names inside an otherwise-English prompt don't trip the non-Latin-script check
def test_mostly_english_prompt_with_a_foreign_word_is_english():
    intent = detectIntent("Explain what a 日本 (Japan) themed variable name would look like in Python.")
    assert intent.isEnglish is True

#Rewrites that keep every task pass, even when the verb or the sentence shape changes
@pytest.mark.parametrize("original, rewrite", [
    ("Hi! Could you please help me fix this bug? Thanks!", "Fix this bug."),
    ("How do I reverse a list in Python?", "Explain how to reverse a list in Python."),
    ("Give me a quick summary of the French Revolution. Make it short.", "Summarize the French Revolution briefly."),
    ("I need a workout plan for beginners. Could you help me out with that?", "Create a beginner workout plan."),
    ("List 5 common causes of a slow laptop and how to fix each.", "List 5 causes of a slow laptop and a fix for each."),
    ("Can you help me with my essay?", "Help with my essay."),
    ("¿Podrías ayudarme a escribir un poema sobre el mar?", "Escribe un poema sobre el mar."),
    #What a task acts on can be a URL, inline code or a stop word ("US"), none of them a content word
    ("Please summarize https://example.com/q3-report.pdf and quote the line 'revenue grew 12%' exactly.",
     "Summarize https://example.com/q3-report.pdf and quote the line 'revenue grew 12%' exactly."),
    ("Hi! Could you please explain what `Array.prototype.flatMap` does and when I'd use it instead of `map`?",
     "Explain what `Array.prototype.flatMap` does and when I'd use it instead of `map`."),
    ("Explain how a bill becomes law in the US Congress. Thanks!", "Explain how a bill becomes law in the US Congress."),
    #A request idiom rewritten to the imperative is the same task
    ("Hi! I'd love it if you could compare Postgres and MongoDB for a small e-commerce app.",
     "Compare Postgres and MongoDB for a small e-commerce app."),
    ("Hi! Is it possible for you to suggest exercises to strengthen my knees?", "Suggest exercises to strengthen my knees."),
])
def test_findIntentChanges_allows_kept_tasks(original, rewrite):
    assert findIntentChanges(original, rewrite) == []

#A changed or dropped task, object or choice is reported
@pytest.mark.parametrize("original, rewrite, expected", [
    ("Explain how recursion works.", "Write a recursive function.", "task dropped or changed"),
    ("Could you please fix this bug?", "Explain this bug.", "task dropped or changed"),
    ("Summarize the report and translate it into Spanish.", "Summarize the report.", "translate"),
    ("Write a cover letter for a data analyst job.", "Write a resume for a data analyst job.", "a cover letter"),
    ("Give me a summary of the French Revolution.", "Summarize the Russian Revolution.", "French Revolution"),
    ("What is the capital of France?", "Write a poem about France.", "question dropped"),
    ("Fix the login bug or rewrite the auth module.", "Fix the login bug and rewrite the auth module.", '"or"'),
    ("Is it possible for you to suggest exercises for my knees?", "Explain how the knee works.", "task dropped or changed"),
])
def test_findIntentChanges_reports_changes(original, rewrite, expected):
    reasons = findIntentChanges(original, rewrite)
    assert reasons and expected in " ".join(reasons)

#The Optimizer's must-preserve lines say what each task is, and flag unclear ones and alternatives
def test_describeIntent():
    assert describeIntent(detectIntent("Could you please fix this bug?")) == ['task: fix "this bug"']
    assert "don't guess" in describeIntent(detectIntent("Can you help me with my essay?"))[0]
    assert describeIntent(detectIntent("Fix the bug or rewrite the module."))[-1].startswith("the tasks are alternatives")
    assert describeIntent(None) == []

#The parse is cached by text, but every caller gets its own actions list, so changing one can't change the cache
def test_detectIntent_cached_copies():
    first = detectIntent("Fix this bug and write a test.")
    first.actions.clear()
    second = detectIntent("Fix this bug and write a test.")
    assert len(second.actions) == 2
