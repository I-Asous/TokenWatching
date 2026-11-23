import re
import logging
from dataclasses import dataclass, field
from functools import lru_cache
import spacy
import textstat
import tiktoken
from agents.llm.tokens import countTokens, localTokenCount, DEFAULT_TARGET
from agents.llm.calls import promptTokenPrice
from agents.analysis.prompt_types import CHECK_TOKEN_RATIO, CHECK_READABILITY, CHECK_ADVERBS
from agents.observability.tracing import traceable

logger = logging.getLogger(__name__)

FILLER_WORDS = frozenset({
    "please", "thank you", "really", "basically", "essentially", "maybe",
    "possibly", "just", "hopefully", "somewhat", "amazing", "perfect",
    "literally", "best",
})

# \b word boundaries so "just" doesn't match inside "adjust", "best" inside "bestow", etc.
FILLER_RE = re.compile(r"\b(?:" + "|".join(map(re.escape, FILLER_WORDS)) + r")\b", re.IGNORECASE)

#An opening wish that asks for nothing ("Hope your week is going well!", "I hope this finds you well."). Shared with
#local_rewrite.py, which deletes it from the start of a prompt. Only about the reader ("you", "your week", "all"),
#so "I hope my essay is going well" stays
HOPE_PERIODS = (r"(?:day|week|weekend|morning|afternoon|evening|night|time|break|vacation|holidays?|"
                r"monday|tuesday|wednesday|thursday|friday)\b")
HOPE_PATTERN = (r"(?:i\s+)?hope\s+(?:"
                r"(?:you're|you\s+are)\s+(?:doing\s+)?(?:well|good|great|ok|okay|fine)"
                rf"|(?:you're|you\s+are)\s+having\s+an?\s+(?:\w+\s+)?{HOPE_PERIODS}"
                rf"|you(?:'ve|\s+have)?\s+had\s+an?\s+(?:\w+\s+)?{HOPE_PERIODS}"
                rf"|your\s+(?:\w+\s+)?{HOPE_PERIODS}\s+(?:is|has\s+been)\s+(?:going\s+)?"
                r"(?:well|good|great|ok|okay|fine|smoothly)"
                r"|(?:all|everything)\s+is\s+(?:going\s+)?well(?:\s+with\s+you)?"
                r"|this\s+(?:message\s+|email\s+|note\s+)?finds\s+you\s+well"
                r")[!.,]*")

#Politeness comes in phrases more than single words ("could you kindly help me", "thank you so much"),
#so these are matched as whole spans. Each one can be cut without changing what the prompt asks for
POLITENESS_PATTERNS = [
    #greetings, at the start of the prompt or a line
    r"^\s*(?:hi|hey|hello|good (?:morning|afternoon|evening))(?: there)?\b[!,.]*",
    #only where a sentence or line starts, so a wish the prompt asks for ("a toast that says I hope...") isn't counted
    rf"(?:^|(?<=[.!?,]))\s*{HOPE_PATTERN}",
    #request wrappers
    r"\b(?:could|can|would) you(?: please| kindly| possibly| maybe)*(?: help me(?: (?:to|with|out))?| be so kind as to)?\b",
    r"\bwould you mind\b",
    r"\bi (?:was|am) (?:just )?wondering if(?: you could)?\b",
    r"\bi(?:'d| would) (?:really |greatly )?(?:like|love) (?:it )?if you could\b",
    r"\bis it possible (?:for you )?to\b",
    r"\bif you don't mind\b",
    r"\bkindly\b",
    #closings
    r"\bthanks?(?: you)?(?: so much| very much| a lot| in advance)?\b[!.]*",
    r"\bmany thanks\b[!.]*",
    r"\bcheers\b[!.]*",
    r"\bi(?:'d| would) (?:really |greatly |truly )?appreciate (?:it|any help|your help)(?: so much)?\b[!.]*",
    r"\b(?:any|your) help (?:is|would be) (?:greatly |much |really )?appreciated\b[!.]*",
    #apologies
    r"\bsorry (?:to bother you|for the trouble|if this is (?:a )?(?:dumb|stupid|silly) question)\b[!.]*",
]
POLITENESS_RE = re.compile("|".join(f"(?:{pattern})" for pattern in POLITENESS_PATTERNS), re.IGNORECASE | re.MULTILINE)
#Politeness the prompt asks to be written, not politeness aimed at the model: "Add please in the beginning and
#thank you in the end", "start it with the word please", "write a thank you note". Cutting these words changes
#what's asked for, so maskProtected blanks them like quoted text. Only the polite words in the `word` group are blanked
MENTIONED_WORDS = r"please|thank\s+you|thanks|kindly|sorry|cheers|(?:best\s+|kind\s+|warm\s+)?regards"
MENTIONED_LIST = rf"(?:{MENTIONED_WORDS})(?:\s*(?:,|and|or|&)\s*(?:{MENTIONED_WORDS}))*"
MENTIONED_POLITENESS_RES = [
    #the object of a verb that puts words in the output: "add please", "say thanks", "end it with thank you"
    re.compile(r"\b(?:add|adding|include|including|insert|inserting|put|say|says|saying|"
               r"(?:start|begin|end|close|finish|open|sign\s+off)(?:\s+(?:it|them|the\s+\w+))?\s+with)"
               r"\s+(?:(?:the\s+)?(?:words?|phrase)\s+|an?\s+)?[\"']?"
               rf"(?P<word>{MENTIONED_LIST})\b", re.IGNORECASE),
    #named as a word: "the word please", "the phrase thank you"
    re.compile(rf"\b(?:words?|phrase)\s+[\"']?(?P<word>{MENTIONED_LIST})\b", re.IGNORECASE),
    #placed somewhere in the output: "thank you in the end", "please at the start"
    re.compile(rf"\b(?P<word>{MENTIONED_LIST})\s+(?:at|in|to)\s+the\s+(?:very\s+)?"
               r"(?:beginning|start|end|top|bottom|close)\b", re.IGNORECASE),
    #the kind of thing to write: "a thank you note", "a sorry message"
    re.compile(rf"\ban?\s+(?P<word>{MENTIONED_LIST})\s+(?:note|message|email|e-mail|card|letter|text|reply)\b",
               re.IGNORECASE),
]
#Wordy phrases and a shorter form that means the same in any sentence, so they can be replaced without an LLM.
#Phrases whose short form depends on the words around them ("be able to", "the majority of the") are left to the Optimizer
WORDY_PHRASES = {
    "in order to": "to",
    "due to the fact that": "because",
    "owing to the fact that": "because",
    "despite the fact that": "although",
    "in spite of the fact that": "although",
    "at this point in time": "now",
    "at the present time": "now",
    "in the event that": "if",
    "until such time as": "until",
    "for the purpose of": "for",
    "prior to": "before",
    "in the near future": "soon",
    "with regard to": "regarding",
    "with regards to": "regarding",
    "in regard to": "regarding",
    "each and every": "every",
    "first and foremost": "first",
    "is able to": "can",
    "are able to": "can",
}
#Longest first, so "in spite of the fact that" isn't matched as a shorter phrase inside it
WORDY_PHRASE_RE = re.compile(r"\b(?:" + "|".join(r"\s+".join(map(re.escape, phrase.split()))
                                                  for phrase in sorted(WORDY_PHRASES, key=len, reverse=True)) + r")\b",
                             re.IGNORECASE)
CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
#Local tokenizer for the estimate, even for Claude targets: it's only an estimate and shouldn't cost API calls
ESTIMATE_ENCODING = "o200k_base"
#Flag a prompt when this many tokens look removable, or this share of it (with at least MIN_REMOVABLE_FOR_SHARE).
#Cutting a lone "please" or "Can you" (1-2 tokens) isn't worth a rewrite, the Optimizer is told the same. All guesses: tune on real prompts
MIN_REMOVABLE_TOKENS = 5
#Tried lowering this to 0.10 (11/4/2026) to flag "Could you please translate this sentence into French and
#also explain..." (multi-translate in evals/prompts.jsonl, 3 of 30 tokens, a 10% share). Reverted the same
#day: 3 repeated live runs (evals/results/phase3-repeat.jsonl) showed the Optimizer burning 2-4 Haiku turns
#on it every time and never clearing the orchestrator's own MIN_TOKENS_SAVED=5 floor, since nothing else in
#that sentence is safely cuttable -- flagging it only paid for a guaranteed failure. Left at 0.15
MIN_REMOVABLE_SHARE = 0.15
MIN_REMOVABLE_FOR_SHARE = 3
MAX_SPANS_SHOWN = 4

#textstat thresholds. Readability scores are noisy on a sentence or two, so short prompts are skipped
MIN_WORDS_FOR_READABILITY = 20
MAX_WORDS_PER_SENTENCE = 25 #plain English writing guides aim for ~15-20 !!! <-- gather data on it
MIN_READING_EASE = 30 #Flesch reading ease below 30 = "very difficult", long words split into more tokens

#spaCy settings. en_core_web_sm is the small English model (python -m spacy download en_core_web_sm)
SPACY_MODEL = "en_core_web_sm"
MIN_WORDS_FOR_ADVERBS = 15
MAX_ADVERB_RATIO = 0.12 #more than ~1 in 8 words being an adverb ("very", "really", "actually") reads as padding
#Lowered from 0.8 to 0.7 (11/4/2026): "Write a function that reverses a string in Go." and "The function
#should reverse a string." (dup-repeat in evals/prompts.jsonl) share 3 of 4 content words (0.75), just under
#the old bar. Checked against every prompt in evals/prompts.jsonl: no other sentence pair in the whole set
#falls between 0.7 and 0.8, so this doesn't newly flag anything else there
REPEAT_SIMILARITY = 0.7
MIN_CONTENT_WORDS = 3 #sentences shorter than this ("Thanks!") are too short to compare

