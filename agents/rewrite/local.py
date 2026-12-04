import re
from dataclasses import dataclass
from agents.audit.auditor import (MAX_SPANS_SHOWN, HOPE_PATTERN, maskProtected, findWordyPhraseMatches,
                                  shortFormOf, runRuleCheck)
from agents.text.patterns import CODE_BLOCK_RE
from agents.rewrite.edits import cutsQuestionOpening, contentStems
from agents.rewrite.optimizer import OptimizationResult, findRewriteProblems
from agents.analysis.locks import stripSuffix
from agents.analysis.style import STYLE_GROUPS, GROUP_OF, findStyle, styleIn
from agents.llm.tokens import localSaving, savingCounts, DEFAULT_TARGET
from agents.analysis.vagueness import findMaterialStart
from agents.observability.tracing import traceable
from agents.text.sentences import WORD_RE, sentenceRanges, strippedRange, repairSentence

#Only the edges of a prompt or sentence are deleted, never a word inside one: "How do I say thank you in Japanese?",
#"the just war theory" and "a band like Thank You Scientist" all use these words as what they're asking about.
#Anything else is left for the Optimizer, since a missed cut costs a call and a wrong cut changes the request

#A greeting needs punctuation or a request after it, so "Hello World in Rust" and "Hi-fi speakers" aren't greetings
GREETING_RE = re.compile(r"(?:hi|hey|hello|good (?:morning|afternoon|evening))(?: there)?"
                         r"(?:[!,.]+(?!\s*world\b)|(?=\s+(?:could|can|would|please|i)\b)|(?=\s*$))", re.IGNORECASE)
HOPE_RE = re.compile(HOPE_PATTERN, re.IGNORECASE)
PLEASE_START_RE = re.compile(r"please\b(?![-'])(?!\s+(?:is|means|was)\b),?", re.IGNORECASE)
#Words after which a closing "please" or "thanks" with no comma is what the sentence is about, not politeness
OBJECT_BEFORE_RE = re.compile(
    r"(?:^|\b(?:like|use|using|uses|used|without|with|for|of|as|than|to|word|words|phrase|mean|means|meant|called|"
    r"titled|named|spell|spelled|spelt|pronounce|translate|write|type|add|include|say|says|said|saying|shout|yell|"
    r"answer|reply|respond|the|a|an|and|or|not|no|is|was|be))\s*$", re.IGNORECASE)
#Fewer words than this before a comma-less "please" or "thanks" ("Translate please") and it may be the object
MIN_WORDS_BEFORE_CLOSING = 2
#Verbs that ask the model to do something. Verbs people use with a general "you" are left out: "Can you freeze
#cooked rice?" and "Can you build muscle on a vegan diet?" are questions, and cutting "Can you" makes them commands.
#"help me and" is part of the wrapper only right before such a verb ("help me and explain"), so in "help me and my
#team write" nothing is cut
REQUEST_VERBS = (r"write(?!\s+off\b)|draft|compose|rewrite|rephrase|proofread|summarize|summarise|translate|explain|"
                 r"describe|define|suggest|recommend|list|compare|review|brainstorm|outline|(?:tell|give|show|teach) (?:me|us)")
#Verbs that are a task when they act on the person's own material ("fix this", "make it shorter", "check my code")
#and a question about the world otherwise ("Can you fix a flat tire with glue?", "Can you make bread without yeast?").
#A bare "can you" before one of these is cut only when a pointer to that material follows (REFERRING_WORDS)
MATERIAL_VERBS = (r"fix|debug|make|create|build|turn|convert|check|read|improve|update|edit|correct|format|clean up|"
                  r"tidy up|analy[sz]e|refactor|shorten|simplify|polish|optimi[sz]e|expand|sort|rank|evaluate|assess|"
                  r"rate|classify|categori[sz]e|label|identify|extract|find|highlight|count|show|"
                  r"(?:take|have) a look at|look at|go (?:over|through)")
