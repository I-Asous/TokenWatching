import re
import textwrap
from dataclasses import dataclass
from agents.llm import redaction
from agents.text.nlp import loadNlp, parse
from agents.text.patterns import CODE_BLOCK_RE, QUOTE_RE, URL_RE

#Words that turn a sentence into a rule the rewrite has to keep ("Always use parameterized queries")
CONSTRAINT_WORDS = ["must", "never", "always", "shall", "required", "ensure", "make sure",
                    "do not", "don't", "cannot", "can't"]
#If the original rule is negative ("Never use eval"), the rewrite must still be negative
NEGATION_WORDS = ["never", "not", "no", "don't", "cannot", "can't", "without", "avoid"]
#Where the rule stops and its explanation starts. Only the part before these is locked, so
#"Always use parameterized queries to prevent SQL injection" may be shortened to "Always use parameterized queries"
REASON_WORDS = ["so that", "because", "since", "in order to", "to prevent", "to avoid",
                "to ensure", "to make sure", "which"]

def wordsRegex(words: list[str]) -> re.Pattern:
    #Matches any of the words as whole words, ignoring case
    return re.compile(r"\b(?:" + "|".join(map(re.escape, words)) + r")\b", re.IGNORECASE)

CONSTRAINT_RE = wordsRegex(CONSTRAINT_WORDS)
NEGATION_RE = wordsRegex(NEGATION_WORDS)
REASON_RE = wordsRegex(REASON_WORDS)

#Captures the code without its backticks, since that's what's locked (prompt_types' version only detects it)
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
#Words that point at material the person pasted in ("this sentence", "these notes", "the following", "below").
#Narrower than vagueness.PASTED_AFTER_COLON_RE (any 8+ words after a colon), which would also freeze instruction
#lists like "Rules: always be polite...": only material the request names is locked
MATERIAL_REFERENCE_RE = re.compile(r"\b(?:this|these|the following|below)\b", re.IGNORECASE)
#Most words between the last pointing word and the colon or paragraph end. "Make this sentence more concise without
#changing its meaning:" has 7; "this is going to sound dumb, and ... everyone at work assumes I know: what is..." has
#38, and its "this" isn't pointing at anything pasted
MAX_WORDS_AFTER_REFERENCE = 12
#Every clause that ends in a colon. The colon must be followed by whitespace, so a URL ("this https://...") or a
#time ("this 8:45 meeting") isn't read as the start of pasted text
COLON_CLAUSE_RE = re.compile(r"(?:^|(?<=[.!?:])\s|\n)([^.!?\n:]*):(?=\s)")
#The first paragraph and the blank line after it ("Rewrite this FAQ so each answer is under 40 words.\n\nQ: ...")
FIRST_PARAGRAPH_RE = re.compile(r"\A((?:(?!\n[ \t]*\n)[\s\S])+)\n[ \t]*\n")
#Material that starts with one of these is a quote or code, locked on its own, so the text after it stays editable
QUOTED_OR_CODE_START = ("\"", "“", "'", "`")
#A last line of pasted material made only of these words, with at least one THANKS_WORDS, is the person thanking
#the model, not part of the material ("Thank you so, so much, I really appreciate your help with this!"). A line
#with anything else ("Thanks, Anna", "Thanks for your patience, we ship Friday") stays part of it
THANKS_WORDS = frozenset({"thank", "thanks", "thx", "appreciate", "appreciated", "grateful", "cheers"})
CLOSING_WORDS = THANKS_WORDS | frozenset({
    "you", "so", "much", "very", "a", "lot", "ton", "in", "advance", "again", "many", "i", "i'd", "i'm", "really",
    "truly", "greatly", "deeply", "it", "this", "that", "your", "the", "any", "all", "help", "time", "assistance",
    "with", "for", "me", "would", "be", "is", "are", "you're", "lifesaver", "and", "just", "super", "kindly"})
STEP_RE = re.compile(r"^\s*(?:\d+[.)]|step\s+\d+[:.)]?)\s+(.+)$", re.IGNORECASE | re.MULTILINE)
STEP_MARKER_RE = re.compile(r"^\s*(?:\d+[.)]|step\s+\d+[:.)]?)\s+", re.IGNORECASE | re.MULTILINE)
#"one" is left out: it's more often a pronoun ("the best one") than a count
NUMBER_WORDS = {"two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
                "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "fifteen": "15", "twenty": "20",
                "thirty": "30", "fifty": "50", "hundred": "100"}
#Whole numbers only, so "q3" and "v2" aren't numbers, but "3-day" and "$50" are
NUMBER_RE = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?!\w)|\b(?:" + "|".join(NUMBER_WORDS) + r")\b", re.IGNORECASE)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
WORD_RE = re.compile(r"[a-z]+")