#Words asking for brevity and for thoroughness. style.py reads them as one length requirement ("It shouldn't be
#long." asks for the same as "Keep it short."), which findRepeatedRequirements uses to catch a length asked twice
BREVITY_WORDS = frozenset({"short", "brief", "briefly", "quick", "quickly", "concise", "concisely"})
THOROUGH_WORDS = frozenset({"long", "detailed", "lengthy", "thorough", "comprehensive"})

#Severity is how much of the prompt the cuttable findings could save (AuditResult.removableTokens, determineSeverity).
#High at this many tokens, or at this share of the prompt (with at least MIN_REMOVABLE_TOKENS). Guesses: tune on real prompts
HIGH_REMOVABLE_TOKENS = 20
HIGH_REMOVABLE_SHARE = 0.25

#What a finding is about (AuditFinding.kind). The first four name words a rewrite can cut; the rest are style notes
FINDING_FILLER = "filler"
FINDING_WORDY_PHRASES = "wordyPhrases"
FINDING_REPEATED_REQUIREMENTS = "repeatedRequirements"
FINDING_REPEATED_SENTENCES = "repeatedSentences"
FINDING_TOKEN_RATIO = "tokenRatio"
FINDING_BLANK_LINES = "blankLines"
FINDING_LONG_SENTENCES = "longSentences"
FINDING_DENSE_WORDING = "denseWording"
FINDING_ADVERBS = "adverbs"

#Where a finding is: the words found, and the numbers of the sentences they're in, as the Optimizer sees the prompt
#(edits.numberSentences), so it can name them in its edits without searching for them
@dataclass(frozen=True)
class FindingSpan:
    text: str
    #Empty when it couldn't be placed (an audit made without locating spans, or text the sentence split doesn't hold)
    sentences: tuple[int, ...] = ()
    #A shorter form that says the same, for a wordy phrase
    replaceWith: str | None = None

#One thing the rule checks found. message is the issue as a person reads it (AuditResult.issues, saved and shown in
#the extension); summary, spans and tokens are for the Optimizer's message
@dataclass(frozen=True)
class AuditFinding:
    kind: str
    message: str
    #True when it names words a rewrite can cut (the same split as cuttableIssues); False for a style note
    cuttable: bool
    #The message without its list of examples, which the spans replace in the Optimizer's message
    summary: str
    spans: tuple[FindingSpan, ...] = ()
    #About how many tokens cutting it saves, counted locally; 0 when there's no estimate (a style note, a repeated requirement)
    tokens: int = 0

@dataclass
class AuditResult:
    #As the target LLM tokenizes the prompt: what the person is billed for, so it's what they're shown
    token_count: int
    #The local o200k_base count, the same for every target. Every threshold the pipeline decides on (the rule checks,
    #severity, the orchestrator's length gates) was tuned on this count, so decisions use it, never token_count:
    #Claude counts run ~1.48x higher (tokens.CLAUDE_TOKEN_RATIO), which made the token ratio check flag almost every
    #Claude prompt and sent ~2.4x as many of them to the Optimizer
    localTokenCount: int
    #USD to send the prompt (token_count): at the person's own rate when they set one in the extension, otherwise at
    #config/prices.yaml's price (estimateCost)
    estimatedCost: float
    issues: list[str] = field(default_factory = list)
    severity: str = "Low"
    #The same issues with where they are and what they'd save (auditFindings), in the same order
    findings: list[AuditFinding] = field(default_factory=list)
    #About how many tokens the cuttable findings could save, on the local count (localTokenCount). Severity is set from it
    removableTokens: int = 0

#How the style checks' issues start. They describe how a prompt reads (dense, long sentences, adverbs, odd
#tokenization, blank lines), not words a rewrite can cut, so they don't send a prompt to the Optimizer
#(cuttableIssues, orchestrator.py)
TOKEN_RATIO_ISSUE = "High token to word ratio. Perhaps too verbose?"
BLANK_LINES_ISSUE = "Unnecessary blank lines and or whitespace added"
LONG_SENTENCES_ISSUE = "Long sentences"
DENSE_WORDING_ISSUE = "Dense, complex wording"
ADVERBS_ISSUE = "Lots of adverbs"
STYLE_ISSUES = (TOKEN_RATIO_ISSUE, BLANK_LINES_ISSUE, LONG_SENTENCES_ISSUE, DENSE_WORDING_ISSUE, ADVERBS_ISSUE)

"""
* @brief The issues that name words a rewrite can cut: filler and politeness, wordy phrases, repeated sentences
*        and repeated length instructions.
* @post
* 1. Every issue but the style ones (STYLE_ISSUES) is returned, in order, so a new kind of issue counts as
*    cuttable until it's added there.
"""
def cuttableIssues(issues: list[str]) -> list[str]:
    return [issue for issue in issues if not issue.startswith(STYLE_ISSUES)]