REFERRING_WORDS = r"this|these|that|those|my|our|it|them|the following"
#Words that can't head the request once a wrapper is gone: a negation ("Could you please not use jargon"), "help"
#and the preposition after it ("Could you please help with this"), a pronoun, an adverb. Cutting the wrapper before
#one of these would leave a fragment, so it stays for the Optimizer
NOT_A_REQUEST_START = (r"not|never|no|nor|also|just|first|then|again|still|always|maybe|possibly|perhaps|please|kindly|"
                       r"if|when|while|and|or|but|so|there|here|very|really|quickly|now|help|with|for|to|on|in|at|about|"
                       r"of|from|by|as|into|over|a|an|the|this|that|these|those|my|our|your|his|her|their|its|it|me|"
                       r"us|him|them|i|we|you|he|she|they|some|any|all|more|most|one|two")
WRAPPER_MODIFIERS = r"(?:\s+(?:please|kindly|possibly|maybe|perhaps))*"
HELP_ME = r"(?:\s+help me(?:\s+(?:to|and))?|\s+be so kind as to)?"
#Wrappers that are never a question about ability, so whatever verb follows is the request: "would you kindly",
#"could you please", "I'd appreciate it if you could", "is it possible for you to", "I was wondering if you could".
#Before 11/13/2026 every wrapper needed a REQUEST_VERBS verb after it; on evals/prompts.jsonl these idioms before
#other verbs ("make", "fix", "turn", "read", "take a look") were the politeness the local rewrite most often left
#for the Optimizer, which then cut it or accepted the local rewrite with it still in
REQUEST_IDIOM = (
    rf"(?:could|can|would) you(?:\s+(?:possibly|maybe|perhaps))*\s+(?:please|kindly){WRAPPER_MODIFIERS}{HELP_ME}"
    rf"|i (?:was|am) (?:just )?wondering if you (?:could|would|can){WRAPPER_MODIFIERS}{HELP_ME}"
    rf"|i(?:'d| would) (?:really |greatly |truly )?(?:like|love|appreciate) (?:it )?if you (?:could|would|can)"
    rf"{WRAPPER_MODIFIERS}{HELP_ME}"
    rf"|(?:is it|would it be) possible for you to{HELP_ME}"
    r"|kindly"
)
#A bare "could you" is also how people ask about the world, so it's cut only before a REQUEST_VERBS verb, or a
#MATERIAL_VERBS verb acting on their own material
BARE_WRAPPER = rf"(?:could|can|would) you(?:\s+(?:possibly|maybe|perhaps))*{HELP_ME}"
REQUEST_WRAPPER_RE = re.compile(
    rf"(?:(?:{REQUEST_IDIOM})(?=\s+(?!(?:{NOT_A_REQUEST_START})\b)[a-z]+\b)"
    rf"|{BARE_WRAPPER}(?=\s+(?:(?:{REQUEST_VERBS})\b|(?:{MATERIAL_VERBS})\s+(?:{REFERRING_WORDS})\b)))",
    re.IGNORECASE)
#An apology that opens the prompt ("Sorry to bother you, but ...", "Sorry if this is a dumb question.", "Sorry,"),
#with the "but" that joins it to the request, so the wrapper after it starts what's left. Only at the opening, where
#it's the person's own voice: a "Sorry..." later on may be a line they want written. A bare "sorry" needs punctuation
#or "but" after it, so "Sorry I missed the meeting, write an apology" stays
APOLOGY_RE = re.compile(
    r"(?:sorry|apologies|my apologies)"
    r"(?:\s+(?:to (?:bother|bug|trouble|disturb) you(?: (?:again|with this))?"
    r"|for (?:the |all the )?(?:trouble|bother|long message|many questions)"
    r"|if this (?:is|sounds) (?:an? )?(?:dumb|stupid|silly|basic|obvious|simple|newbie)(?: question| one)?))?"
    r"(?:[,.!]+(?:\s*but\b)?|\s+but\b)", re.IGNORECASE)