MATCH_SHARE = 0.6 #share of a rule's content words that one sentence of the rewrite must contain
DUPLICATE_SIMILARITY = 0.8 #rules this similar count as one, so removing a repeated rule is allowed
URL_TRAILING_PUNCTUATION = ".,;:!?'\""

#when no spaCy model
FALLBACK_STOP_WORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "of", "to", "in", "on", "at", "for", "with", "by",
    "from", "as", "is", "are", "be", "it", "this", "that", "these", "those", "you", "your", "i", "me",
    "my", "we", "our", "they", "them", "do", "does", "not", "no", "never", "always", "must", "shall",
    "should", "can", "will", "would", "could", "all", "any", "each", "every", "so", "then", "than",
})

@dataclass(frozen=True)
class Lock:
    kind: str #"code block", "inline code", "url", "pasted", "quoted", "framing", "constraint", "step" or "number"
    text: str
    context: str = "" #for numbers: the sentence it came from, so the reason says which number

#Whether this text points at pasted material: a pointing word with at most MAX_WORDS_AFTER_REFERENCE words after it
def namesMaterial(text: str) -> bool:
    references = list(MATERIAL_REFERENCE_RE.finditer(text))
    return bool(references) and len(text[references[-1].end():].split()) <= MAX_WORDS_AFTER_REFERENCE

"""
* @brief Finds where the material a prompt asks to be worked on starts: a transcript, notes, an FAQ, a letter.
* @post
* 1. The material follows a clause that names it (namesMaterial: "this transcript", "these notes", "the following",
*    "below") and ends in a colon, or a first paragraph that names it or ends in a colon, followed by a blank line.
*    Code blocks are masked first, newlines included, so "this:" or a blank line inside code isn't a start.
* 2. Material that starts with a quote or code returns None: QUOTE_RE and the code locks already cover it, and the
*    text after it ('Proofread this: "..." Thanks!') stays editable.
* 3. Otherwise returns the offset of its first character. It runs to the end of the prompt (see pastedSpans
*    for the closing thanks that may follow it).
* 4. None when there's no such material.
"""
def findPastedMaterial(prompt: str) -> int | None:
    masked = CODE_BLOCK_RE.sub(lambda match: "x" * len(match.group(0)), prompt)
    ends = [match.end() for match in COLON_CLAUSE_RE.finditer(masked) if namesMaterial(match.group(1))]
    paragraph = FIRST_PARAGRAPH_RE.match(masked)
    if paragraph and MATERIAL_REFERENCE_RE.search(paragraph.group(1)) and (
            namesMaterial(paragraph.group(1)) or paragraph.group(1).rstrip().endswith(":")):
        ends.append(paragraph.end())
    if not ends:
        return None
    end = min(ends)
    start = end + len(prompt[end:]) - len(prompt[end:].lstrip())
    if start >= len(prompt) or prompt.startswith(QUOTED_OR_CODE_START, start):
        return None
    return start

#A line that only thanks the model (THANKS_WORDS and CLOSING_WORDS), not part of anything pasted
def isClosingLine(line: str) -> bool:
    words = set(re.findall(r"[a-z']+", line.lower().replace("’", "'")))
    return bool(words & THANKS_WORDS) and words <= CLOSING_WORDS

#Kinds of material a label or a reference names ("Given the text:", "Article:", "the passage above")
MATERIAL_NOUNS = (r"(?:text\s+material|blog\s+post|text|passage|article|material|context|paragraph|story|document|"
                  r"e-?mail|transcript|review|essay|excerpt|post|report|letter|poem|speech|notes|input)")
#A label that starts material, read only at a boundary (labelAtBoundary): "Given the text:", "Here is a piece of
#text:", "Given material:", "Article:", "Sentences (A = ... / B = ...):"
MATERIAL_FIRST_LABEL_RE = re.compile(
    rf"(?:(?:given|here\s+is|here's|consider)\s+(?:(?:the|a|an|this)\s+)?(?:piece\s+of\s+)?(?:given\s+)?"
    rf"{MATERIAL_NOUNS}|{MATERIAL_NOUNS}|sentences?)\s*(?:\([^)\n]{{0,80}}\))?\s*:", re.IGNORECASE)
#A label after the question that says the material comes next: "...? Answer according to: <article>"
QUESTION_FIRST_LABEL_RE = re.compile(r"(?:answer|generate|respond|reply|write)\s+(?:according\s+to|based\s+on)\s*:",
                                     re.IGNORECASE)
#A question followed straight by a colon and the material: "Can you summarize the Glickman Lectureship? : Each year..."
QUESTION_COLON_RE = re.compile(r"\?[ \t]*:(?=\s)")
#Where the request after material starts: "Based on the passage above, ...", "...\nQuestion/Instruction: ...",
#"The answer is:"
MATERIAL_END_RE = re.compile(
    rf"based\s+on\s+(?:the\s+|this\s+)?{MATERIAL_NOUNS}\s+(?:above|provided|given)"
    r"|(?:^|\n)[ \t]*(?:question(?:/instruction)?|instruction|task|query)\s*:"
    r"|\bthe\s+answer\s+is\s*:", re.IGNORECASE)
