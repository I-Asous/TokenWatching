"""
Offline unit tests for the lock check (agents/analysis/locks.py). No API calls
"""
import pytest
from agents.audit import auditor
from agents.analysis import locks
from agents.analysis.locks import extractLocks, findBrokenLocks

SQL_PROMPT = ("You write SQL for our `orders` table. "
              "Always use parameterized queries to prevent SQL injection. "
              "Docs: https://example.com/schema.")

#Every test runs twice: with the spaCy model (lemmas) and without it (fallback word matching)
@pytest.fixture(params=["spacy", "fallback"], autouse=True)
def wordMode(request, monkeypatch):
    if request.param == "spacy" and auditor.loadNlp() is None:
        pytest.skip("spaCy model en_core_web_sm is not installed")
    if request.param == "fallback":
        monkeypatch.setattr(locks, "loadNlp", lambda: None)
    return request.param

#Code blocks, inline code, URLs, rules and numbered steps are all found
def test_extractLocks_finds_every_kind():
    prompt = ("Use `pandas`. See https://example.com/docs.\n"
              "```python\nprint('hi')\n```\n"
              "You must keep the column names.\n"
              "1. Load the file.\n2. Clean it.")
    kinds = [lock.kind for lock in extractLocks(prompt)]
    assert kinds == ["code block", "inline code", "url", "constraint", "step", "step"]

#Trailing punctuation isn't part of a URL
def test_extractLocks_strips_url_punctuation():
    urls = [lock.text for lock in extractLocks(SQL_PROMPT) if lock.kind == "url"]
    assert urls == ["https://example.com/schema"]

#The same rule said twice is locked once, so removing the repeat is allowed
def test_extractLocks_skips_repeated_rules():
    prompt = "Never share passwords. Write a poem. Never share passwords."
    assert [lock.text for lock in extractLocks(prompt) if lock.kind == "constraint"] == ["Never share passwords."]
    assert findBrokenLocks(prompt, "Never share passwords. Write a poem.") == []

#The SQL injection case: dropping the rule is caught
def test_dropped_constraint_is_caught():
    rewrite = "SQL for the `orders` table. Docs: https://example.com/schema"
    reasons = findBrokenLocks(SQL_PROMPT, rewrite)
    assert len(reasons) == 1
    assert reasons[0].startswith("constraint dropped") and "parameterized" in reasons[0]

#Cutting the explanation after "to prevent" is allowed, the rule itself is still there
def test_shortened_constraint_passes():
    rewrite = "SQL for the `orders` table. Always use parameterized queries. Docs: https://example.com/schema"
    assert findBrokenLocks(SQL_PROMPT, rewrite) == []

#"Never X" rewritten as "X" flips the meaning
def test_flipped_negation_is_caught():
    reasons = findBrokenLocks("Never use eval on user input.", "Use eval on user input.")
    assert len(reasons) == 1 and reasons[0].startswith("constraint flipped")

#Code blocks must survive exactly, a one-character change fails
def test_changed_code_block_is_caught():
    prompt = "Fix this:\n```python\ndef add(a, b):\n    return a - b\n```"
    assert findBrokenLocks(prompt, "Fix:\n```python\ndef add(a, b):\n    return a - b\n```") == []
    reasons = findBrokenLocks(prompt, "Fix:\n```python\ndef add(a, b):\n    return a + b\n```")
    assert len(reasons) == 1 and reasons[0].startswith("code block")

#Renamed inline code and dropped URLs are caught, a name only inside a longer word doesn't count
def test_dropped_inline_code_and_url_are_caught():
    reasons = findBrokenLocks(SQL_PROMPT, "SQL for the reorders table. Always use parameterized queries.")
    assert 'inline code changed or dropped: "orders"' in reasons
    assert 'url changed or dropped: "https://example.com/schema"' in reasons

#Keeping the name without its backticks is fine, the name is what matters
def test_inline_code_without_backticks_passes():
    rewrite = "SQL for the orders table. Always use parameterized queries. Docs: https://example.com/schema"
    assert findBrokenLocks(SQL_PROMPT, rewrite) == []

#A dropped step and a reordered step are both caught
def test_steps_must_keep_count_and_order():
    prompt = "1. Load the file.\n2. Remove empty rows.\n3. Save the result."
    assert findBrokenLocks(prompt, "1. Load file.\n2. Remove empty rows.\n3. Save result.") == []

    dropped = findBrokenLocks(prompt, "1. Load the file.\n2. Save the result.")
    assert dropped == ['step 2 dropped: "Remove empty rows."']

    reordered = findBrokenLocks(prompt, "1. Load the file.\n2. Save the result.\n3. Remove empty rows.")
    assert reordered == ['step 3 moved out of order: "Save the result."']