"""
* @brief Sentence numbers for what the checks find, the way the Optimizer sees the prompt (edits.numberSentences).
* @post
* 1. The prompt is split once, on first use (edits.splitSentences, imported here since edits.py imports this module).
* 2. at(offset) is the number of the sentence that holds that offset into the prompt; find(snippet) the number of the
*    first sentence holding that text, compared with straight apostrophes. Either is None when nothing holds it.
"""
class SentenceIndex:
    def __init__(self, text: str):
        self.text = text
        self.folded = text.replace("’", "'")
        self.sentences = None

    def at(self, offset: int) -> int | None:
        if self.sentences is None:
            from agents.rewrite.edits import splitSentences  # pylint: disable=import-outside-toplevel
            self.sentences = [sentence for sentence in splitSentences(self.text) if sentence.number]
        return next((sentence.number for sentence in self.sentences if sentence.start <= offset < sentence.end), None)

    def find(self, snippet: str) -> int | None:
        snippet = snippet.strip().replace("’", "'")
        start = self.folded.find(snippet) if snippet else -1
        return self.at(start) if start >= 0 else None

    #The numbers of every sentence text[start:end] runs through, so a span merged across sentences names them all
    def covering(self, start: int, end: int) -> tuple[int, ...]:
        first, last = self.at(start), self.at(max(end - 1, start))
        if first and last:
            return tuple(range(first, last + 1))
        return placed(first or last)

#The sentence numbers for a span: its own number, or none when it can't be placed (or no index was given)
def placed(number: int | None) -> tuple[int, ...]:
    return (number,) if number else ()

"""
* @brief Estimates the dollar cost of a prompt based on token count.
* @post
* 1. With rate_per_1k (USD per 1,000 tokens, the unit the extension's Settings use), the cost is at that rate, so
*    what's saved matches what the person is shown.
* 2. Without it, the cost is at config/prices.yaml's prompt token price (llm_calls.promptTokenPrice), the one price
*    file the pipeline's own call costs and the eval's savings use too. If that file can't be read, the cost is 0.
* 3. The unrounded result is returned; callers round when displaying it.
"""
def estimateCost(token_count: int, rate_per_1k: float | None = None) -> float:
    if rate_per_1k is not None:
        return (token_count / 1000) * rate_per_1k
    return token_count * (promptTokenPrice() or 0.0)

"""
* @brief Blanks out the parts of a prompt whose politeness isn't removable, keeping every offset in place.
* @post
* 1. Code blocks and quoted text ("Please do not touch") are blanked: they're the user's material, not their wording.
* 2. Sentences that make a request optional ("Maybe add tests.", vagueness.py) are blanked, since
*    cutting their "maybe" turns an option into a requirement.
* 3. Politeness the prompt asks to be written ("Add please in the beginning", MENTIONED_POLITENESS_RES) is blanked,
*    since it's what the person wants in the output, not wording aimed at the model.
* 4. The import is done here, not at the top: vagueness.py imports this module (for loadNlp).
* 5. Cached by text: the filler, wordy-phrase and local-rewrite checks each mask the same few texts.
"""
@lru_cache(maxsize=1024)
def maskProtected(text: str) -> str:
    from agents.analysis.vagueness import findOptionalMarkers, QUOTE_RE  # pylint: disable=import-outside-toplevel
    def blank(match: re.Match) -> str:
        return re.sub(r"\S", " ", match.group(0))
    masked = QUOTE_RE.sub(blank, CODE_BLOCK_RE.sub(blank, text))
    for sentence in findOptionalMarkers(text):
        masked = re.sub(re.escape(sentence), blank, masked)
    for pattern in MENTIONED_POLITENESS_RES:
        for match in pattern.finditer(masked):
            start, end = match.span("word")
            masked = masked[:start] + re.sub(r"\S", " ", masked[start:end]) + masked[end:]
    return masked

"""
* @brief Estimates how many tokens of politeness, hedging and filler a rewrite could cut.
* @post
* 1. Politeness phrases (POLITENESS_PATTERNS) and filler words (FILLER_WORDS) are found, outside
*    code blocks and optional sentences (maskProtected). Overlapping matches count once.
* 2. Tokens are counted locally with ESTIMATE_ENCODING, for the spans and for the whole prompt.
* 3. Returns (removable tokens, total tokens, the matched spans in order).
"""
def estimateRemovableTokens(text: str) -> tuple[int, int, list[str]]:
    removable, total, ranges = removableRanges(text)
    return removable, total, [text.replace("’", "'")[start:end].strip() for start, end in ranges]