#A sentence made of nothing but thanks. "Thanks for helping with this" has to go whole: cutting only "Thanks" leaves "for helping with this"
THANKS = (r"(?:(?:many )?thanks?(?: you)?(?: so much| very much| a lot| a ton| in advance)*"
          r"(?: for (?:your|the|any|all|this|helping|that)(?: me)?(?: (?:help|time|assistance))?(?: with (?:this|that|it))?)?(?: in advance)?"
          r"|cheers"
          #praise that closes a prompt ("Thanks in advance, you're a lifesaver!")
          r"|you(?:'re| are) (?:a |the )?(?:lifesaver|legend|best|star)"
          r"|i(?:'d| would)? (?:really |greatly |truly )?appreciate (?:it|this|any help|your help)(?: (?:so|very) much)?"
          r"|(?:any|your) help (?:is|would be) (?:greatly |much |really )?appreciated)")
#"please" or "if you don't mind" ending a sentence, with or without a comma ("Explain DNS please"), maybe followed
#by a closing thanks ("Explain DNS please thanks"). Without a comma it may be the word asked about ("How do you spell
#please?", "a song called Please"), so it's cut only when the word before it isn't one that takes it as an object
#(OBJECT_BEFORE_RE) and the sentence has a request before it
TRAILING_PLEASE_RE = re.compile(rf"(?<!,)(?P<sep>,\s*|\s+)(?:please|if you (?:don't|do not) mind)"
                                rf"(?=[.!?:]*(?:,?\s*{THANKS}[!.]*)?\s*$)", re.IGNORECASE)
CLOSING_SENTENCE_RE = re.compile(rf"{THANKS}(?:[,;]?\s*(?:and\s+)?{THANKS})*[!.]*", re.IGNORECASE)
#Thanks at the very end of the prompt ("Explain DNS, thanks!", "Explain DNS thank you"). Not after "no": in "Write a
#reply saying no, thanks" those are the words asked for, so a match can't start after the comma either. Without a
#comma it gets the same check as "please"
TRAILING_THANKS_RE = re.compile(rf"(?<!\bno)(?<!,)(?P<sep>,\s*|\s+){THANKS}(?:[,;]?\s*(?:and\s+)?{THANKS})*[!.]*$",
                                re.IGNORECASE)

#Two or more blank lines (whitespace-only lines count), and "!!" or "??": they take tokens and say nothing more
EXTRA_BLANK_LINES_RE = re.compile(r"\n[ \t]*(?:\n[ \t]*){2,}")
REPEATED_MARKS_RE = re.compile(r"([!?])\1+")
#A list item ("- Run tests", "2) Deploy"): the same item under two headings is two tasks, not a repeat
LIST_ITEM_RE = re.compile(r"(?:[-*•]|\d+[.)])\s")
#A repeated sentence shorter than this ("Thanks!", "Yes.") is left alone
MIN_REPEAT_WORDS = 3
#Longest sentence consolidateRepeatedRequirements deletes: a sentence that only repeats a requirement is short, and a
#longer one is likely to say something else too
MAX_CONSOLIDATED_WORDS = 12
#Words a sentence that only repeats a requirement may hold besides that requirement's own words, as content stems
#("Make SURE it SOUNDS polished.", "It should be clear and easy to UNDERSTAND."). Stop words ("keep", "make", "too",
#"either") are never content words, so they needn't be listed
REQUIREMENT_FRAME_WORDS = frozenset(stripSuffix(word) for word in (
    "sure", "sound", "use", "format", "follow", "understand", "read", "wording", "word", "tone", "language",
    "answer", "response", "point", "list", "don't", "doesn't", "shouldn't", "isn't", "avoid"))
#A word that points back at another sentence ("Don't make it too long EITHER.", "Make it short TOO."): once that
#sentence is deleted, the one left says it to nothing, so a deletion that leaves one of these is skipped
POINTS_BACK_RE = re.compile(r"\b(?:either|also|as well)\b|\btoo[.!]*$", re.IGNORECASE)

@dataclass(frozen=True)
class Deletion:
    start: int
    end: int

