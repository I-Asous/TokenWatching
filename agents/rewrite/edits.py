"""
The Optimizer's edits: instead of writing the whole prompt out again, it lists deletions and replacements against
the prompt's numbered sentences, and they're applied here.

Writing only what changes costs a fraction of the output tokens of a full rewrite, and every sentence it doesn't
name is kept byte for byte. Knowing exactly what was deleted also lets a deletion-only submission skip the
Validator when nothing it deleted is gone from the rewrite (deletionsAreCovered).
"""
import re
from dataclasses import dataclass, field
from typing import Literal
from pydantic import BaseModel
from spacy.lang.en.stop_words import STOP_WORDS
from agents.audit.auditor import maskProtected
from agents.analysis.locks import pastedSpans, shorten, stripSuffix
from agents.llm.tokens import localTokenCount
from agents.text.patterns import CODE_BLOCK_RE
from agents.text.sentences import WORD_RE, QUESTION_STARTS, sentenceRanges, repairSentence

#A sentence piece ending in one of these didn't end a sentence ("St. Mary's Hospital", "e.g. a list"), so the next
#piece is joined to it. Joining too much only makes a sentence longer to edit; splitting a sentence in two puts its
#"?" and its request in different numbered sentences
ABBREVIATION_RE = re.compile(r"(?:^|[\s(])(?:st|dr|mr|mrs|ms|mx|prof|sr|jr|vs|etc|approx|mt|no|inc|ltd|co|dept|fig|"
                             r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|e\.g|i\.e|u\.s|a\.m|p\.m|[a-z])\.$",
                             re.IGNORECASE)
#An opening that made its sentence a question: one starting with a question word or "I"/"Please" ("Could you...",
#"I was wondering if you could...", "Please could you..."), or holding "could you" anywhere ("If it's not too much
#trouble, could you..."). Only when an edit at the start cuts one of these can the "?" at the end go
#(sentences.repairSentence): "Okay this sounds dumb, but what is DNS?" keeps its "?" when "Okay this sounds dumb" goes
QUESTION_OPENINGS = QUESTION_STARTS | {"i", "please", "kindly"}
QUESTION_WRAPPER_RE = re.compile(r"\b(?:could|can|would|will|do|might|may)\s+(?:you|u)\b", re.IGNORECASE)

#Whether cutting this text from the start of a sentence cuts the opening that made it a question
def cutsQuestionOpening(find: str) -> bool:
    firstWord = WORD_RE.search(find)
    return bool(QUESTION_WRAPPER_RE.search(find)) or (firstWord is not None
                                                     and firstWord.group(0).lower() in QUESTION_OPENINGS)
#Blank-line runs a deleted paragraph can leave behind, collapsed to one blank line outside code
EXTRA_BLANK_LINES_RE = re.compile(r"\n[ \t]*(?:\n[ \t]*){2,}")
#Words that change what a request asks for on their own: negations, limits and quantities. A deleted span with
#one of these goes to the Validator even when its other words are still in the rewrite: "Not too short." after
#"Make it short." shares every content word and still asks for something
QUALIFIERS = frozenset({
    "not", "no", "never", "none", "nor", "neither", "without", "avoid", "except", "unless", "only", "just",
    "instead", "rather", "but", "all", "every", "each", "both", "either", "any", "some", "more", "most", "less",
    "least", "few", "fewer", "many", "much", "several", "always", "also", "too", "very", "first", "last",
    "again", "else", "other", "another", "than", "same", "different", "if", "or", "and", "then", "before", "after",
})

#One edit the Optimizer submits. op "delete" with an empty find deletes the whole sentence
class Edit(BaseModel):
    sentence: int
    op: Literal["delete", "replace"]
    find: str
    replaceWith: str

#What submit_rewrite takes: no edits means the prompt is left as is
class EditSubmission(BaseModel):
    edits: list[Edit]