#estimateRemovableTokens with the spans as (start, end) offsets into text, overlaps merged, in order
def removableRanges(text: str) -> tuple[int, int, list[tuple[int, int]]]:
    text = text.replace("’", "'") #curly apostrophes, so "you’re" matches "you're" (same length, so offsets hold)
    masked = maskProtected(text)
    ranges = sorted((match.start(), match.end()) for pattern in (POLITENESS_RE, FILLER_RE)
                    for match in pattern.finditer(masked) if match.group(0).strip())
    merged: list[list[int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    encoding = tiktoken.get_encoding(ESTIMATE_ENCODING)
    removable = sum(len(encoding.encode(text[start:end].strip())) for start, end in merged)
    return removable, len(encoding.encode(text)), [tuple(pair) for pair in merged]

"""
* @brief Flags a prompt when enough of it is politeness, hedging or filler to be worth a rewrite.
* @post
* 1. Flagged at MIN_REMOVABLE_TOKENS removable tokens, or at MIN_REMOVABLE_SHARE of the prompt
*    (with at least MIN_REMOVABLE_FOR_SHARE), so "Please explain TCP vs UDP." isn't flagged for one "please"
*    and "Can you explain DNS?" isn't flagged for two tokens.
* 2. The issue names the spans (up to MAX_SPANS_SHOWN, repeats once) so the Optimizer knows what to cut.
* 3. Returns the issue, or None.
"""
def findRemovableFiller(text: str) -> str | None:
    finding = fillerFinding(text)
    return finding.message if finding else None

#findRemovableFiller as a finding: every span, each with its sentence number when an index is given
def fillerFinding(text: str, index: SentenceIndex | None = None) -> AuditFinding | None:
    removable, total, ranges = removableRanges(text)
    share = removable / total if total else 0.0
    if removable < MIN_REMOVABLE_TOKENS and not (removable >= MIN_REMOVABLE_FOR_SHARE and share >= MIN_REMOVABLE_SHARE):
        return None
    folded = text.replace("’", "'")
    spans = [folded[start:end].strip() for start, end in ranges]
    shown = ", ".join(f"'{span}'" for span in list(dict.fromkeys(spans))[:MAX_SPANS_SHOWN])
    summary = f"About {removable} of {total} tokens are politeness, hedging or filler that can be cut"
    return AuditFinding(FINDING_FILLER, f"{summary}: {shown}", True, summary,
                        tuple(FindingSpan(span, index.covering(start, end) if index else ())
                              for span, (start, end) in zip(spans, ranges)),
                        removable)

"""
* @brief Finds the wordy phrases (WORDY_PHRASES) a rewrite can shorten without changing the request.
* @post
* 1. Code blocks, quoted text and optional sentences are skipped (maskProtected), and so is everything from
*    pasted material on (vagueness.findMaterialStart), since that's the person's material, not their wording.
* 2. Returns the matches in order; their offsets are offsets into text.
* 3. The import is done here, not at the top: vagueness.py imports this module (for loadNlp).
"""
def findWordyPhraseMatches(text: str) -> list[re.Match]:
    from agents.analysis.vagueness import findMaterialStart  # pylint: disable=import-outside-toplevel
    text = text.replace("’", "'")
    masked = maskProtected(text)
    return list(WORDY_PHRASE_RE.finditer(masked, 0, findMaterialStart(text, masked)))

#The shorter form of a matched wordy phrase, whatever its capitals and spacing
def shortFormOf(phrase: str) -> str:
    return WORDY_PHRASES[" ".join(phrase.lower().split())]

"""
* @brief Flags a prompt that asks for the same tone, wording, length, format or audience in more than one sentence.
* @post
* 1. The requirements come from style.findStyle, the check findRewriteProblems holds every rewrite to, so the gate
*    and the rewrite check agree on what a requirement is. Words of one group are one requirement: "Keep the tone
*    professional. Make sure it sounds polished." asks for one tone twice, and "Keep it brief. Don't make it too
*    long." one length twice. Different groups ("a short intro and a detailed conclusion") aren't a repeat.
* 2. These sentences share few or no words, so countRepeatedSentences' lemma overlap misses them. Before 11/15/2026
*    only length was checked here, and "not too long" counted as the opposite of "brief": on evals/prompts.jsonl,
*    53 of 57 "duplicates" prompts never reached the Optimizer; this check flags 49 of them and no prompt expected
*    to stay unchanged.
* 3. Code, quoted and pasted text are left out (findStyle reads vagueness.proseOf), and so is a non-English prompt.
* 4. The import is done here, not at the top: style.py imports this module (for loadNlp and the length words).
* 5. Returns one issue naming every repeated requirement, or None.
"""
def findRepeatedRequirements(text: str) -> str | None:
    finding = repeatedRequirementsFinding(text)
    return finding.message if finding else None

#findRepeatedRequirements as a finding: a span per requirement, with the numbers of the sentences that ask for it
def repeatedRequirementsFinding(text: str, index: SentenceIndex | None = None) -> AuditFinding | None:
    from agents.analysis.style import findStyle, describeRequirement  # pylint: disable=import-outside-toplevel
    repeated = [requirement for requirement in findStyle(text) if requirement.sentences > 1]
    if not repeated:
        return None
    described = [f"{requirement.family}: {describeRequirement(requirement)}" for requirement in repeated]
    summary = "Requirements asked more than once in different words, say each once"
    spans = tuple(FindingSpan(description, tuple(sorted({number for number in map(index.find, requirement.sentenceTexts)
                                                          if number})) if index else ())
                  for description, requirement in zip(described, repeated))
    return AuditFinding(FINDING_REPEATED_REQUIREMENTS, f"{summary}: " + "; ".join(described), True, summary, spans)

"""
* @brief Flags a prompt when shortening its wordy phrases saves enough tokens to be worth a rewrite.
* @post
* 1. The saving is counted locally with ESTIMATE_ENCODING, each phrase against its shorter form.
* 2. Flagged at MIN_REMOVABLE_TOKENS saved, the same bar as filler, so a single "in order to" doesn't send a
*    prompt to the Optimizer for a 2-token cut.
* 3. Returns the issue naming the phrases (up to MAX_SPANS_SHOWN), or None.
"""
def findWordyPhrases(text: str) -> str | None:
    finding = wordyPhrasesFinding(text)
    return finding.message if finding else None

#findWordyPhrases as a finding: a span per phrase, with its shorter form and its sentence number when an index is given
def wordyPhrasesFinding(text: str, index: SentenceIndex | None = None) -> AuditFinding | None:
    matches = findWordyPhraseMatches(text)
    encoding = tiktoken.get_encoding(ESTIMATE_ENCODING)
    saved = sum(len(encoding.encode(" " + match.group(0))) - len(encoding.encode(" " + shortFormOf(match.group(0))))
                for match in matches)
    if saved < MIN_REMOVABLE_TOKENS:
        return None
    pairs = list(dict.fromkeys(f"'{match.group(0)}' -> '{shortFormOf(match.group(0))}'" for match in matches))
    summary = f"About {saved} tokens are wordy phrases with a shorter form"
    spans = tuple(FindingSpan(match.group(0), index.covering(match.start(), match.end()) if index else (),
                              shortFormOf(match.group(0))) for match in matches)
    return AuditFinding(FINDING_WORDY_PHRASES, f"{summary}: {', '.join(pairs[:MAX_SPANS_SHOWN])}", True, summary,
                        spans, saved)

"""
* @brief Runs fast, rule-based checks for common token-waste patterns.
* @post
* 1. The text's token-to-word ratio is checked for signs of verbiage meaning redundancy, or too wordy. Tokens are
*    counted here, locally (o200k_base), whatever the target: the 1.6 bar was set on that count, and a Claude count
*    (~1.48x higher) puts ordinary English above it. Counting here means no caller can pass the wrong count.
* 2. Politeness, hedging and filler are flagged when enough tokens could be cut (findRemovableFiller).
*    Words that make a request optional ("Maybe add tests") aren't counted, since cutting them changes the request.
*    So are wordy phrases with a shorter form, when enough tokens could be saved (findWordyPhrases), and a
*    tone, wording, length, format or audience asked for in more than one sentence (findRepeatedRequirements).
* 3. Excessive blank lines/whitespace are detected.
* 4. Readability (textstat) and grammar-based (spaCy) checks are added on.
* 5. Checks named in skipChecks (prompt_types.py) are left out, since they misfire on that kind of
*    prompt (the token ratio on code, readability on code and research).
* 6. A list of human-readable issue descriptions is returned (empty if none found): the messages of auditFindings,
*    made without locating spans, since only the messages are used.
"""
def runRuleCheck(text: str, skipChecks: frozenset[str] = frozenset()) -> list[str]:
    return [finding.message for finding in auditFindings(text, skipChecks, locate=False)]

#A style note: no spans and no saving estimate, and not cuttable (cuttableIssues)
def styleFinding(kind: str, message: str) -> AuditFinding:
    return AuditFinding(kind, message, False, message)

"""
* @brief Runs the rule checks (runRuleCheck) and returns what they found with where it is and what it would save.
* @post
* 1. Every check runs as runRuleCheck describes, in the same order, and each finding's message is the issue
*    runRuleCheck returns for it.
* 2. Filler, wordy phrases, repeated requirements and repeated sentences are cuttable, with their spans; the style
*    checks (token ratio, blank lines, readability, adverbs) are notes, with none (the same split as cuttableIssues).
* 3. With locate, each span carries the numbers of the sentences it's in, as the Optimizer's message numbers the
*    prompt (SentenceIndex); without it, spans carry none and the prompt isn't split.
"""
def auditFindings(text: str, skipChecks: frozenset[str] = frozenset(), locate: bool = True) -> list[AuditFinding]:
    index = SentenceIndex(text) if locate else None
    findings = []
    word_count = len(text.split())

    if CHECK_TOKEN_RATIO not in skipChecks and word_count > 0 and (localTokenCount(text) / word_count) > 1.6: #chose 1.6 becayse its abit above the token to word ration(1.3). !!! <-- gather data on it
        findings.append(styleFinding(FINDING_TOKEN_RATIO, TOKEN_RATIO_ISSUE))

    for check in (fillerFinding, wordyPhrasesFinding, repeatedRequirementsFinding):
        finding = check(text, index)
        if finding:
            findings.append(finding)

    if "\n\n\n" in text:
        findings.append(styleFinding(FINDING_BLANK_LINES, BLANK_LINES_ISSUE))

    if CHECK_READABILITY not in skipChecks:
        findings.extend(readabilityFindings(text))
    findings.extend(spacyFindings(text, checkAdverbs=CHECK_ADVERBS not in skipChecks, index=index))

    return findings

"""
* @brief Uses textstat to flag prose that is harder to read than it needs to be.
* @post
* 1. Prompts with a code block or fewer than MIN_WORDS_FOR_READABILITY words are skipped,
*    since readability formulas are built for prose and are unreliable on very short text.
* 2. Average sentence length is flagged above MAX_WORDS_PER_SENTENCE.
* 3. A Flesch reading ease below MIN_READING_EASE (long words, long sentences) is flagged.
*    If NLTK's cmudict (used to count syllables) isn't installed, this check is skipped with a warning.
* 4. A list of issue descriptions is returned (empty if none found).
"""
def runReadabilityCheck(text: str) -> list[str]:
    return [finding.message for finding in readabilityFindings(text)]

#runReadabilityCheck as style findings
def readabilityFindings(text: str) -> list[AuditFinding]:
    if "```" in text:
        return []

    word_count = textstat.lexicon_count(text)
    if word_count < MIN_WORDS_FOR_READABILITY:
        return []

    issues = []
    words_per_sentence = word_count / max(textstat.sentence_count(text), 1)
    if words_per_sentence > MAX_WORDS_PER_SENTENCE:
        issues.append(styleFinding(FINDING_LONG_SENTENCES, f"{LONG_SENTENCES_ISSUE} (about {words_per_sentence:.0f} words each on average). Splitting or trimming them usually cuts words"))

    #Flesch counts syllables with NLTK's cmudict, which textstat downloads on first use.
    #If that download failed (no network, SSL certificates), skip this one check instead of crashing the audit
    try:
        reading_ease = textstat.flesch_reading_ease(text)
    except LookupError:
        logger.warning("NLTK cmudict is not installed, skipping the reading ease check. Install it with: python -m nltk.downloader cmudict")
        return issues

    if reading_ease < MIN_READING_EASE:
        issues.append(styleFinding(FINDING_DENSE_WORDING, f"{DENSE_WORDING_ISSUE} (Flesch reading ease {reading_ease:.0f}). Plainer, shorter words usually take fewer tokens"))

    return issues

"""
* @brief Loads the spaCy English model once and reuses it.
* @post
* 1. The model is loaded without the named-entity recognizer, which no check uses.
* 2. If the model isn't installed, a warning is logged (once) and None is returned,
*    so the spaCy checks are skipped instead of breaking the audit.
"""
@lru_cache(maxsize=1)
def loadNlp():
    try:
        return spacy.load(SPACY_MODEL, exclude=["ner"])
    except OSError:
        logger.warning("spaCy model %s is not installed, skipping spaCy checks. Install it with: python -m spacy download %s",
                       SPACY_MODEL, SPACY_MODEL)
        return None

"""
* @brief Uses spaCy's part-of-speech tags and lemmas to find padding and repetition.
* @post
* 1. If the spaCy model isn't available or the text is empty, an empty list is returned.
* 2. The share of adverbs among words is flagged above MAX_ADVERB_RATIO
*    (only for prompts of at least MIN_WORDS_FOR_ADVERBS words, and only if checkAdverbs is True).
* 3. Sentences that repeat an earlier sentence are counted and flagged.
* 4. A list of issue descriptions is returned (empty if none found).
"""
def runSpacyCheck(text: str, checkAdverbs: bool = True) -> list[str]:
    return [finding.message for finding in spacyFindings(text, checkAdverbs)]

#runSpacyCheck as findings: the adverbs note, and the repeated sentences with their sentence numbers and token count
def spacyFindings(text: str, checkAdverbs: bool = True, index: SentenceIndex | None = None) -> list[AuditFinding]:
    nlp = loadNlp()
    if nlp is None or not text.strip():
        return []

    doc = nlp(text)
    issues = []

    words = [token for token in doc if token.is_alpha]
    adverbs = [token for token in words if token.pos_ == "ADV"]
    if checkAdverbs and len(words) >= MIN_WORDS_FOR_ADVERBS and len(adverbs) / len(words) > MAX_ADVERB_RATIO:
        issues.append(styleFinding(FINDING_ADVERBS, f"{ADVERBS_ISSUE} ({len(adverbs)} of {len(words)} words), most can be cut without changing the meaning"))

    repeats = findRepeatedSentences(doc)
    if repeats:
        summary = "Sentences that repeat something already said earlier in the prompt"
        spans = tuple(FindingSpan(sentence.text.strip(), index.covering(sentence.start_char, sentence.end_char)
                                  if index else ())
                      for sentence in repeats)
        issues.append(AuditFinding(FINDING_REPEATED_SENTENCES,
                                   f"{len(repeats)} sentence(s) repeat something already said earlier in the prompt",
                                   True, summary, spans, sum(localTokenCount(span.text) for span in spans)))

    return issues

"""
* @brief Counts sentences that say the same thing as an earlier sentence.
* @post
* 1. Each sentence is reduced to its set of content-word lemmas (no stop words or punctuation),
*    so "Keep it short." and "Keeping it short" compare as the same words.
* 2. A sentence counts as a repeat when its overlap (Jaccard) with an earlier sentence
*    is at least REPEAT_SIMILARITY.
* 3. Sentences with fewer than MIN_CONTENT_WORDS content words are skipped.
* 4. The number of repeated sentences is returned.
"""
def countRepeatedSentences(doc) -> int:
    return len(findRepeatedSentences(doc))

#The sentences countRepeatedSentences counts, in order, as spaCy spans
def findRepeatedSentences(doc) -> list:
    seen: list[set[str]] = []
    repeats = []
    for sentence in doc.sents:
        lemmas = {token.lemma_.lower() for token in sentence if token.is_alpha and not token.is_stop}
        if len(lemmas) < MIN_CONTENT_WORDS:
            continue
        if any(len(lemmas & earlier) / len(lemmas | earlier) >= REPEAT_SIMILARITY for earlier in seen):
            repeats.append(sentence)
        else:
            seen.append(lemmas)
    return repeats

"""
* @brief Rates how much of a prompt could be cut: the severity shown in the extension's details and History.
* @post
* 1. "Low" when no finding is cuttable: a prompt with only style notes (long sentences, adverbs, dense wording) or
*    none has nothing a rewrite is sure to cut, however long it is or however many notes it has.
* 2. "High" when the cuttable findings could save HIGH_REMOVABLE_TOKENS tokens or more, or HIGH_REMOVABLE_SHARE of
*    the prompt with at least MIN_REMOVABLE_TOKENS (removableTokens and totalTokens on the local count).
* 3. "Medium" otherwise, including a cuttable finding with no saving estimate (a repeated requirement).
* 4. Before 11/15/2026 it counted tokens and issues instead: any prompt over 800 tokens was "High" and three style
*    notes were "High" with nothing to cut, so it said how long or how unusual a prompt was, not how wasteful.
"""
def determineSeverity(removableTokens: int, totalTokens: int, cuttable: bool) -> str:
    if not cuttable:
        return "Low"
    share = removableTokens / totalTokens if totalTokens else 0.0
    if removableTokens >= HIGH_REMOVABLE_TOKENS or (removableTokens >= MIN_REMOVABLE_TOKENS
                                                    and share >= HIGH_REMOVABLE_SHARE):
        return "High"
    return "Medium"

"""
* @brief Executes the full audit process on a single user-submitted prompt.
* @post
* 1. The prompt's token count (as the target LLM tokenizes it) and estimated cost are calculated (at
*    inputTokenRate, the person's USD per 1,000 tokens, when given; see estimateCost), and its local
*    count, which the rule checks, severity and the orchestrator's gates use whatever the target.
* 2. Fast, free, rule-based checks are run against the prompt, minus the ones in skipChecks (the prompt
*    type's profile, see prompt_types.py). This makes no API call: a long prompt these checks pass as clean
*    used to also get a dedicated LLM review here (removed 11/4/2026). That review read the whole prompt to
*    judge whether anything was worth cutting, which is exactly what the Optimizer's own first turn has to
*    do anyway; the orchestrator now gives the Optimizer that look itself (orchestrator.py, gated on token
*    count) instead of paying for a second model call to ask the same question first.
* 3. The checks' findings (auditFindings) come back with their spans placed on the prompt's sentence numbers, for
*    the Optimizer's message; issues are their messages. removableTokens is what the cuttable findings could save
*    (never more than the prompt), and the severity is rated from it (determineSeverity).
* 4. A populated AuditResult object is returned, containing all of the above.
"""
@traceable(name="Auditor")
def auditPrompt(prompt: str, target: str = DEFAULT_TARGET, skipChecks: frozenset[str] = frozenset(),
                inputTokenRate: float | None = None) -> AuditResult:
    token_count = countTokens(prompt, target)
    localTokens = localTokenCount(prompt)
    cost = estimateCost(token_count, inputTokenRate)
    findings = auditFindings(prompt, skipChecks)
    removable = min(sum(finding.tokens for finding in findings if finding.cuttable), localTokens)
    severity = determineSeverity(removable, localTokens, any(finding.cuttable for finding in findings))

    return AuditResult(
                        token_count=token_count,
                        localTokenCount=localTokens,
                        estimatedCost=cost,
                        issues=[finding.message for finding in findings],
                        severity=severity,
                        findings=findings,
                        removableTokens=removable,
                        )


#Test dummy haha
if __name__ == "__main__":
    test1 = "Hi world me llamo islam"
    test2 = "Please PLEASE please could you really kindly help me write a essay about some dragons?"
    test3 = ""

    print("Text:", test1)
    print("Token count:", countTokens(test1))
    print()

    print("Text:", test2)
    print("Token count:", countTokens(test2))
    print()

    print("Text:", test3)
    print("Token count:", countTokens(test3))
    
    """
    sample = "Please, please could you kindly just help me write a short story about a dragon please? I would appreciate it so much!"
    result = auditPrompt(sample)
    print(result)
    """
    empty_result = auditPrompt("")
    print(empty_result)