#First words of a line or sentence that asks the model for something (a question, or a request)
REQUEST_START_RE = re.compile(
    r"^\W*(?:summarize|summarise|explain|describe|what|what's|how|why|who|whom|whose|which|when|where|can|could|"
    r"would|will|please|choose|select|list|give|provide|write|identify|compare|discuss|paraphrase|translate|"
    r"generate|create|tell|is|are|does|do|did|based)\b", re.IGNORECASE)
#An instruction aimed at the model, which material doesn't open with
ADDRESSES_MODEL_RE = re.compile(r"\b(?:can|could|would|will)\s+(?:you|u)\b|\bplease\b|\bhelp\s+me\b|\bi\s+(?:need|want)\b",
                                re.IGNORECASE)
#An unlabeled article followed by a question about it (pastedSpans 5): the prompt, the material and the question
#must be at least / at most this many words. Tune on real prompts
MIN_WORDS_UNLABELED_PROMPT = 150
MIN_WORDS_UNLABELED_MATERIAL = 100
MAX_WORDS_FINAL_REQUEST = 60
#Least words before "Based on the passage above" for what's before it to be the passage
MIN_WORDS_BEFORE_END_MARKER = 30
#Most words before a material label for it to open the prompt, so the request comes after the material
MAX_WORDS_BEFORE_OPENING_LABEL = 5

#A line of code pasted without a fence (pastedSpans 6). Case-sensitive, so a prose line starting "Return the list"
#isn't code. Strong lines are what code looks like and prose doesn't: a PHP tag, a $variable, an import, a definition,
#an assignment ("x = 1", "lm1 <- lm(...)"), or a call opening the line ("print(x)", "mail($to);")
UNFENCED_CODE_LINE_RE = re.compile(
    r"^[ \t]*(?:<\?php\b|\?>[ \t]*$|\$\w+|@\w+(?:\(|[ \t]*$)|(?:import|from)[ \t]+[\w.]+(?:[ \t]+(?:import|as)\b|[ \t]*;?[ \t]*$)"
    r"|def[ \t]+\w+[ \t]*\(|class[ \t]+\w+[ \t]*[:({]|function[ \t]*\w*[ \t]*\(|#include\b"
    r"|(?:const|let|var)[ \t]+\w+[ \t]*=|(?:public|private|protected|static)[ \t]+[\w<>\[\]]+[ \t]+\w+[ \t]*[({=;]"
    r"|[A-Za-z_][\w.]*(?:\[[^\]\n]*\])?[ \t]*(?:[-+*/%.:]?=(?!=)|<-)[ \t]*\S"
    r"|(?:echo|print|return|puts)[ \t]+[^\n]*;[ \t]*$"
    r"|[A-Za-z_][\w.]*\([^\n]*\)[ \t]*;?[ \t]*$)", re.MULTILINE)
#A line that only belongs to code next to strong lines: a comment, a closing bracket, or a line ending in ";" or "{".
#A run of these alone (a list with ";" after each item, "# Heading" lines) isn't code
CODE_CONTINUATION_LINE_RE = re.compile(r"^[ \t]*(?://|/\*|\*|#[ \t]|[}\])]+[;,]?[ \t]*$|[^\n]*[;{][ \t]*$)")
#Least lines, and least strong ones among them, for a run of lines to be pasted code
MIN_UNFENCED_CODE_LINES = 3
MIN_STRONG_CODE_LINES = 2

#A line that says what the block after it is ("Here's my attempt at rewriting the prompt:", "And here's an example
#in Python:"): without it the model reads the block as something else, a prompt to carry out instead of one to review,
#or finished code as code to change. Only a whole line or sentence ending in a colon at the end of its line
FRAMING_RE = re.compile(
    r"(?:^|(?<=[.!?])[ \t]+)((?:(?:and|so|also|then|now),?[ \t]+)?"
    r"(?:here(?:'s|[ \t]+is|[ \t]+are)|below[ \t]+(?:is|are)|the[ \t]+following[ \t]+(?:is|are)|attached[ \t]+(?:is|are))"
    r"\b[^\n.!?:]*:)[ \t]*$", re.IGNORECASE | re.MULTILINE)
#Framing that only introduces the person's own request ("Here's what I need:", "Here is my question:"): it's
#preamble, so it may still be cut
REQUEST_FRAMING_RE = re.compile(
    r"\bhere(?:'s|\s+is|\s+are)\s+(?:what\s+i\b|how\s+i\b|my\s+(?:question|request|ask)\b|the\s+(?:deal|thing)\b)",
    re.IGNORECASE)
