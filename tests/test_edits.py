"""
Offline unit tests for the Optimizer's edits (agents/rewrite/edits.py)
"""
import pytest
from agents.rewrite.edits import Edit, applyEdits, deletionsAreCovered, numberSentences, splitSentences


def delete(sentence, find=""):
    return Edit(sentence=sentence, op="delete", find=find, replaceWith="")

def reword(sentence, find, replaceWith):
    return Edit(sentence=sentence, op="replace", find=find, replaceWith=replaceWith)


#Sentences are numbered from 1, and the pieces join back into the prompt exactly
def test_splitSentences_covers_the_prompt():
    prompt = "Hi there! Write a poem.\n\nMake it rhyme.\n- one\n  - two"
    sentences = splitSentences(prompt)
    assert "".join(prompt[s.start:s.end] for s in sentences) == prompt
    assert numberSentences(prompt) == "[1] Hi there!\n[2] Write a poem.\n[3] Make it rhyme.\n[4] - one\n[5] - two"

#A code block is one sentence, whatever dots and lines are inside it
def test_code_block_is_one_sentence():
    prompt = "Fix this:\n```python\nx = 1. \nprint(x)\n```\nThanks!"
    numbered = [s for s in splitSentences(prompt) if s.number]
    assert [s.code for s in numbered] == [False, True, False]
    assert prompt[numbered[1].start:numbered[1].end] == "```python\nx = 1. \nprint(x)\n```"

#A "." inside quoted text doesn't end the sentence
def test_quoted_text_is_not_split():
    assert numberSentences('Translate "Hi. How are you?" into French, please.') == \
        '[1] Translate "Hi. How are you?" into French, please.'

#Whole sentences, spans and replacements apply, and the sentences no edit names are copied byte for byte
def test_applyEdits_deletes_and_replaces():
    prompt = "Hi there! Could you write me a poem about rain? Keep it  short,  please. Thanks!"
    applied = applyEdits(prompt, [delete(1), reword(2, "Could you write me", "Write"), delete(4)])
    assert applied.problems == []
    assert applied.text == "Write a poem about rain. Keep it  short,  please."
    assert applied.changes == ['removed "Hi there!"', '"Could you write me" -> "Write"', 'removed "Thanks!"']
    assert applied.deleted == ["Hi there!", "Thanks!"] and applied.replaced is True

#A cut at the start of a sentence is capitalized, and a "?" is kept only while the sentence is still a question
@pytest.mark.parametrize("prompt, edit, expected", [
    ("Please write a poem.", delete(1, "Please"), "Write a poem."),
    ("Can you explain why the sky is blue?", reword(1, "Can you explain", "Explain"), "Explain why the sky is blue."),
    ("Could you tell me why the sky is blue?", reword(1, "Could you tell me why the sky is", "Why is the sky"),
     "Why is the sky blue?"),
    ("Write a really short poem.", delete(1, "really"), "Write a short poem."),
])
def test_applyEdits_repairs_the_sentence(prompt, edit, expected):
    assert applyEdits(prompt, [edit]).text == expected

#find matches ignoring capitals and curly quotes
def test_applyEdits_find_ignores_case_and_quotes():
    assert applyEdits("I’d like a poem. Make it rhyme.", [reword(1, "i'd like", "Write")]).text == \
        "Write a poem. Make it rhyme."

#Every problem is listed, and none of the edits is applied
def test_applyEdits_reports_every_problem():
    prompt = "Fix this:\n```js\nlet x = 1;\n```\nThanks!"
    applied = applyEdits(prompt, [delete(3), delete(9), reword(2, "let", "const"), reword(1, "", "Fix"),
                                  delete(1, "missing words")])
    assert applied.text == prompt and applied.changes == [] and applied.deleted == []
    assert len(applied.problems) == 4
    assert "no sentence 9" in applied.problems[0]
    assert "code block" in applied.problems[1]
    assert "has no find" in applied.problems[2]
    assert "doesn't contain" in applied.problems[3]

#An edit that leaves only stop words is refused as a fragment
def test_applyEdits_refuses_a_fragment():
    applied = applyEdits("Could you please help me with this? It crashes.", [delete(1, "Could you please help me with")])
    assert applied.problems and "fragment" in applied.problems[0]

