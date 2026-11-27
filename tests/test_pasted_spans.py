"""
Offline tests for pasted material the Optimizer may never edit (agents/analysis/locks.pastedSpans), and for how that
material is locked everywhere it matters: the numbered sentences the Optimizer edits (edits.py), the lock check
(locks.findBrokenLocks) and the free local rewrite (maskProtected).

The framings come from the hf-llm eval (wop/just-user-prompts), where 46 of 56 judge failures were pasted material
the Optimizer or the free pass edited. That dataset has no license, so these prompts are written to have the same
shape, not copied from it.
"""
import pytest
from agents.analysis.locks import findBrokenLocks, pastedSpans
from agents.rewrite.edits import PASTED_MARK, Edit, applyEdits, numberSentences, splitSentences
from agents.rewrite.local import localEdits

#Pasted material with the filler a free cleanup would cut from the person's own wording ("in order to", "really")
ARTICLE = ("The city council met on Tuesday in order to vote on the new bike lanes. I was really surprised that "
           "the vote passed, honestly. Residents who spoke said the lanes would make the commute safer, and the "
           "mayor said work would start in May.")
#An article long enough to be read as one with no label (pastedSpans 5)
LONG_ARTICLE = " ".join([ARTICLE] * 5)

#Every span as text
def spanTexts(prompt: str) -> list[str]:
    return [prompt[start:end] for start, end in pastedSpans(prompt)]

#Whether the words are inside some span of the prompt
def locked(prompt: str, words: str) -> bool:
    index = prompt.index(words)
    return any(start <= index and index + len(words) <= end for start, end in pastedSpans(prompt))

#(prompt, the request that stays editable). The article is locked in every one
FRAMINGS = [
    #A label opening the prompt, the request on the last line
    (f"Given the text: {ARTICLE}\nCould you please summarize what the council decided?",
     "Could you please summarize what the council decided?"),
    #The question first, then a label saying the material follows
    (f"What did the mayor say about the timeline? Answer according to: {ARTICLE}",
     "What did the mayor say about the timeline?"),
    (f"How did residents react to the vote?\nGenerate according to: {ARTICLE}", "How did residents react to the vote?"),
    #The question straight before a colon
    (f"Can you summarize the council's decision?: {ARTICLE}", "Can you summarize the council's decision?"),
    #A template whose question comes before "Given material:", so the material runs to the end
    ("Generate response to the question/instruction based on a piece of given material\n\n"
     f"Question/Instruction: When does work start?\n\nGiven material: {ARTICLE}\nIs this your bike? Call us.",
     "Question/Instruction: When does work start?"),
    #Material between a label and "Based on the text material above"
    (f"Here is a piece of text: {ARTICLE}\n\nBased on the text material above, generate the response to the "
     "following question or instruction: When does work start?", "Based on the text material above"),
    #No label, but the request after it points back at it
    (f"{ARTICLE} Based on the passage above, when does work start?", "Based on the passage above, when does work start?"),
    #A label after a sentence, the request on the last line
    (f"Read the following article and select the best answer. Article: {ARTICLE}\nThe answer is:",
     "Read the following article and select the best answer."),
    #No label at all: a long article, then a question about it
    (f"{LONG_ARTICLE}\nWhy did residents support the lanes?", "Why did residents support the lanes?"),
]


@pytest.mark.parametrize("prompt, ask", FRAMINGS)
def test_pastedSpans_lock_the_article_and_leave_the_request(prompt, ask):
    assert locked(prompt, ARTICLE)
    assert not locked(prompt, ask)

#A closing thanks after the request leaves both editable
def test_pastedSpans_leave_a_closing_thanks_editable():
    prompt = f"Given the text: {ARTICLE}\nSummarize it.\nThanks so much!"
    assert spanTexts(prompt) == [ARTICLE]

#Only material is locked: a request with a long brief, instruction lists, short prompts and the shapes the old
#detection already left alone stay editable (a wrong span costs savings, so these are kept narrow)
@pytest.mark.parametrize("prompt", [
    "Could you please write a blog post about bike lanes? " + LONG_ARTICLE + "\nCan you also add a title?",
    "Write a speech for the council meeting. " + LONG_ARTICLE + "\nWhat tone should it have?",
    "Rules: always be polite, never share account numbers in full, and answer in the customer's language.",
    "Explain recursion to a 10-year-old. Keep it simple.",
    "Summarize this https://example.com/report and list three takeaways.",
    'Proofread this sentence: "Their going to announce the winners tomorow." Thanks!',
    "Fix this function:\n```python\ndef add(a, b): return a - b\n```\nThanks!",
])
def test_pastedSpans_skip_what_isnt_pasted(prompt):
    assert pastedSpans(prompt) == []