#Most words in a framing line, so a long request that happens to end in a colon stays editable
MAX_FRAMING_WORDS = 20

#Whether a label at index starts the prompt, a line, or a sentence ("...? Answer according to:")
def labelAtBoundary(text: str, index: int) -> bool:
    before = text[:index].rstrip(" \t")
    return not before or before.endswith(("\n", ".", "!", "?", ":"))

#Whether this line or sentence asks the model for something in at most MAX_WORDS_FINAL_REQUEST words
def isRequest(piece: str) -> bool:
    return len(piece.split()) <= MAX_WORDS_FINAL_REQUEST and bool(
        piece.rstrip().endswith(("?", ":")) or REQUEST_START_RE.match(piece))

"""
* @brief Where the request at the end of text[start:end] starts, as an offset into text, or None.
* @post
* 1. The last line when it's a request (isRequest) and something comes before it.
* 2. Otherwise the last sentence of the last line, when that's a request: a question can end the article's own
*    last paragraph ("...since 2010. Who is Leah Bazalgette?").
"""
def finalRequest(text: str, start: int, end: int) -> int | None:
    body = text[start:end].rstrip()
    lineStart = body.rfind("\n") + 1
    if lineStart and isRequest(body[lineStart:]):
        return start + lineStart
    pieces = [match.end() for match in re.finditer(r"(?<=[.!?])[ \t]+(?=\S)", body) if match.end() > lineStart]
    if pieces and isRequest(body[pieces[-1]:]):
        return start + pieces[-1]
    return None

#Where material starting at start ends: before the request that follows it (MATERIAL_END_RE, or its last line when
#that's a request, finalRequest), else the end of the prompt
def materialEnd(text: str, start: int, requestFollows: bool) -> int:
    marker = MATERIAL_END_RE.search(text, start)
    if marker and marker.start() > start:
        return marker.start()
    if requestFollows:
        last = finalRequest(text, start, withoutClosingLines(text, start))
        if last is not None:
            return last
    return len(text)

#Where text[start:] ends once trailing blank lines and lines that only thank the model (isClosingLine) are left out
def withoutClosingLines(text: str, start: int) -> int:
    end = len(text.rstrip())
    while end > start:
        lineStart = text.rfind("\n", start, end) + 1
        if lineStart <= start or not isClosingLine(text[lineStart:end]):
            break
        end = len(text[:lineStart].rstrip())
    return end

#The text between start and end with the whitespace around it and any closing thanks lines (isClosingLine) left out,
#as a span, or None when nothing is left
def trimSpan(text: str, start: int, end: int) -> tuple[int, int] | None:
    piece = text[start:end]
    lines = piece.rstrip().split("\n")
    while len(lines) > 1 and (not lines[-1].strip() or isClosingLine(lines[-1])):
        lines.pop()
    piece = "\n".join(lines)
    left = len(piece) - len(piece.lstrip())
    right = len(piece.rstrip())
    return (start + left, start + right) if right > left else None

"""
* @brief Every span of a prompt that is material the person pasted for the model to work on, so it's never edited.
* @post
* 1. findPastedMaterial's material (a clause naming it, "Proofread this email:"), with its closing thanks left out.
* 2. Material after a label at the start of the prompt, a line or a sentence (MATERIAL_FIRST_LABEL_RE: "Given the
*    text:", "Here is a piece of text:", "Given material:", "Article:"). It ends where the request after it starts
*    (MATERIAL_END_RE: "Based on the passage above", "Question:", "The answer is:"), or, for a label that opens the
*    prompt (MAX_WORDS_BEFORE_OPENING_LABEL), before its last line or sentence when that asks for something
*    (finalRequest); else at the end of the prompt.
* 3. Material after a question that says it comes next ("...? Answer according to:", "Generate according to:", or
*    "...?:" straight after the question), to the end of the prompt.
* 4. Material before "Based on the passage above" (and the like) with no label, when at least
*    MIN_WORDS_BEFORE_END_MARKER words come before it.
* 5. An unlabeled article (at least MIN_WORDS_UNLABELED_MATERIAL words, in a prompt of MIN_WORDS_UNLABELED_PROMPT)
*    followed by a last line or sentence that asks about it, when the article's first sentence doesn't ask the model
*    for anything (REQUEST_START_RE, ADDRESSES_MODEL_RE): a request with a long brief stays editable.
* 6. Code pasted without a fence (unfencedCode): from the first line of a run of code lines to where the request after
*    it starts (materialEnd: a last line or sentence that asks for something stays editable), else the end of the
*    prompt, so prose between pasted code blocks (an explanation of each example) is locked with them. Found whatever
*    the other rules find.
* 7. Read with code blocks masked, so a label inside code isn't a start; a span may run over a code block.
* 8. Returns (start, end) offsets into prompt, sorted, with overlapping spans merged; empty when there's none.
*    Erring toward a span only costs savings (its words can't be cut), never meaning, so the rules lean wide.
"""
def pastedSpans(prompt: str) -> list[tuple[int, int]]:
    text = CODE_BLOCK_RE.sub(lambda match: "x" * len(match.group(0)), prompt)
    spans = []
    legacy = findPastedMaterial(prompt)
    if legacy is not None:
        spans.append(trimSpan(prompt, legacy, len(prompt)))
    for label in MATERIAL_FIRST_LABEL_RE.finditer(text):
        if labelAtBoundary(text, label.start()):
            #A label that opens the prompt has the request after the material ("Given the text: ...\nSummarize it."); one
            #after the request has the material last ("Question: ...?\n\nGiven material: ..."), even if its own last
            #line is a question
            requestFollows = len(text[:label.start()].split()) <= MAX_WORDS_BEFORE_OPENING_LABEL
            spans.append(trimSpan(prompt, label.end(), materialEnd(text, label.end(), requestFollows)))
    for label in [*QUESTION_FIRST_LABEL_RE.finditer(text), *QUESTION_COLON_RE.finditer(text)]:
        if labelAtBoundary(text, label.start()) or label.group(0).startswith("?"):
            spans.append(trimSpan(prompt, label.end(), len(prompt)))
    spans = [span for span in spans if span]
    if not spans:
        spans.append(fallbackSpan(prompt, text))
    code = unfencedCode(text)
    if code is not None:
        spans.append(trimSpan(prompt, code, materialEnd(text, code, requestFollows=True)))
    return mergeSpans([span for span in spans if span])

