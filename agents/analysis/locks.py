import re
import textwrap
from dataclasses import dataclass
from agents.llm import redaction
from agents.audit.auditor import loadNlp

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

CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
URL_RE = re.compile(r"https?://[^\s)>\]]+")
#Quoted text, in double or curly quotes, or in single quotes that aren't apostrophes ("the users' table")
QUOTE_RE = re.compile(r"[\"“][^\"”]+?[\"”]|(?<!\w)'[^'\n]+?'(?!\w)")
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
    kind: str #"code block", "inline code", "url", "pasted", "quoted", "constraint", "step" or "number"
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
* 3. Otherwise returns the offset of its first character. It runs to the end of the prompt (see pastedMaterial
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

"""
* @brief The pasted material of a prompt (findPastedMaterial), as the text a rewrite must keep word for word.
* @post
* 1. From its start to the end of the prompt, stripped.
* 2. Last lines that only thank the model (isClosingLine) are left out, so a rewrite may drop them. Thanks on
*    the same line as the material stay: on one line they may belong to it (a pasted email ending "Thanks!").
* 3. None when there's no material.
"""
def pastedMaterial(prompt: str) -> str | None:
    start = findPastedMaterial(prompt)
    if start is None:
        return None
    lines = prompt[start:].strip().splitlines()
    while len(lines) > 1 and (not lines[-1].strip() or isClosingLine(lines[-1])):
        lines.pop()
    return "\n".join(lines).strip()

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
        return {token.lemma_.lower() for token in nlp(text) if token.is_alpha and not token.is_stop}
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
* @brief Finds the parts of a prompt that an optimized rewrite must keep.
* @post
* 1. Code blocks, inline code and URLs are locked exactly.
* 2. Pasted material (findPastedMaterial) is locked word for word, and so is the text inside each quote
*    outside it. Editing either does the task instead of leaving it to the model ("make this sentence
*    concise: ..." with the sentence already shortened). Spacing and quote style may change.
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

    material = pastedMaterial(prompt)
    if material:
        locks.append(Lock("pasted", material))
    beforeMaterial = CODE_BLOCK_RE.sub("\n", prompt[:findPastedMaterial(prompt)])
    locks += [Lock("quoted", quote.group(0)[1:-1]) for quote in QUOTE_RE.finditer(beforeMaterial)
              if quote.group(0)[1:-1].strip()]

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