#A label inside code isn't a start, and a code block inside material is part of it
def test_pastedSpans_and_code_blocks():
    assert pastedSpans("```python\n# Text: hello there\nprint(1)\n```\nWhat does this print?") == []
    prompt = f"Given the text: {ARTICLE}\n```\nlanes = 4\n```\nSummarize it."
    assert spanTexts(prompt) == [f"{ARTICLE}\n```\nlanes = 4\n```"]


#The Optimizer sees the material as one marked sentence, and an edit to it is refused with a reason it can fix
def test_numberSentences_marks_pasted_material_and_applyEdits_refuses_it():
    prompt = f"Given the text: {ARTICLE}\nCould you please summarize what the council decided?"
    assert numberSentences(prompt) == (f"[1] Given the text:\n[2] {PASTED_MARK} {ARTICLE}\n"
                                       "[3] Could you please summarize what the council decided?")
    numbered = [sentence for sentence in splitSentences(prompt) if sentence.number]
    assert [sentence.pasted for sentence in numbered] == [False, True, False]
    refused = applyEdits(prompt, [Edit(sentence=2, op="delete", find="really ", replaceWith="")])
    assert refused.problems and "pasted text" in refused.problems[0]
    allowed = applyEdits(prompt, [Edit(sentence=3, op="replace", find="Could you please summarize",
                                       replaceWith="Summarize")])
    assert allowed.problems == []
    assert allowed.text == f"Given the text: {ARTICLE}\nSummarize what the council decided."

#A code block inside the material is one locked sentence with it, not a sentence of its own
def test_code_block_inside_material_is_part_of_it():
    prompt = f"Given the text: {ARTICLE}\n```\nlanes = 4\n```\nSummarize it."
    numbered = [sentence for sentence in splitSentences(prompt) if sentence.number]
    assert [(sentence.code, sentence.pasted) for sentence in numbered] == [(False, False), (False, True),
                                                                          (False, False)]


#Each span is locked on its own: a rewrite that edits one is refused, whichever it is
def test_findBrokenLocks_checks_every_span():
    prompt = (f"Here is a piece of text: {ARTICLE}\n\nBased on the text material above, generate the response to "
              "the following question or instruction: When does work start?")
    edited = prompt.replace("in order to vote", "to vote")
    assert any(reason.startswith("pasted text") for reason in findBrokenLocks(prompt, edited))
    #The request between them isn't material: shortening it is the Optimizer's job
    shortened = prompt.replace("Based on the text material above, generate the response to", "Answer")
    assert not any(reason.startswith("pasted text") for reason in findBrokenLocks(prompt, shortened))

#The free cleanup cuts the person's own filler but leaves the material's word for word
@pytest.mark.parametrize("prompt, ask", FRAMINGS)
def test_localEdits_leave_pasted_material_alone(prompt, ask):  # pylint: disable=unused-argument
    assert ARTICLE in localEdits(prompt)[0]

#Code pasted without a fence is material too, with the prose between its examples (m0-baseline: hf-740270, where the
#explanation after each PHP example was reworded and one dropped)
UNFENCED = ("How can time tracking help a Go developer? Give at least two examples.\n"
            "1. Fewer late tasks:\n"
            "start := time.Now()\n"
            "elapsed := time.Since(start)\n"
            "fmt.Println(elapsed);\n"
            "By tracking time, a developer can really see where their day goes.\n"
            "2. Better estimates:\n"
            "$hours = 3;\n"
            "echo $hours;\n"
            "The above code stores an estimate, which helps in order to plan the week.")

def test_pastedSpans_find_unfenced_code_and_the_prose_after_it():
    assert spanTexts(UNFENCED) == [UNFENCED[UNFENCED.index("start :="):]]
    assert not locked(UNFENCED, "Give at least two examples.")

def test_localEdits_leave_unfenced_code_material_alone():
    assert localEdits(UNFENCED)[0] == UNFENCED

#A question after the code is the request, so it stays editable
def test_unfenced_code_span_stops_before_a_final_request():
    prompt = ("import pandas as pd\nimport statsmodels.formula.api as smf\n# load data\n"
              "mydata = pd.read_csv('mydata.csv')\nCould you please explain what this does?")
    assert spanTexts(prompt) == [prompt[:prompt.index("\nCould")]]

#Lines that only look like code next to code (a ";" list, "#" headings) or a lone assignment aren't code
@pytest.mark.parametrize("prompt", [
    "Write a poem about cats.\nKeep it short;\nmake it rhyme;\nadd a title;",
    "# Title\n# Subtitle\n# Another\nSummarize the notes.",
    "Total = price + tax\nCompute this for me.\nThanks",
])
def test_pastedSpans_skip_code_lookalikes(prompt):
    assert pastedSpans(prompt) == []
