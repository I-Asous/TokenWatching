"""
Sentence splitting and repair shared by the local rewrite (local_rewrite.py) and the Optimizer's edits (edits.py).

Kept apart from both so edits.py can use them without importing local_rewrite.py, which imports optimizer.py.
"""
import re
from spacy.lang.en.stop_words import STOP_WORDS

#A sentence ends after .!? followed by whitespace, or at a newline. Only sentences with an edit are tidied,
#every other one is kept byte for byte
SENTENCE_END_RE = re.compile(r"[.!?]+(?=\s)|\n")
WORD_RE = re.compile(r"[\w'-]+")
#A sentence starting with one of these is still a question once its wrapper is gone ("Can you tell me
#what DNS is?" -> "Tell me what DNS is." but "Could you check... Is it safe?" stays a question)
QUESTION_STARTS = frozenset({"what", "which", "who", "whom", "whose", "when", "where", "why", "how", "is", "are",
                             "am", "was", "were", "do", "does", "did", "can", "could", "would", "will", "should",
                             "shall", "may", "might", "have", "has", "had", "must"})

def strippedRange(text: str, start: int, end: int) -> tuple[int, int]:
    part = text[start:end]
    return end - len(part.lstrip()), start + len(part.rstrip())

def sentenceRanges(text: str) -> list[tuple[int, int]]:
    starts = [0] + [match.end() for match in SENTENCE_END_RE.finditer(text)]
    ends = starts[1:] + [len(text)]
    return [(start, end) for start, end in zip(starts, ends) if start < end]

"""
* @brief Repairs the punctuation and capitals a cut or replacement leaves in one sentence.
* @post
* 1. Doubled spaces, spaces before punctuation, commas left before the end and punctuation left at the start
*    are removed from core (the sentence without its surrounding whitespace).
* 2. A sentence with no words left ("Thanks!") is dropped: "" is returned, or the newline in trailing so the
*    lines around it don't merge.
* 3. A sentence left with only stop words ("Could you please help me with this?" -> "this?") is a fragment,
*    not a request, so None is returned and the caller doesn't use the edit.
* 4. If editedAtStart, the first letter is capitalized, and, if questionOpening (the cut opening is what made it
*    a question), a "?" ending becomes "." unless the sentence still starts like a question ("Could you write a
*    poem?" -> "Write a poem."). Without questionOpening the "?" stays: in "Sorry if this is dumb, but what is
*    DNS?" it belongs to the question at the end, not to the opening.
* 5. leading and trailing (the sentence's original surrounding whitespace) are put back around it.
"""
def repairSentence(core: str, leading: str, trailing: str, editedAtStart: bool,
                   questionOpening: bool = True) -> str | None:
    core = core.strip()
    core = re.sub(r"[ \t]{2,}", " ", core)
    core = re.sub(r"[ \t]+(?=[,.!?;:])", "", core)
    core = re.sub(r"[,;:](?:\s*([,;:]))+", r"\1", core)
    core = re.sub(r"[,;]+(?=[.!?:]|$)", "", core)
    core = re.sub(r"^[\s,.!?;:]+", "", core)
    words = WORD_RE.findall(core)
    if not words:
        return trailing if "\n" in trailing else ""
    if all(word.lower() in STOP_WORDS for word in words):
        return None

    if editedAtStart:
        core = core[0].upper() + core[1:]
        firstWord = WORD_RE.match(core)
        if (questionOpening and core.endswith("?") and "¿" not in core
                and (firstWord is None or firstWord.group(0).lower() not in QUESTION_STARTS)):
            core = core.rstrip("?") + "."
    return leading + core + trailing