#Removing a line leaves no empty line or stray indent, and a list item's own indent is kept
@pytest.mark.parametrize("prompt, edits, expected", [
    ("A.\nHi there!\nB.", [delete(2)], "A.\nB."),
    ("Hi! Write a poem.\nMake it rhyme.", [delete(1)], "Write a poem.\nMake it rhyme."),
    ("Intro line\nfoo\n  - bar", [delete(2)], "Intro line\n  - bar"),
    ("A.\n\nB.\n\nC.", [delete(2)], "A.\n\nC."),
    ("Do one. Do two. Do three.", [delete(2)], "Do one. Do three."),
])
def test_applyEdits_keeps_layout(prompt, edits, expected):
    assert applyEdits(prompt, edits).text == expected

#Deleting words the rewrite still says is covered; anything else needs the Validator
@pytest.mark.parametrize("prompt, edits, covered", [
    ("Summarize the report. Keep it short. Make it short.", [delete(3)], True),
    #"format" and "list" are only in the deleted sentence
    ("Why is the sky blue? Use bullet points. Format it as a bulleted list.", [delete(3)], False),
    #a negation or qualifier asks for something on its own
    ("Make it short. Not too short.", [delete(2)], False),
    ("List the causes. List only the causes.", [delete(2)], False),
    #a number, or a question
    ("Write 3 tips. Write tips.", [delete(1)], False),
    ("Explain DNS. What is DNS?", [delete(2)], False),
    #a replacement wrote new words
    ("Keep it short. Make it short.", [reword(2, "Make", "Keep")], False),
    #nothing deleted
    ("Keep it short.", [], False),
    #every word is still there, but not what the preposition tied it to: the answer's language and the audience
    ("Answer in Spanish. Keep the Spanish product names unchanged in the answer.", [delete(1)], False),
    ("Write it for experts. Explain why experts disagree.", [delete(1)], False),
    #the same tie repeated is still covered
    ("Explain it in Spanish. Explain in Spanish.", [delete(2)], True),
])
def test_deletionsAreCovered(prompt, edits, covered):
    assert deletionsAreCovered(applyEdits(prompt, edits)) is covered

#An abbreviation or a lowercase continuation doesn't end a sentence, so a request and its "?" stay together
@pytest.mark.parametrize("prompt, expected", [
    ("Write a cover letter for a job at St. Mary's Hospital? Mention my NICU years.",
     "[1] Write a cover letter for a job at St. Mary's Hospital?\n[2] Mention my NICU years."),
    ("List fruits, e.g. apples and pears. Then sort them.", "[1] List fruits, e.g. apples and pears.\n[2] Then sort them."),
    ("Meet Dr. Smith at 3 p.m. tomorrow. Bring notes.", "[1] Meet Dr. Smith at 3 p.m. tomorrow.\n[2] Bring notes."),
])
def test_abbreviations_do_not_split_sentences(prompt, expected):
    assert numberSentences(prompt) == expected

#A "?" goes only when the edit cut the opening that made the sentence a question
@pytest.mark.parametrize("prompt, edit, expected", [
    ("I was wondering if you could write a poem?", reword(1, "I was wondering if you could write", "Write"),
     "Write a poem."),
    ("Okay this sounds dumb, and I'm embarrassed to ask, but what is a thread?",
     reword(1, "Okay this sounds dumb, and I'm", "I'm"), "I'm embarrassed to ask, but what is a thread?"),
    ("If it's not too much trouble, could you plan a trip to Lisbon?",
     reword(1, "If it's not too much trouble, could you plan", "Plan"), "Plan a trip to Lisbon."),
    ("Sorry to bother you, but what is DNS?", delete(1, "Sorry to bother you, but"), "What is DNS?"),
])
def test_question_mark_follows_the_opening(prompt, edit, expected):
    assert applyEdits(prompt, [edit]).text == expected

#No edits gives back the prompt exactly, its own blank lines included
def test_no_edits_keeps_the_prompt():
    prompt = "Write a poem about the sea.\n\n\n\nMake it rhyme."
    assert applyEdits(prompt, []).text == prompt

#With counts (the Optimizer's message), each sentence it may edit shows its tokens on the local count the minimum
#saving uses; code and pasted material, which can't be edited, show none
def test_numberSentences_with_counts():
    from agents.llm.tokens import localTokenCount
    prompt = "Fix this function, please.\n```python\nx = 1\n```\nThanks!"
    assert numberSentences(prompt, counts=True) == (
        f"[1 · {localTokenCount('Fix this function, please.')} tok] Fix this function, please.\n"
        "[2] ```python\nx = 1\n```\n"
        f"[3 · {localTokenCount('Thanks!')} tok] Thanks!")
    assert numberSentences(prompt) == "[1] Fix this function, please.\n[2] ```python\nx = 1\n```\n[3] Thanks!"