#pastedSpans 4 and 5, read only when no label or reference found material
def fallbackSpan(prompt: str, text: str) -> tuple[int, int] | None:
    marker = MATERIAL_END_RE.search(text)
    if marker and marker.group(0).lower().startswith("based") and \
            len(text[:marker.start()].split()) >= MIN_WORDS_BEFORE_END_MARKER:
        return trimSpan(prompt, 0, marker.start())
    return unlabeledArticle(prompt, text)

"""
* @brief Where code pasted without a fence starts, as an offset into text (code blocks already masked), or None.
* @post
* 1. A run is consecutive lines that are each code (UNFENCED_CODE_LINE_RE) or belong next to it
*    (CODE_CONTINUATION_LINE_RE). A blank line inside a run doesn't end it when code follows it.
* 2. The first run with at least MIN_UNFENCED_CODE_LINES lines, MIN_STRONG_CODE_LINES of them strong, counts.
* 3. Returns the offset of its first line's first character.
"""
def unfencedCode(text: str) -> int | None:
    runStart, lines, strong = None, 0, 0
    offset = 0
    for line in text.splitlines(keepends=True):
        content = line.rstrip("\n")
        isStrong = bool(UNFENCED_CODE_LINE_RE.match(content))
        if isStrong or CODE_CONTINUATION_LINE_RE.match(content):
            if runStart is None:
                runStart = offset
            lines += 1
            strong += isStrong
            if lines >= MIN_UNFENCED_CODE_LINES and strong >= MIN_STRONG_CODE_LINES:
                return runStart
        elif content.strip():
            runStart, lines, strong = None, 0, 0
        offset += len(line)
    return None

#pastedSpans 5: an unlabeled article and a last line or sentence that asks about it, or None
def unlabeledArticle(prompt: str, text: str) -> tuple[int, int] | None:
    if len(text.split()) < MIN_WORDS_UNLABELED_PROMPT:
        return None
    last = finalRequest(text, 0, len(text))
    if last is None or len(text[:last].split()) < MIN_WORDS_UNLABELED_MATERIAL:
        return None
    firstSentence = re.split(r"(?<=[.!?])\s+|\n", text.lstrip(), maxsplit=1)[0]
    if REQUEST_START_RE.match(firstSentence) or ADDRESSES_MODEL_RE.search(firstSentence):
        return None
    return trimSpan(prompt, 0, last)

#Sorted spans with overlapping or touching ones joined
def mergeSpans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged

#Curly quotes made straight and every run of whitespace one space, so re-wrapped or re-indented text still matches
def normalizeText(text: str) -> str:
    return " ".join(text.replace("“", "\"").replace("”", "\"").replace("‘", "'").replace("’", "'").split())

#Whether part appears in text word for word, ignoring spacing and quote style, and not inside a longer word
def containsVerbatim(text: str, part: str) -> bool:
    part = normalizeText(part)
    return re.search(rf"(?<!\w){re.escape(part)}(?!\w)", normalizeText(text)) is not None