"""
* @brief Finds the politeness a rewrite can delete without an LLM.
* @post
* 1. A greeting, "I hope you're well" and an apology (APOLOGY_RE) are deleted only at the very start of the prompt.
* 2. At the start of any sentence, "Please" and a request wrapper are deleted: an unambiguous one (REQUEST_IDIOM:
*    "could you please", "I'd appreciate it if you could") before any verb, a bare "could you" only before a
*    REQUEST_VERBS verb or a MATERIAL_VERBS verb acting on the person's material ("Can you fix this"). A bare
*    wrapper before any other verb is kept ("Can you freeze rice?").
* 3. "please" and "if you don't mind" ending a sentence are deleted, and so are whole closing sentences of thanks
*    at the end of the prompt and "thanks" ending the sentence before them. Without a comma before them, only when
*    they can't be the word asked about (isClosingPoliteness: "How do you spell please?" stays).
* 4. Words inside a sentence are never deleted, so a filler word or a phrase the prompt is about stays.
* 5. Code blocks, quoted text and optional sentences are skipped (maskProtected), and so is everything from
*    pasted material on (vagueness.findMaterialStart: "Summarize this: I would really appreciate it if you could stop.").
* 6. Returns the deletions in order, as offsets into text.
"""
def findDeletions(text: str) -> list[Deletion]:
    text = text.replace("’", "'")
    masked = maskProtected(text)
    #The masked text with protected words as "\0" instead of spaces, so the whitespace before a closing "please" or
    #"thanks" can't stretch back over a quote ("Summarize this: 'Great phone.' Thanks!") and delete it
    solid = "".join("\0" if blank.isspace() and not char.isspace() else blank for blank, char in zip(masked, text))
    materialStart = findMaterialStart(text, masked)
    sentences = [strippedRange(masked, start, end) for start, end in sentenceRanges(masked) if masked[start:end].strip()]
    ranges = []

    opening = True
    for start, end in sentences:
        if start >= materialStart:
            break
        position = start
        if opening:
            position = takeMatch(GREETING_RE, masked, position, end, ranges)
            hope = HOPE_RE.fullmatch(masked, position, end)
            if hope:
                ranges.append((position, hope.end()))
                position = end
            position = takeMatch(APOLOGY_RE, masked, position, end, ranges)
            opening = position == end
        position = takeMatch(PLEASE_START_RE, masked, position, end, ranges)
        takeMatch(REQUEST_WRAPPER_RE, masked, position, end, ranges)
        trailing = TRAILING_PLEASE_RE.search(solid, start, end)
        if trailing and end <= materialStart and isClosingPoliteness(solid, start, trailing):
            ranges.append((trailing.start(), trailing.end()))

    #Nothing at the end is cut when the prompt ends in pasted material
    remaining = list(sentences) if sentences and sentences[-1][1] <= materialStart else []
    while remaining and CLOSING_SENTENCE_RE.fullmatch(masked, *remaining[-1]):
        ranges.append(remaining.pop())
    if remaining:
        thanks = TRAILING_THANKS_RE.search(solid, *remaining[-1])
        if thanks and isClosingPoliteness(solid, remaining[-1][0], thanks):
            ranges.append(thanks.span())
    return [Deletion(start, end) for start, end in sorted(set(ranges))]

#Whether a "please" or "thanks" ending the sentence at start is politeness: always after a comma, and without one
#only when a request comes before it and the word right before doesn't take it as an object (OBJECT_BEFORE_RE)
def isClosingPoliteness(text: str, start: int, match: re.Match) -> bool:
    if match.group("sep").strip():
        return True
    before = text[start:match.start()]
    return len(WORD_RE.findall(before)) >= MIN_WORDS_BEFORE_CLOSING and not OBJECT_BEFORE_RE.search(before)

#Adds a match at this position to ranges, and returns where the text after it starts
def takeMatch(pattern: re.Pattern, text: str, position: int, end: int, ranges: list[tuple[int, int]]) -> int:
    match = pattern.match(text, position, end)
    if not match:
        return position
    ranges.append((match.start(), match.end()))
    return strippedRange(text, match.end(), end)[0]