#A rewrite that only removes filler keeps every lock
def test_filler_only_rewrite_passes():
    prompt = "Please, could you kindly help me? You must answer in Spanish. Thank you so much!"
    assert findBrokenLocks(prompt, "You must answer in Spanish.") == []

#An unchanged rewrite and a prompt with no locks never fail
def test_no_locks_and_identical_rewrite_pass():
    assert findBrokenLocks(SQL_PROMPT, SQL_PROMPT) == []
    assert findBrokenLocks("Write a story about a dragon.", "Dragon story.") == []

#Every number in the prose is locked; step markers, URLs and inline code aren't numbers
def test_extractLocks_finds_numbers():
    prompt = "Write 3 bullet points under 1,000 characters. See https://example.com/q3 and `v2`.\n1. Draft it.\n2. Cut five words."
    assert [lock.text for lock in extractLocks(prompt) if lock.kind == "number"] == ["3", "1000", "5"]

#A changed number is a broken lock, even inside a constraint whose words all survived
def test_findBrokenLocks_changed_number():
    reasons = findBrokenLocks("Never return more than 100 rows.", "Never return more than 10 rows.")
    assert reasons == ['number dropped or changed: "100" (in "Never return more than 100 rows.")',
                       'number added that the original didn\'t give: "10" (don\'t guess details the person didn\'t state)']

#A number the original never gave is a guess, so it's rejected too
def test_findBrokenLocks_added_number():
    reasons = findBrokenLocks("Please write a short story about a dragon.", "Write a 500-word story about a dragon.")
    assert any('number added' in reason and '"500"' in reason for reason in reasons)

#Numbers may be written as digits or words, and with or without thousands commas
@pytest.mark.parametrize("original, rewrite", [
    ("Please suggest five names.", "Suggest 5 names."),
    ("Keep it under 1,000 words please.", "Keep it under 1000 words."),
])
def test_findBrokenLocks_number_spelling_is_free(original, rewrite):
    assert findBrokenLocks(original, rewrite) == []

TRANSCRIPT_PROMPT = ("Pull the action items out of this transcript:\n"
                     "Maria: Thanks everyone for joining! So, um, basically, Leo, could you please send the deck by Wednesday?\n"
                     "Leo: Sure, happy to!")

#Text pasted in to be worked on is the request's input: editing it does the task instead of leaving it to the model
def test_pasted_material_must_stay_word_for_word():
    edited = ("Pull the action items out of this transcript:\n"
              "Maria: Leo, could you send the deck by Wednesday?\nLeo: Sure, happy to!")
    assert findBrokenLocks(TRANSCRIPT_PROMPT, edited)[0].startswith("pasted text changed or dropped")
    #The wording around it is the person's own, so it can still be cut, and the material re-wrapped
    shortened = TRANSCRIPT_PROMPT.replace("Pull the action items out of this transcript:", "Action items from:")
    assert findBrokenLocks(TRANSCRIPT_PROMPT, shortened.replace("\nLeo:", "  Leo:")) == []

#Quoted text is kept word for word, but its quote marks may change
def test_quoted_text_must_stay_word_for_word():
    prompt = ('Make this sentence more concise without changing its meaning: "At the end of the day, '
              'the decision was made by the committee to postpone the vote until a later date."')
    doneAlready = ('Make this sentence more concise without changing its meaning: '
                   '"The committee decided to postpone the vote until later."')
    assert findBrokenLocks(prompt, doneAlready)[0].startswith("quoted text changed or dropped")
    restyled = ("Make this sentence concise, same meaning: “At the end of the day, the decision was made by "
                "the committee to postpone the vote until a later date.”")
    assert findBrokenLocks(prompt, restyled) == []

#Material after a blank line counts too ("Rewrite this FAQ...\n\nQ: ...")
def test_material_after_a_first_paragraph_is_locked():
    prompt = ("Please rewrite this FAQ so each answer is under 40 words. Thanks!\n\n"
              "Q: How long does shipping take?\nA: Most orders arrive within 3 to 5 business days, although holiday "
              "orders may take up to 10 business days.")
    edited = prompt.replace("although holiday orders may take", "holiday orders may take")
    assert any(reason.startswith("pasted text") for reason in findBrokenLocks(prompt, edited))
    assert findBrokenLocks(prompt, prompt.replace("Please rewrite", "Rewrite").replace(" Thanks!", "")) == []