"""
* @brief Finds the numbers in a prompt's prose and the sentence each one is in.
* @post
* 1. Code blocks, inline code, URLs and step markers ("1.", "Step 2:") are removed first:
*    they're locked on their own, and "1." isn't a count.
* 2. Number words become digits ("five" -> "5") and thousands commas are dropped ("1,000" -> "1000"),
*    so a rewrite may write a number either way.
* 3. Returns {number: first sentence it appears in}, in order of appearance.
"""
def findNumbers(text: str) -> dict[str, str]:
    prose = URL_RE.sub(" ", INLINE_CODE_RE.sub(" ", CODE_BLOCK_RE.sub("\n", text)))
    prose = STEP_MARKER_RE.sub("", prose)
    numbers: dict[str, str] = {}
    for sentence in splitSentences(prose):
        for match in NUMBER_RE.finditer(sentence):
            value = match.group(0).lower()
            value = NUMBER_WORDS.get(value, re.sub(r"(?<=\d),(?=\d{3}\b)", "", value))
            numbers.setdefault(value, sentence)
    return numbers

"""
* @brief Reduces text to its set of content words, so two sentences can be compared by meaning-carrying words.
* @post
* 1. With the spaCy model: lowercase lemmas of alphabetic, non-stop-word tokens ("queries" -> "query").
* 2. Without it: lowercase words minus a small stop-word list, with common suffixes stripped.
* 3. Both texts in a comparison go through the same path, so they stay comparable.
"""
def contentWords(text: str) -> set[str]:
    nlp = loadNlp()
    if nlp is not None:
        return {token.lemma_.lower() for token in parse(text) if token.is_alpha and not token.is_stop}
    return {stripSuffix(word) for word in WORD_RE.findall(text.lower()) if word not in FALLBACK_STOP_WORDS}