"""
* @brief Deletes spans from one sentence and repairs the punctuation and capitals they leave behind.
* @post
* 1. The spans are cut and the sentence is repaired by sentences.repairSentence: a sentence with no words left is
*    dropped, one left with only stop words is a fragment (None), and a cut at the start capitalizes it. A "?" at
*    the end becomes "." only when what was cut at the start is what made it a question (edits.cutsQuestionOpening:
*    "Could you..."), so "Sorry, quick question: what's 15% of 80?" keeps its "?" when "Sorry," goes.
* 2. Whitespace around the sentence is kept, so the lines and paragraphs around it don't move.
"""
def tidySentence(sentence: str, spans: list[tuple[int, int]]) -> str | None:
    leading = sentence[:len(sentence) - len(sentence.lstrip())]
    trailing = sentence[len(sentence.rstrip()):]
    #The spans cut from the start, up to the first word that stays ("Hey," + "sorry to bother you, but" + "could you")
    cutAtStart: list[str] = []
    position = 0
    for start, end in spans:
        if sentence[position:start].strip():
            break
        cutAtStart.append(sentence[start:end])
        position = end
    questionOpening = any(cutsQuestionOpening(cut) for cut in cutAtStart)
    for start, end in reversed(spans):
        sentence = sentence[:start] + sentence[end:]
    return repairSentence(sentence, leading, trailing, bool(cutAtStart), questionOpening)

"""
* @brief Deletes every span from findDeletions and tidies the sentences they were in.
* @post
* 1. Each deletion belongs to the sentence it starts in (clipped to that sentence's end).
* 2. Sentences without a deletion are copied exactly; the others go through tidySentence.
* 3. The result is stripped and returned, with the deleted spans as text for the changes list.
* 4. If any sentence is left as a fragment (tidySentence returns None), the rewrite is "" so the caller
*    doesn't use it.
"""
def deleteFiller(text: str) -> tuple[str, list[str]]:
    deletions = findDeletions(text)
    deleted = [text[deletion.start:deletion.end] for deletion in deletions]
    parts = []
    for start, end in sentenceRanges(text):
        spans = [(max(deletion.start, start) - start, min(deletion.end, end) - start)
                 for deletion in deletions if start <= deletion.start < end]
        part = tidySentence(text[start:end], spans) if spans else text[start:end]
        if part is None:
            return "", deleted
        parts.append(part)
    return "".join(parts).strip(), deleted

"""
* @brief Collapses extra blank lines and repeated "!!" or "??" outside code and quoted text.
* @post
* 1. Two or more blank lines become one, except inside a code block, where blank lines may matter.
* 2. A run of "!" or "?" becomes one, except in code blocks, quoted text and optional sentences (maskProtected).
* 3. Returns the text and whether anything changed.
"""
def tidyWhitespace(text: str) -> tuple[str, bool]:
    codeBlocks = [match.span() for match in CODE_BLOCK_RE.finditer(text)]
    edits = [(match.start(), match.end(), "\n\n") for match in EXTRA_BLANK_LINES_RE.finditer(text)
             if not any(start <= match.start() < end for start, end in codeBlocks)]
    edits += [(match.start(), match.end(), match.group(1)) for match in REPEATED_MARKS_RE.finditer(maskProtected(text))]
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text, bool(edits)

"""
* @brief Finds sentences that repeat an earlier sentence word for word.
* @post
* 1. Two sentences are the same when they have the same words in the same order, ignoring capitals,
*    punctuation and spacing. A near-repeat ("Keep it short." after "Make it brief.") is left for the Optimizer:
*    only an exact repeat is sure to add nothing.
* 2. Only finished prose sentences are compared: a sentence must end in . ! or ?, have at least MIN_REPEAT_WORDS
*    words, not be a list item, and hold no code, quoted text or optional request (maskProtected).
*    Everything from pasted material on (vagueness.findMaterialStart) is skipped.
* 3. Returns the range of every later copy, including the whitespace before it, as offsets into text.
"""
def findRepeatedSentences(text: str) -> list[tuple[int, int]]:
    text = text.replace("’", "'")
    masked = maskProtected(text)
    materialStart = findMaterialStart(text, masked)
    seen: set[tuple[str, ...]] = set()
    repeats = []
    for start, end in sentenceRanges(masked):
        if end > materialStart:
            break
        sentence = masked[start:end].strip()
        if masked[start:end] != text[start:end] or not sentence.endswith((".", "!", "?")) or LIST_ITEM_RE.match(sentence):
            continue
        words = tuple(word.lower() for word in WORD_RE.findall(sentence))
        if len(words) < MIN_REPEAT_WORDS:
            continue
        if words in seen:
            repeats.append((start, end))
        else:
            seen.add(words)
    return repeats