#submit_rewrite's input schema, written out instead of generated: strict tools need every object closed
#(additionalProperties false), and pydantic would put Edit behind a $ref
EDIT_SUBMISSION_SCHEMA = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "description": "Edits to the numbered sentences. Empty to leave the prompt as it is.",
            "items": {
                "type": "object",
                "properties": {
                    "sentence": {"type": "integer", "description": "Number of the sentence to edit."},
                    "op": {"type": "string", "enum": ["delete", "replace"]},
                    "find": {"type": "string", "description": (
                        "The exact words to delete or replace, copied from that sentence. Empty with delete "
                        "deletes the whole sentence.")},
                    "replaceWith": {"type": "string", "description": "The new words for replace. Empty for delete."},
                },
                "required": ["sentence", "op", "find", "replaceWith"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["edits"],
    "additionalProperties": False,
}

#One piece of the prompt. number is None for the whitespace between sentences, which is never edited. A code block
#or a span of pasted material (locks.pastedSpans) is one piece, which no edit may change
@dataclass(frozen=True)
class Sentence:
    start: int
    end: int
    number: int | None
    code: bool = False
    pasted: bool = False

#How a pasted piece is marked where the Optimizer reads the prompt (numberSentences)
PASTED_MARK = "(pasted text, locked)"

#A submission applied to its prompt
@dataclass
class AppliedEdits:
    text: str
    changes: list[str] = field(default_factory=list)
    #Why the edits can't be applied, one line each, for the model to fix. Empty when they applied
    problems: list[str] = field(default_factory=list)
    #Every deleted sentence or span, as it was in the prompt
    deleted: list[str] = field(default_factory=list)
    #Whether any edit wrote new words
    replaced: bool = False

"""
* @brief Splits a prompt into the numbered sentences the Optimizer's edits refer to.
* @post
* 1. Each code block is one sentence, marked code, so its lines and dots never split it. So is each span of pasted
*    material (locks.pastedSpans), marked pasted; one that runs over a code block takes the block in.
* 2. Prose is split where local_rewrite splits it (sentences.sentenceRanges), on a masked copy (auditor.maskProtected)
*    so a "." inside quoted text or an optional sentence doesn't end a sentence early, and a piece after an
*    abbreviation ("St.", "e.g.") or starting in lowercase on the same line is joined to the one before (proseRanges).
* 3. Pieces with any non-whitespace are numbered from 1 in order; whitespace between them is kept unnumbered.
* 4. The pieces cover the prompt end to end, so joining them gives it back exactly.
"""
def splitSentences(prompt: str) -> list[Sentence]:
    masked = maskProtected(prompt)
    pieces: list[tuple[int, int, bool, bool]] = []
    position = 0
    for start, end, pasted in lockedRanges(prompt):
        pieces += [(first, last, False, False) for first, last in proseRanges(masked, position, start)]
        pieces.append((start, end, not pasted, pasted))
        position = end
    pieces += [(start, end, False, False) for start, end in proseRanges(masked, position, len(masked))]

    sentences, number = [], 0
    for start, end, code, pasted in pieces:
        if prompt[start:end].strip():
            number += 1
            sentences.append(Sentence(start, end, number, code, pasted))
        else:
            sentences.append(Sentence(start, end, None))
    return sentences

#The code blocks and pasted spans of a prompt as sorted (start, end, pasted) ranges. A pasted span that overlaps a
#code block takes it in, so no two ranges overlap
def lockedRanges(prompt: str) -> list[tuple[int, int, bool]]:
    ranges = [[start, end, True] for start, end in pastedSpans(prompt)]
    for block in CODE_BLOCK_RE.finditer(prompt):
        overlapping = [item for item in ranges if item[0] < block.end() and block.start() < item[1]]
        if overlapping:
            for item in overlapping:
                item[0], item[1] = min(item[0], block.start()), max(item[1], block.end())
        else:
            ranges.append([block.start(), block.end(), False])
    merged: list[list] = []
    for start, end, pasted in sorted(ranges):
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
            merged[-1][2] = merged[-1][2] or pasted
        else:
            merged.append([start, end, pasted])
    return [(start, end, pasted) for start, end, pasted in merged]

#Sentence ranges in masked[start:end], as offsets into masked, with a piece that continues the sentence before it
#(after an abbreviation, or starting in lowercase, on the same line) joined to that one
def proseRanges(masked: str, start: int, end: int) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for pieceStart, pieceEnd in sentenceRanges(masked[start:end]):
        pieceStart, pieceEnd = start + pieceStart, start + pieceEnd
        piece = masked[pieceStart:pieceEnd]
        if ranges and piece.strip() and piece[:1] in " \t":
            before = masked[ranges[-1][0]:ranges[-1][1]]
            if before.strip() and not before.endswith("\n") and (ABBREVIATION_RE.search(before.rstrip())
                                                               or piece.lstrip()[:1].islower()):
                ranges[-1] = (ranges[-1][0], pieceEnd)
                continue
        ranges.append((pieceStart, pieceEnd))
    return ranges

"""
* @brief The prompt as numbered sentences: one "[n] sentence" line per numbered sentence.
* @post
* 1. Pasted material is marked "[n] (pasted text, locked) ..." (PASTED_MARK), so it's never edited.
* 2. With counts (the Optimizer's message and worked examples), each sentence an edit may change also shows its tokens
*    on the local count the minimum saving is measured with (tokens.localTokenCount): "[3 · 24 tok] ...". The model
*    can't count tokens, so this is how it sees which sentences are worth cutting and whether the minimum is in
*    reach. Code blocks and pasted material can't be edited, so they show none.
"""
def numberSentences(prompt: str, counts: bool = False) -> str:
    lines = []
    for sentence in splitSentences(prompt):
        if not sentence.number:
            continue
        text = prompt[sentence.start:sentence.end].strip()
        label = f"{sentence.number} · {localTokenCount(text)} tok" if counts and not (sentence.code or sentence.pasted) \
            else str(sentence.number)
        lines.append(f"[{label}] {PASTED_MARK + ' ' if sentence.pasted else ''}{text}")
    return "\n".join(lines)

#Where find starts in text: an exact match first, then ignoring capitals and curly quotes. -1 if it isn't there
def locate(text: str, find: str) -> int:
    index = text.find(find)
    if index >= 0:
        return index
    def fold(value: str) -> str:
        return value.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').lower()
    return fold(text).find(fold(find))

"""
* @brief Applies the Optimizer's edits to the prompt they were numbered against.
* @post
* 1. A delete with an empty find removes the whole sentence; any other edit removes or replaces the first
*    place find appears in that sentence (locate), after the sentence's earlier edits.
* 2. An edit on a sentence that doesn't exist, is a code block or is pasted material, a replace without find, or a
*    find the sentence doesn't contain is a problem; with any problem nothing is applied and problems lists them all.
* 3. Each edited sentence is repaired (sentences.repairSentence); one left as a fragment is a problem too.
* 4. When a sentence that started a line is removed, the line break after it goes with it and so do the spaces
*    before the next sentence, so no empty line or indent is left. If any sentence was removed, extra blank lines
*    outside code are collapsed; otherwise the prompt's own blank lines are kept, so no edits gives back the prompt.
* 5. changes has one line per edit ('removed "..."', '"..." -> "..."'), deleted the text each deletion removed.
* 6. Sentences no edit names are copied exactly. The result is stripped.
"""
def applyEdits(prompt: str, edits: list[Edit]) -> AppliedEdits:
    sentences = splitSentences(prompt)
    state = EditState(prompt, {sentence.number: sentence for sentence in sentences if sentence.number})
    applied = AppliedEdits(prompt)
    for edit in edits:
        problem = state.apply(edit, applied)
        if problem:
            applied.problems.append(problem)
    text = state.join(sentences, applied.problems)
    if applied.problems:
        applied.changes, applied.deleted, applied.replaced = [], [], False
        return applied
    applied.text = (collapseBlankLines(text) if state.removed else text).strip()
    return applied

#The sentences of one prompt while edits are applied to them (applyEdits)
class EditState:
    def __init__(self, prompt: str, numbered: dict[int, Sentence]):
        self.prompt = prompt
        self.numbered = numbered
        self.texts = {number: prompt[sentence.start:sentence.end] for number, sentence in numbered.items()}
        self.removed: set[int] = set()
        self.editedAtStart: set[int] = set()
        #Sentences where an edit at the start cut a question opening (cutsQuestionOpening)
        self.questionOpeningCut: set[int] = set()

    #Applies one edit and records it on applied. Returns why it can't be applied, or None
    def apply(self, edit: Edit, applied: AppliedEdits) -> str | None:
        number, find = edit.sentence, edit.find.strip()
        newWords = edit.replaceWith.strip() if edit.op == "replace" else ""
        if number not in self.numbered:
            return f"There's no sentence {number}: they're numbered 1 to {len(self.numbered)}."
        if self.numbered[number].code:
            return f"Sentence {number} is a code block, which is copied as is. Don't edit it."
        if self.numbered[number].pasted:
            return (f"Sentence {number} is pasted text the request works on, which is copied as is. Don't edit or "
                    "delete it.")
        if number in self.removed:
            return None
        if not find:
            if edit.op == "replace":
                return f"The replace on sentence {number} has no find: copy the words to replace from that sentence."
            original = self.prompt[self.numbered[number].start:self.numbered[number].end].strip()
            self.removed.add(number)
            applied.deleted.append(original)
            applied.changes.append(f'removed "{shorten(original)}"')
            return None

        text = self.texts[number]
        index = locate(text, find)
        if index < 0:
            return f'Sentence {number} doesn\'t contain "{shorten(find)}". Copy find from that sentence word for word.'
        if index <= len(text) - len(text.lstrip()):
            self.editedAtStart.add(number)
            if cutsQuestionOpening(find):
                self.questionOpeningCut.add(number)
        self.texts[number] = text[:index] + newWords + text[index + len(find):]
        if newWords:
            applied.replaced = True
            applied.changes.append(f'"{shorten(find)}" -> "{shorten(newWords)}"')
        else:
            applied.deleted.append(find)
            applied.changes.append(f'removed "{shorten(find)}"')
        return None

    #Joins the sentences back into one text, repairing each edited one. A fragment is added to problems
    def join(self, sentences: list[Sentence], problems: list[str]) -> str:
        parts: list[str] = []
        #The sentence before was removed from the start of a line and didn't take its own line break with it
        lineRemoved = False
        for sentence in sentences:
            original = self.prompt[sentence.start:sentence.end]
            soFar = "".join(parts)
            atLineStart = not soFar or soFar.endswith("\n")
            part = self.edited(sentence, original)
            if part is None:
                problems.append(f"Sentence {sentence.number} would be left as a fragment. Delete it whole or keep "
                                "more of it.")
                continue
            if lineRemoved:
                part = part[1:] if not part.strip() and part.startswith("\n") else part.lstrip(" \t")
            lineRemoved = sentence.number is not None and not part and atLineStart and not original.endswith("\n")
            parts.append(part)
        return "".join(parts)

    #One sentence after its edits: "" if removed, None if left as a fragment, the original if no edit named it
    def edited(self, sentence: Sentence, original: str) -> str | None:
        if sentence.number in self.removed:
            return ""
        if not sentence.number or self.texts[sentence.number] == original:
            return original
        leading = original[:len(original) - len(original.lstrip())]
        trailing = original[len(original.rstrip()):]
        part = repairSentence(self.texts[sentence.number], leading, trailing, sentence.number in self.editedAtStart,
                              sentence.number in self.questionOpeningCut)
        return part if part is None or part.strip() else ""

#Collapses runs of blank lines to one, outside code blocks
def collapseBlankLines(text: str) -> str:
    codeBlocks = [match.span() for match in CODE_BLOCK_RE.finditer(text)]
    for match in reversed(list(EXTRA_BLANK_LINES_RE.finditer(text))):
        if not any(start <= match.start() < end for start, end in codeBlocks):
            text = text[:match.start()] + "\n\n" + text[match.end():]
    return text

#Lowercase content words with common suffixes stripped, so "bulleted" in one sentence matches "bullet" in another
def contentStems(text: str) -> set[str]:
    return {stripSuffix(word) for word in (word.lower() for word in WORD_RE.findall(text)) if word not in STOP_WORDS}

#Prepositions that tie a word to the request: what language, for whom, in what form, about what
RELATION_PREPOSITIONS = frozenset({"in", "into", "for", "to", "as", "with", "using", "about", "on", "from", "like",
                                   "by", "at", "via", "per"})
#Words searched after a preposition for its object, past determiners and other stop words ("in the answer")
RELATION_WINDOW = 3

"""
* @brief The (preposition, content stem) pairs in a text: "Answer in Spanish" -> {("in", "spanish")}.
* @post
* 1. Each preposition in RELATION_PREPOSITIONS is paired with the first content word (contentStems' stem) within
*    RELATION_WINDOW words after it, skipping stop words. One with no content word in reach adds nothing.
* 2. Read on words alone, no parse: it only has to tell "in Spanish" from "the Spanish names ... in the answer".
"""
def relationPairs(text: str) -> set[tuple[str, str]]:
    words = [word.lower() for word in WORD_RE.findall(text)]
    pairs = set()
    for index, word in enumerate(words):
        if word not in RELATION_PREPOSITIONS:
            continue
        following = (later for later in words[index + 1:index + 1 + RELATION_WINDOW] if later not in STOP_WORDS)
        target = next(following, None)
        if target is not None:
            pairs.add((word, stripSuffix(target)))
    return pairs

"""
* @brief Tells whether a submission only deleted words the rewrite still says, so it can skip the Validator.
* @post
* 1. False if any edit wrote new words, or nothing was deleted.
* 2. Every deleted sentence or span must have a content word, and every content word must still be in the
*    rewrite (contentStems): "Format it as a bulleted list." deleted after "Use bullet points." still needs
*    the Validator, since "format" and "list" are gone; "Make it short." after "Keep it short." doesn't.
* 3. A deletion holding a number, a question, a negation or another qualifier (QUALIFIERS: "only", "all",
*    "too") is never covered, however its other words repeat.
* 4. Each word a preposition ties to the request (relationPairs: "in Spanish", "for experts") must be tied the same
*    way in the rewrite. The words alone aren't enough: "Answer in Spanish." deleted before "Keep the Spanish
*    product names unchanged in the answer." leaves "answer" and "Spanish" in the rewrite but drops the language
*    of the answer, and no local check reads that (style.py's check reads the rewrite word by word).
* 5. A deletion can still drop a task made of repeated words ("Write the parser." after "Write tests for the
*    parser."); findRewriteProblems' task check (intent.py) must pass before this is trusted, as it does in
*    submit_rewrite before any review.
"""
def deletionsAreCovered(applied: AppliedEdits) -> bool:
    if applied.replaced or not applied.deleted or applied.problems:
        return False
    kept = contentStems(applied.text)
    keptRelations = relationPairs(applied.text)
    for span in applied.deleted:
        words = [word.lower() for word in WORD_RE.findall(span)]
        if span.rstrip().endswith("?") or re.search(r"\d", span):
            return False
        if any(word in QUALIFIERS or word.endswith("n't") for word in words):
            return False
        content = contentStems(span)
        if not content or not content <= kept:
            return False
        if not relationPairs(span) <= keptRelations:
            return False
    return True