def stripSuffix(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word

def normalizeCode(text: str) -> str:
    #Trailing spaces and surrounding blank lines don't matter, indentation does (Python)
    return "\n".join(line.rstrip() for line in text.strip().splitlines())

def containsExactly(text: str, part: str) -> bool:
    #Whole match only, so `orders` isn't found inside "reorders". Backticks around it are optional
    return re.search(rf"(?<!\w){re.escape(part)}(?!\w)", text) is not None

def splitSentences(text: str) -> list[str]:
    return [sentence.strip() for sentence in SENTENCE_SPLIT_RE.split(text) if sentence.strip()]

def ruleWords(sentence: str) -> set[str]:
    return contentWords(REASON_RE.split(sentence, maxsplit=1)[0])

def shorten(text: str) -> str:
    return textwrap.shorten(" ".join(text.split()), width=80, placeholder="...")

"""
* @brief The lines of a prompt that say what the block after them is (FRAMING_RE), for the "framing" lock.
* @post
* 1. A whole line, or the last sentence of one, that starts "Here's", "Here is/are", "Below is/are", "The following
*    is/are" or "Attached is/are" (an "And"/"So"/"Also"... may come first) and ends in a colon at the end of the line.
* 2. Not one that only introduces the person's own request (REQUEST_FRAMING_RE: "Here's what I need:"), one over
*    MAX_FRAMING_WORDS words, one inside a code block, or one inside a pasted span (spans), which is locked already.
* 3. Returned in order, as written.
"""
def framingLines(prompt: str, spans: list[tuple[int, int]]) -> list[str]:
    text = CODE_BLOCK_RE.sub(lambda match: "x" * len(match.group(0)), prompt)
    lines = []
    for match in FRAMING_RE.finditer(text):
        line = match.group(1).strip()
        start = match.start(1)
        if (REQUEST_FRAMING_RE.search(line) or len(line.split()) > MAX_FRAMING_WORDS
                or any(begin <= start < end for begin, end in spans)):
            continue
        lines.append(line)
    return lines

"""
* @brief Finds the parts of a prompt that an optimized rewrite must keep.
* @post
* 1. Code blocks, inline code and URLs are locked exactly.
* 2. Each span of pasted material (pastedSpans) is locked word for word, and so is the text inside each quote
*    outside findPastedMaterial's. Editing either does the task instead of leaving it to the model ("make this sentence
*    concise: ..." with the sentence already shortened). Spacing and quote style may change.
* 2b. Each line that says what the block after it is (framingLines: "Here's my attempt at rewriting the prompt:") is
*    locked word for word, outside pasted spans.
* 3. Sentences with a rule word (must, never, always, do not...) are locked as constraints.
*    Code blocks are removed first, so code doesn't count as a sentence.
* 4. A constraint that repeats an earlier one is skipped, so deduplicating rules stays allowed.
* 5. Numbered lines ("1. ...", "Step 2: ...") are locked as steps, in order.
* 6. Every number in the prose is locked ("under 300 words", "5 names"). Constraints only compare
*    words, so without this "Never return more than 100 rows" -> "...10 rows" would pass.
* 7. The locks are returned in the order above.
"""
def extractLocks(prompt: str) -> list[Lock]:
    prompt = prompt.replace("’", "'") #curly apostrophes, so "don’t" matches "don't" in the word lists
    locks = [Lock("code block", block) for block in CODE_BLOCK_RE.findall(prompt)]
    prose = CODE_BLOCK_RE.sub("\n", prompt)

    locks += [Lock("inline code", code) for code in INLINE_CODE_RE.findall(prose)]
    locks += [Lock("url", url.rstrip(URL_TRAILING_PUNCTUATION)) for url in URL_RE.findall(prose)]

    spans = pastedSpans(prompt)
    locks += [Lock("pasted", prompt[start:end]) for start, end in spans]
    beforeMaterial = CODE_BLOCK_RE.sub("\n", prompt[:findPastedMaterial(prompt)])
    locks += [Lock("quoted", quote.group(0)[1:-1]) for quote in QUOTE_RE.finditer(beforeMaterial)
              if quote.group(0)[1:-1].strip()]
    locks += [Lock("framing", line) for line in framingLines(prompt, spans)]

    seenRules: list[set[str]] = []
    for sentence in splitSentences(prose):
        if not CONSTRAINT_RE.search(sentence):
            continue
        words = ruleWords(sentence)
        if not words:
            continue
        if any(len(words & earlier) / len(words | earlier) >= DUPLICATE_SIMILARITY for earlier in seenRules):
            continue
        seenRules.append(words)
        locks.append(Lock("constraint", sentence))

    locks += [Lock("step", step.strip()) for step in STEP_RE.findall(prose)]
    locks += [Lock("number", value, sentence) for value, sentence in findNumbers(prompt).items()]
    return locks

"""
* @brief Checks one constraint sentence against the rewrite.
* @post
* 1. The constraint is kept if one sentence of the rewrite contains at least MATCH_SHARE
*    of the rule's content words (the explanation after "to prevent", "because"... doesn't count).
* 2. If the original rule is negative, that sentence must be negative too, otherwise the
*    meaning flipped ("Never use eval" -> "Use eval").
* 3. Returns None if kept, otherwise the reason it broke.
"""
def checkConstraint(constraint: str, rewriteSentences: list[str]) -> str | None:
    words = ruleWords(constraint)
    negative = bool(NEGATION_RE.search(constraint))
    flipped = False
    for sentence in rewriteSentences:
        if len(words & contentWords(sentence)) / len(words) < MATCH_SHARE:
            continue
        if negative and not NEGATION_RE.search(sentence):
            flipped = True
            continue
        return None
    if flipped:
        return f'constraint flipped (the "not" was lost): "{shorten(constraint)}"'
    return f'constraint dropped: "{shorten(constraint)}"'

#Words every framing line has, which say nothing about the block ("Here's", "is", "the")
FRAMING_FILLER_WORDS = frozenset({"here", "below", "following", "attach", "attached"})

"""
* @brief Whether a framing line (framingLines) survives in the rewrite.
* @post
* 1. Kept when one sentence of the rewrite has at least MATCH_SHARE of its content words, "here", "below" and the
*    like left out (FRAMING_FILLER_WORDS): "Here's my docker-compose file:" -> "My docker-compose file:" keeps it.
*    Verbatim was too strict: on q0-hf, 10 of the 13 rewrites it refused had only reworded a label, which the judge
*    passed. What a deletion loses ("Here's the code I've tried so far:", hf-698099) is still refused.
* 2. A line with no content words left is always kept.
"""
def framingKept(line: str, rewriteSentences: list[str]) -> bool:
    words = contentWords(line) - FRAMING_FILLER_WORDS
    if not words:
        return True
    return any(len(words & contentWords(sentence)) / len(words) >= MATCH_SHARE for sentence in rewriteSentences)

"""
* @brief Checks that every numbered step survived, in the same order.
* @post
* 1. Each original step must match a numbered line of the rewrite (same MATCH_SHARE rule as constraints).
* 2. A step that matches an earlier line than the step before it is reported as out of order.
* 3. Returns the list of reasons (empty if every step is kept in order).
"""
def checkSteps(steps: list[str], rewrite: str) -> list[str]:
    rewriteSteps = [contentWords(step) for step in STEP_RE.findall(CODE_BLOCK_RE.sub("\n", rewrite))]
    reasons = []
    lastMatch = -1
    for number, step in enumerate(steps, start=1):
        words = contentWords(step)
        if not words:
            continue
        match = next((index for index, candidate in enumerate(rewriteSteps)
                      if len(words & candidate) / len(words) >= MATCH_SHARE), None)
        if match is None:
            reasons.append(f'step {number} dropped: "{shorten(step)}"')
        elif match < lastMatch:
            reasons.append(f'step {number} moved out of order: "{shorten(step)}"')
        else:
            lastMatch = match
    return reasons

"""
* @brief Compares an optimized rewrite against the original prompt's locks. Runs locally, no API call.
* @post
* 1. Code blocks, inline code and URLs must appear exactly in the rewrite (code compared line by line,
*    ignoring trailing spaces).
* 2. Pasted material and quoted text must appear word for word (spacing and quote style may change).
* 3. Constraints must survive in some sentence of the rewrite, with negations kept.
* 4. Numbered steps must all survive, in order.
* 5. Every number must still appear in the rewrite's prose (written as digits or as a word),
*    and the rewrite may not add a number the original didn't have.
*   5b. Every private value (agents/llm/redaction.py: secrets, emails, phone numbers...) must still appear exactly, and no
*       redaction placeholder ([EMAIL_1]) may be left in: the model sees placeholders, so one it dropped or mangled
*       would lose the value.
* 6. A list of readable reasons is returned, one per broken lock (empty if the rewrite keeps everything).
*    The reasons are written so they can be passed straight back to the Optimizer as a RejectedAttempt.
"""
def findBrokenLocks(prompt: str, rewrite: str) -> list[str]:
    prompt = prompt.replace("’", "'")
    rewrite = rewrite.replace("’", "'")
    if prompt.strip() == rewrite.strip():
        return []

    locks = extractLocks(prompt)
    normalizedRewrite = normalizeCode(rewrite)
    rewriteSentences = splitSentences(CODE_BLOCK_RE.sub("\n", rewrite))
    rewriteNumbers = findNumbers(rewrite)
    reasons = []

    for lock in locks:
        if lock.kind == "code block" and normalizeCode(lock.text) not in normalizedRewrite:
            reasons.append(f'code block changed or dropped: "{shorten(lock.text)}"')
        elif lock.kind in ("inline code", "url") and not containsExactly(rewrite, lock.text):
            reasons.append(f'{lock.kind} changed or dropped: "{lock.text}"')
        elif lock.kind == "pasted" and not containsVerbatim(rewrite, lock.text):
            reasons.append(f'pasted text changed or dropped (it\'s what the request works on, so copy it word for '
                           f'word): "{shorten(lock.text)}"')
        elif lock.kind == "quoted" and not containsVerbatim(rewrite, lock.text):
            reasons.append(f'quoted text changed or dropped (copy it word for word): "{shorten(lock.text)}"')
        elif lock.kind == "framing" and not framingKept(lock.text, rewriteSentences):
            reasons.append(f'framing line dropped (it says what the text after it is; keep what it says, the wording '
                           f'may change): "{shorten(lock.text)}"')
        elif lock.kind == "constraint":
            reason = checkConstraint(lock.text, rewriteSentences)
            if reason:
                reasons.append(reason)
        elif lock.kind == "number" and lock.text not in rewriteNumbers:
            reasons.append(f'number dropped or changed: "{lock.text}" (in "{shorten(lock.context)}")')

    steps = [lock.text for lock in locks if lock.kind == "step"]
    reasons += checkSteps(steps, rewrite)

    for value in redaction.privateValues(prompt):
        if value not in rewrite:
            reasons.append(f'private value dropped or changed (keep it exactly as written): "{value}"')
    for placeholder in redaction.strayPlaceholders(prompt, rewrite):
        reasons.append(f'placeholder left in the rewrite instead of its value: "{placeholder}"')

    #A number the person never gave is a guess ("a short story" -> "a 500-word story"), and guessing changes the request
    originalNumbers = {lock.text for lock in locks if lock.kind == "number"}
    for value in rewriteNumbers:
        if value not in originalNumbers:
            reasons.append(f'number added that the original didn\'t give: "{value}" (don\'t guess details the person didn\'t state)')
    return reasons


if __name__ == "__main__":
    original = ("You are a SQL assistant. Please write queries for our `orders` table. "
                "Always use parameterized queries to prevent SQL injection. Never return more than 100 rows.\n"
                "1. Read the question.\n2. Write the query.\n3. Explain it in one sentence.")
    rewrites = {
        "keeps everything": ("SQL assistant for the `orders` table. Always use parameterized queries. "
                             "Never return more than 100 rows.\n1. Read the question.\n2. Write the query.\n3. Explain it in one sentence."),
        "drops the SQL rule": ("SQL assistant for the `orders` table. Never return more than 100 rows.\n"
                               "1. Read the question.\n2. Write the query.\n3. Explain it in one sentence."),
        "flips a rule, drops a step": ("SQL assistant for the `orders` table. Always use parameterized queries. "
                                       "Return more than 100 rows.\n1. Read the question.\n2. Write the query."),
    }
    for name, candidate in rewrites.items():
        print(f"{name}: {findBrokenLocks(original, candidate) or 'all locks kept'}")