#Deletes every word-for-word repeat of an earlier sentence, and returns the text and the sentences deleted
def deleteRepeatedSentences(text: str) -> tuple[str, list[str]]:
    repeats = findRepeatedSentences(text)
    deleted = [text[start:end].strip() for start, end in repeats]
    for start, end in reversed(repeats):
        text = text[:start] + text[end:]
    return text, deleted

#Every word of the sentence is still asked for once it's gone: said in another sentence that repeats a requirement
#(repeats), a word of a style group the rest of the prompt still asks for, or a word only framing the requirement
#(REQUIREMENT_FRAME_WORDS). Not any word of the rest: in a long prompt nearly every word is said somewhere, and on
#evals/hf/hf.jsonl that let "The list can be as long as you want." go from an article the person pasted
def onlyRepeatsRequirements(sentence: str, rest: str, repeats: str) -> bool:
    groups = {group for group, _ in styleIn(rest)}
    styleWords = {stripSuffix(word) for _, group, words in STYLE_GROUPS if group in groups for word in words}
    return contentStems(sentence) <= contentStems(repeats) | styleWords | REQUIREMENT_FRAME_WORDS

#How many style words a sentence has: the one with fewer says less, so it's the one to delete
def styleWordCount(sentence: str) -> int:
    return sum(word.lower() in GROUP_OF for word in WORD_RE.findall(sentence))

"""
* @brief Deletes the sentences that only repeat a tone, wording, length or format requirement another sentence
* states ("Keep it short. It shouldn't be long." -> "Keep it short."), and returns the text and the sentences deleted.
* @post
* 1. Only runs when style.findStyle finds a requirement asked in more than one sentence. Before 11/29/2026 these went
*    to the Optimizer: 48 of the 57 "duplicates" prompts in evals/prompts.jsonl, where nearly every fix it made was
*    deleting one of the sentences.
* 2. A candidate is one of those sentences, read as findRepeatedSentences reads them: a finished prose sentence (. or
*    !, no "?"), not a list item, with no code, quoted text, optional request or digit, before any pasted material,
*    at most MAX_CONSOLIDATED_WORDS words, and never the prompt's first sentence.
* 3. It's deleted only if every word in it is still asked for by the other repeating sentences
*    (onlyRepeatsRequirements: "Keep the tone professional for investors." stays, since "investors" says more), and the prompt without it passes
*    findRewriteProblems: every lock, task, option and style requirement, with its "not", is kept.
* 3b. A deletion is skipped if a sentence left asking for the requirement points back at another (POINTS_BACK_RE:
*    "Keep it brief. Don't make it too long either." keeps both, since only the "either" one could stay locally).
* 4. Of the candidates that pass, the one with the fewest style words goes, the later one on a tie, and the search
*    repeats until no repeat is left. The sentence kept is never edited, so nothing is reworded.
"""
def consolidateRepeatedRequirements(text: str) -> tuple[str, list[str]]:
    deleted = []
    while True:
        repeating = {sentence for requirement in findStyle(text) if requirement.sentences > 1
                     for sentence in requirement.sentenceTexts}
        if not repeating:
            return text, deleted
        folded = text.replace("’", "'")
        masked = maskProtected(folded)
        materialStart = findMaterialStart(folded, masked)
        best = None
        for number, (start, end) in enumerate(sentenceRanges(masked)):
            sentence = masked[start:end].strip()
            if end > materialStart:
                break
            if (number == 0 or sentence not in repeating or masked[start:end] != folded[start:end]
                    or not sentence.endswith((".", "!")) or LIST_ITEM_RE.match(sentence) or re.search(r"\d", sentence)
                    or len(WORD_RE.findall(sentence)) > MAX_CONSOLIDATED_WORDS):
                continue
            rest = text[:start] + text[end:]
            if any(POINTS_BACK_RE.search(other) for other in repeating if other != sentence):
                continue
            others = " ".join(other for other in repeating if other != sentence)
            if not onlyRepeatsRequirements(sentence, rest, others) or findRewriteProblems(text, rest):
                continue
            key = (styleWordCount(sentence), -start)
            if best is None or key < best[0]:
                best = (key, start, end)
        if best is None:
            return text, deleted
        _, start, end = best
        deleted.append(text[start:end].strip())
        text = text[:start] + text[end:]