#A last line that only thanks the model may go; one that adds anything else (a name, news) belongs to the material
def test_closing_thanks_after_material_may_be_dropped():
    prompt = ("Scale this recipe from 4 servings to 10:\n2 cups flour, 1 cup sugar, 3 eggs\n"
              "Thank you so, so much in advance, I really really appreciate your help with this!")
    assert findBrokenLocks(prompt, "Scale this recipe from 4 servings to 10:\n2 cups flour, 1 cup sugar, 3 eggs") == []
    signed = "Proofread this email:\nHi Tom, the report is late.\nThanks, Anna"
    assert findBrokenLocks(signed, "Proofread this email:\nHi Tom, the report is late.")[0].startswith("pasted text")

#Only material the request points at is locked: instruction lists, URLs, times, quotes, code and a "this" that
#doesn't point at anything stay editable (quotes and code have their own locks)
@pytest.mark.parametrize("prompt", [
    "Rules: always be polite, never share account numbers in full, and answer in the customer's language.",
    "Summarize this https://example.com/report and list three takeaways.",
    "Write this up as an agenda for the 8:45 meeting.",
    'Proofread this sentence: "Their going to announce the winners tomorow." Thanks!',
    "Fix this function:\n```python\ndef add(a, b): return a - b\n```\nThanks!",
    "```python\n# translate this: hello\nprint(1)\n```\nWhat does this print?",
    ("Okay so this is going to sound dumb, and I'm honestly kind of embarrassed to ask after three years as a "
     "developer, but everyone at work just assumes I know: what is the difference between a process and a thread?"),
])
def test_findPastedMaterial_skips_what_isnt_pasted(prompt):
    assert locks.findPastedMaterial(prompt) is None

#A line saying what the block after it is ("Here's my attempt at rewriting the prompt:") is locked word for word:
#without it the model carries out the block instead of reviewing it (m0-baseline: hf-605888, hf-430033)
ATTEMPT_PROMPT = ("Here's my attempt at rewriting the prompt:\n\nAs storms grow stronger, cities need better drainage. "
                  "Your task is to design a Python tool that predicts street flooding.")

def test_extractLocks_finds_framing_lines():
    prompt = ("How do I add an interaction term in Python?\nHere's the modified R code with interaction terms:\n"
              "lm1 <- lm(y ~ x1 * x2, data = mydata)\nAnd here's an example in Python:\nprint('model')")
    assert [lock.text for lock in extractLocks(prompt) if lock.kind == "framing"] == [
        "Here's the modified R code with interaction terms:", "And here's an example in Python:"]

def test_dropped_framing_line_is_caught():
    reasons = findBrokenLocks(ATTEMPT_PROMPT, ATTEMPT_PROMPT.split("\n\n", 1)[1])
    assert reasons == ['framing line dropped (it says what the text after it is; keep what it says, the wording may '
                       'change): "Here\'s my attempt at rewriting the prompt:"']
    #What it says the block is changed: "the code I've tried so far" isn't "my code"
    prompt = "Why does this fail?\nHere's the code I've tried so far:\nimport os\nos.remove(path)"
    assert findBrokenLocks(prompt, prompt.replace("Here's the code I've tried so far:", "My code:"))

def test_kept_framing_line_passes():
    assert findBrokenLocks(ATTEMPT_PROMPT, ATTEMPT_PROMPT.replace("As storms grow stronger, cities need better "
                                                                  "drainage. ", "")) == []

#A label reworded with what it says kept passes: verbatim refused 10 rewrites on q0-hf the judge passed
def test_reworded_framing_line_passes():
    prompt = "Why won't this start?\nHere's my docker-compose file:\nservices:\n  web:\n    image: nginx"
    assert findBrokenLocks(prompt, prompt.replace("Here's my docker-compose file:", "My docker-compose file:")) == []

#Framing that only introduces the person's own request is preamble, and a long request ending in a colon isn't framing
@pytest.mark.parametrize("prompt", [
    "Here's what I need:\nWrite a poem about cats.",
    "Here is my question:\nWhy is the sky blue?",
    ("Here is a long description of everything I would like you to keep in mind while you write the onboarding "
     "guide for our new hires next week:\nBe friendly."),
    "Write a haiku about rain:\nmake it sad.",
])
def test_extractLocks_skips_what_isnt_framing(prompt):
    assert not [lock for lock in extractLocks(prompt) if lock.kind == "framing"]