"""
* @brief Replaces each wordy phrase (auditor.WORDY_PHRASES) with its shorter form.
* @post
* 1. Code, quoted text, optional sentences and pasted material are left alone (findWordyPhraseMatches).
* 2. A phrase starting with a capital gets a capitalized replacement ("In order to" -> "To").
* 3. Returns the text and each replacement made, once, as "'phrase' -> 'short'".
"""
def replaceWordyPhrases(text: str) -> tuple[str, list[str]]:
    replaced = []
    for match in reversed(findWordyPhraseMatches(text)):
        short = shortFormOf(match.group(0))
        if match.group(0)[0].isupper():
            short = short[0].upper() + short[1:]
        text = text[:match.start()] + short + text[match.end():]
        replaced.append(f"'{match.group(0)}' -> '{short}'")
    return text, list(dict.fromkeys(reversed(replaced)))

def quoteSpans(spans: list[str]) -> str:
    return ", ".join(f"'{span}'" for span in list(dict.fromkeys(spans))[:MAX_SPANS_SHOWN])

"""
* @brief Makes every edit that can't change what a prompt asks for, in order, and lists them.
* @post
* 1. Extra blank lines and repeated "!!" go (tidyWhitespace), then word-for-word repeated sentences
*    (deleteRepeatedSentences), then sentences that only repeat a tone, wording, length or format requirement
*    another sentence states (consolidateRepeatedRequirements), then wordy phrases are shortened (replaceWordyPhrases).
* 2. Politeness and filler are deleted last (deleteFiller), however little there is: the edit is free, so even a
*    lone "Please" is cut. (The Auditor's filler bar only decides whether it's worth an Optimizer call.) If
*    deleting it would leave a fragment, the other edits are kept without it.
* 3. Returns the stripped text and one line per kind of edit made.
"""
def localEdits(prompt: str) -> tuple[str, list[str]]:
    changes = []
    text, tidied = tidyWhitespace(prompt)
    if tidied:
        changes.append("removed extra blank lines and repeated punctuation")
    text, repeated = deleteRepeatedSentences(text)
    if repeated:
        changes.append(f"removed repeated sentences: {quoteSpans(repeated)}")
    text, consolidated = consolidateRepeatedRequirements(text)
    if consolidated:
        changes.append(f"removed a requirement asked twice: {quoteSpans(consolidated)}")
    text, shortened = replaceWordyPhrases(text)
    if shortened:
        changes.append(f"shortened wordy phrases: {', '.join(shortened[:MAX_SPANS_SHOWN])}")
    withoutFiller, deleted = deleteFiller(text)
    if withoutFiller and deleted:
        text = withoutFiller
        changes.append(f"removed politeness and filler: {quoteSpans(deleted)}")
    return text.strip(), changes

"""
* @brief Rewrites a prompt without an LLM, when edits that can't change the request are all it needs.
* @post
* 1. The edits are made by localEdits: blank lines and repeated punctuation, word-for-word repeated sentences,
*    requirements asked twice, wordy phrases, and politeness and filler.
* 2. The rewrite must pass findRewriteProblems, save tokens on the local count (tokens.localSaving, the count every
*    decision uses), and, if requireClean, leave nothing for the rule checks to flag (minus skipChecks). Otherwise
*    None is returned and the Optimizer handles the prompt.
* 3. Without requireClean the rewrite may leave other issues (long sentences, dense wording). It's still
*    safe, so the orchestrator offers it to the Optimizer and falls back to it when no LLM rewrite passes.
* 4. Returns an OptimizationResult like the Optimizer's, with one change line per kind of edit. Its counts are the
*    target's local estimates, with no API call: the orchestrator counts exactly (optimizer.recount) only the
*    result it shows.
"""
@traceable(name="localRewrite")
def localRewrite(prompt: str, target: str = DEFAULT_TARGET, skipChecks: frozenset[str] = frozenset(),
                 requireClean: bool = True) -> OptimizationResult | None:
    rewrite, changes = localEdits(prompt)
    if not rewrite or rewrite == prompt.strip() or findRewriteProblems(prompt, rewrite):
        return None

    if localSaving(prompt, rewrite)[0] <= 0 or (requireClean and runRuleCheck(rewrite, skipChecks)):
        return None

    originalTokens, optimizedTokens, tokensSaved, percentSaved = savingCounts(prompt, rewrite, target, exact=False)
    return OptimizationResult(
        originalPrompt=prompt,
        optimizedPrompt=rewrite,
        originalTokens=originalTokens,
        optimizedTokens=optimizedTokens,
        tokensSaved=tokensSaved,
        percentSaved=percentSaved,
        changes=changes,
    )

"""
* @brief Tells whether a rewrite only made edits the local rewrite could have made (deleted politeness and
* filler or a word-for-word repeated sentence, shortened a wordy phrase), so it can't have changed what the
* prompt asks for and needs no Validator call.
* @post
* 1. Wordy phrases are shortened in both texts first (replaceWordyPhrases), so "to" in the rewrite matches
*    "in order to" in the original, whichever of the two forms each one uses.
* 2. Both texts are then compared as lowercase words, so capitals, punctuation and spacing don't count.
* 3. The rewrite's words must appear in the original in the same order, and every original word it left out
*    must be inside a span findDeletions would delete or a repeated sentence (findRepeatedSentences). No word
*    may be added or reworded, and a word cut from inside a sentence ("really", "thank you") goes to the Validator.
* 4. Words are matched greedily, so an unusual repeat can be reported False; that only costs a Validator call.
* 5. Code, URLs and numbers are compared exactly by findRewriteProblems, which must run before this.
"""
def isFillerOnlyEdit(original: str, rewrite: str) -> bool:
    original = replaceWordyPhrases(original.replace("’", "'"))[0]
    rewrite = replaceWordyPhrases(rewrite.replace("’", "'"))[0]
    removable = [(deletion.start, deletion.end) for deletion in findDeletions(original)] + findRepeatedSentences(original)
    originalWords = [(match.group(0).lower(), any(start <= match.start() and match.end() <= end for start, end in removable))
                     for match in WORD_RE.finditer(original)]
    index = 0
    for word in (match.group(0).lower() for match in WORD_RE.finditer(rewrite)):
        while index < len(originalWords) and originalWords[index][0] != word:
            if not originalWords[index][1]:
                return False
            index += 1
        if index == len(originalWords):
            return False
        index += 1
    return all(removable for _, removable in originalWords[index:])


if __name__ == "__main__":
    samples = [
        "Please, could you kindly write a short story about a dragon? Thank you so much!",
        "Hi there! I hope you're doing well. Can you summarize this article for me, please? Thanks in advance!",
        "Hey, could you please help me fix this, it's really bugging me:\n```python\ndef add(a, b): return a - b\n```",
        "Could you please write a 150-word bio for our CEO? Do NOT mention their age. Maybe add a quote. Thanks!",
        "Please explain the difference between TCP and UDP.",
    ]
    for sample in samples:
        result = localRewrite(sample)
        print(repr(sample))
        print("  ->", repr(result.optimizedPrompt) if result else None, result.changes if result else "")
        print("  deleteFiller:", repr(deleteFiller(sample)[0]))
