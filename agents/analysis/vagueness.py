import re
import textwrap
from dataclasses import dataclass, field
from functools import lru_cache
from agents.analysis.intent import detectIntent, QUESTION, UNCLEAR, WRAPPER_VERBS
from agents.analysis.locks import (INLINE_CODE_RE, NUMBER_RE, contentWords, splitSentences, shorten,
                                   findPastedMaterial)
from agents.analysis.prompt_types import FILE_RE
from agents.text.nlp import loadNlp, parse
from agents.text.patterns import CODE_BLOCK_RE, QUOTE_RE, URL_RE

SLOT_POINTS = 2 #a missing slot is the strongest signal: the model has to guess something the answer depends on
REFERENCE_POINTS = 2 #"fix this" with nothing attached: the model can't even see what to work on
WORD_POINTS = 1 #one vague word or phrase; the model can usually pick a sensible reading
OPTION_POINTS = 0 #"maybe add tests" isn't vague, it's an option. Reported so it's protected, not scored
#Score thresholds for the level shown to the user
VAGUE_SCORE = 4
SOMEWHAT_VAGUE_SCORE = 2
MAX_QUESTIONS = 3 #more than this and the user stops reading

#Pasted material: quoted text of 3+ words (QUOTE_RE, from locks.py), or after a colon 8+ words or a comma list
#("Rank these: A, B, C")
PASTED_AFTER_COLON_RE = re.compile(r":\s*(?:(?:\S+\s+){7,}\S+|[^,\n]+(?:,[^,\n]+)+)")

#What a fix needs to know: what goes wrong. "it's broken" / "doesn't work" aren't symptoms
SYMPTOM_RE = re.compile(
    r"\b(?:error|errors|exception|traceback|crash(?:es|ed|ing)?|fail(?:s|ed|ing)?|returns?|returning|instead of|expected|"
    r"wrong (?:output|result|answer|value)|undefined|null|none|nan|timeout|times out|hangs?|freezes?|throws?|raises?|"
    r"warning|says|shows|prints|outputs?|slow|leaks?|infinite|off by)\b", re.IGNORECASE)
#Length or format of something to generate
LENGTH_FORMAT_RE = re.compile(
    r"\b(?:words?|sentences?|paragraphs?|pages?|lines?|bullets?|bullet points?|points|items|characters|minutes?|"
    r"slides?|table|json|csv|yaml|markdown|html|list|outline|short|brief|long|detailed|concise|one-liner)\b", re.IGNORECASE)
#Things whose form fixes their length ("a haiku", "a tagline"), so they need no length
FIXED_FORMS = frozenset({"haiku", "tweet", "limerick", "sonnet", "slogan", "tagline", "title", "name", "headline",
                         "caption", "motto", "acronym", "username", "password", "subject", "joke", "riddle", "pun"})
#Code to generate: needs a language instead of a length
CODE_OBJECTS = frozenset({"function", "script", "class", "query", "regex", "program", "code", "method", "snippet",
                          "algorithm", "endpoint", "component", "test", "module", "api"})
LANGUAGE_RE = re.compile(
    r"\b(?:python|javascript|js|typescript|ts|java|kotlin|swift|go|golang|rust|c\+\+|c#|ruby|php|sql|bash|shell|"
    r"powershell|r|scala|dart|html|css|react|node|excel|vba)\b", re.IGNORECASE)
#Prose whose length is up to the model unless the prompt says ("a workout plan" or "a function" has no word count)
LENGTH_OBJECTS = frozenset({"article", "post", "blog", "report", "speech", "essay", "newsletter", "description", "bio",
                            "story", "poem", "summary", "overview", "explanation"})
#Writing whose wording depends on who reads it
AUDIENCE_OBJECTS = frozenset({"explanation", "article", "post", "blog", "report", "presentation", "speech", "tutorial",
                              "guide", "email", "letter", "newsletter", "announcement", "description", "bio", "essay",
                              "message", "proposal", "pitch", "summary", "overview", "lesson", "story"})
AUDIENCE_RE = re.compile(
    r"\bfor\s+\w+|\bto\s+(?:my|our|the|a|an|your)\s+\w+|\b(?:audience|readers?|beginners?|kids?|children|students?|"
    r"experts?|customers?|clients?|team|manager|boss|recruiters?|hiring|investors?|developers?|engineers?|"
    r"non-technical|technical|executives?|year-old|formal|casual|friendly|professional|warm|tone)\b", re.IGNORECASE)
#A direction for "improve / rewrite / optimize": a comparative ("shorter", "more formal") or a goal
DIRECTION_RE = re.compile(
    r"\b(?:more|less|fewer)\s+\w+|\w+er\b(?<!\bever)(?<!\bother)(?<!\bafter)(?<!\bunder)(?<!\bover)(?<!\bpaper)"
    r"(?<!\bletter)(?<!\bcover)(?<!\buser)(?<!\bnumber)(?<!\border)|\bfor\s+\w+|\bso\s+(?:that|it)\b|\bby\s+\w+ing\b|"
    r"\bin terms of\b|\bfocus(?:ing)? on\b|\bwithout\b|\bto be\s+\w+|\bto\s+(?!the\b|a\b|an\b|my\b|our\b|your\b|me\b|us\b)[a-z]+\b|\b(?:readability|readable|performance|speed|"
    r"clarity|grammar|spelling|tone|length|seo|memory|security|formal|casual|concise)\b", re.IGNORECASE)
#Self-directed transforms: the verb already says which way ("shorten", "proofread")
DIRECTED_TRANSFORMS = frozenset({"shorten", "simplify", "expand", "proofread", "paraphrase", "rephrase", "reformat",
                                 "convert", "translate"})
#Transforms whose target is a language or a format ("into French", "to JSON")
TARGET_TRANSFORMS = {"translate": "Translate into which language?", "convert": "Convert to what format?"}
INTO_RE = re.compile(r"\b(?:into|to|as)\s+\w+", re.IGNORECASE)
#What to compare or decide on
CRITERIA_RE = re.compile(
    r"\bfor\s+\w+|\bbased on\b|\bin terms of\b|\bby\s+\w+|\bcriteria\b|\bpros and cons\b|\bon\s+(?:(?:the|their|its)\s+)?"
    r"[a-z]{3,}\b|\b(?:regarding|when it comes to|with respect to)\b|\b\w+er\b(?=\s+than)|"
    r"\b(?:cheap|fast|easy|simple|safe|secure|reliable)\w*\b", re.IGNORECASE)
CATEGORIES_RE = re.compile(r"\binto\s+\w+|\bas\s+(?:either\s+)?\w+|\bcategor(?:y|ies)\b|\blabels?\b", re.IGNORECASE)

#Nouns that name material the user has (or should have) attached: "fix THE FILE", "proofread MY ESSAY"
INPUT_NOUNS = frozenset({"file", "code", "function", "script", "bug", "error", "text", "document", "doc", "article",
                         "essay", "email", "report", "data", "dataset", "table", "spreadsheet", "page", "query", "message",
                         "letter", "image", "picture", "screenshot", "project", "app", "program", "paragraph", "draft",
                         "resume", "cv", "list", "output", "log", "issue", "problem", "thing", "one", "stuff", "version",
                         "website", "site", "repo", "class", "method", "section", "slide", "presentation", "story", "post",
                         "datum"}) #spaCy lemmatizes "data" to "datum"
#What a task is about, so a question can offer options that fit it: a PR review is about bugs and readability,
#not price and speed. Checked in the object first, then the rest of the sentence; the first word that names one wins
DOMAIN_WORDS = {
    "code": CODE_OBJECTS | {"pr", "diff", "commit", "patch", "repo", "repository", "app", "bug", "sql", "backend",
                            "frontend", "database", "schema", "notebook", "codebase"},
    "data": frozenset({"data", "datum", "dataset", "spreadsheet", "csv", "sheet", "column", "row"}),
    "study": frozenset({"homework", "assignment", "exercise", "worksheet", "exam", "quiz", "coursework", "math", "maths",
                        "physics", "chemistry", "algebra", "calculus", "geometry"}),
    "design": frozenset({"design", "logo", "slide", "presentation", "deck", "layout", "ui", "poster", "banner", "mockup",
                         "icon", "interface", "flyer", "website", "landing"}),
    "writing": frozenset({"essay", "email", "letter", "resume", "cv", "article", "post", "blog", "report", "paragraph",
                          "text", "draft", "bio", "story", "poem", "message", "speech", "document", "doc", "paper",
                          "newsletter", "proposal", "pitch", "title", "headline", "sentence", "copy", "statement",
                          "thesis", "intro", "introduction", "caption", "description"}),
}
DOMAIN_NOUNS = frozenset().union(*DOMAIN_WORDS.values())
#Options for each question, by domain (None: the prompt doesn't say what it's about)
DIRECTION_OPTIONS = {"code": ("faster", "easier to read", "shorter"), "writing": ("shorter", "clearer", "more formal"),
                     "design": ("a simpler layout", "bolder colors", "more contrast"), None: ("shorter", "clearer", "faster")}
OPTIMIZE_OPTIONS = {"code": ("speed", "memory use", "readability"), "writing": ("length", "clarity", "search ranking"),
                    None: ("speed", "size", "clarity")}
REVIEW_FOCUS = {"code": ("bugs", "readability", "design", "performance"), "writing": ("grammar", "clarity", "tone", "structure"),
                "design": ("layout", "colors", "readability"), None: ("mistakes", "clarity", "overall quality")}
COMPARE_CRITERIA = {"code": ("performance", "ease of use", "community support"), None: ("price", "quality", "ease of use")}
UNCLEAR_OPTIONS = {"code": ("explain it", "review it", "fix a bug", "add a feature"),
                   "writing": ("proofread it", "rewrite it", "shorten it", "give feedback"),
                   "study": ("explain the concepts", "check your answers", "walk through a problem step by step"),
                   "design": ("give feedback", "suggest changes", "redo it"),
                   "data": ("clean it", "summarize it", "chart it"),
                   None: ("review it", "rewrite it", "explain it", "check it for mistakes")}
#Verbs that judge one thing (what to look for) rather than choose between several (what to compare on)
REVIEW_VERBS = frozenset({"review", "evaluate", "assess", "rate"})
#Verbs that pick one, maybe out of nothing listed ("Recommend a laptop"), so "compare them" doesn't fit
PICK_VERBS = frozenset({"recommend", "choose", "pick", "decide"})
#A fix's object that's a fault, not material: "fix the login bug" -> paste the code, not the bug
FAULT_NOUNS = frozenset({"bug", "error", "issue", "problem", "crash"})
#A fix whose object says what's wrong: "fix the formatting" needs no error message
SELF_EVIDENT_FIXES = frozenset({"formatting", "format", "grammar", "spelling", "typo", "typos", "punctuation", "wording",
                                "indentation", "style", "capitalization", "alignment", "layout", "tone"})
#Words that make a request about programming, whatever the task ("Explain recursion", "I want to learn to code").
#Words with an everyday meaning too ("program", "loop", "library", "exception") are left out
CODING_RE = re.compile(
    r"\b(?:code|coding|programming|scripts?|snippets?|regex(?:es)?|algorithms?|recursion|recursive|"
    r"(?:for|while) loops?|arrays?|pointers?|async|await|callbacks?|closures?|compil(?:e|er|ing)|"
    r"syntax errors?|stack traces?|segfault|bugs?|debug(?:ging)?|refactor(?:ing)?|endpoints?|apis?|hash ?maps?|"
    r"linked lists?|data structures?|object[- ]oriented|inheritance|polymorphism|memory leaks?|unit tests?)\b", re.IGNORECASE)
#"How do I reverse a list?": an everyday noun that's code when a coding verb acts on it (asked as a question)
HOW_TO_CODE_RE = re.compile(
    r"\b(?:reverse|sort|iterate (?:over|through)|loop (?:over|through)|parse|declare|instantiate|import|concatenate|"
    r"append to|split|read|serialize|deserialize)\s+(?:(?:a|an|the)\s+)?(?:list|string|array|dictionary|dict|object|"
    r"variable|file|json|integer|int|class)\b", re.IGNORECASE)
#Prose written about code ("a limerick about a programmer", "a technical spec"), which needs no language
PROSE_FORMS = DOMAIN_WORDS["writing"] | LENGTH_OBJECTS | FIXED_FORMS | {"limerick", "spec", "specification", "policy",
                                                                      "plan", "outline", "checklist"}
#The person's own code: pasting it shows the language, and its empty reference already asks for it
OWN_CODE_RE = re.compile(r"\b(?:my|our|this|that|the|these|those)\s+(?:\w+\s+)?(?:code|script|function|program|app|"
                         r"query|class|method|repo|pr|codebase|snippet|project|bug|error)\b", re.IGNORECASE)
#School subjects too broad to answer about without a topic ("Help me with my math homework")
SUBJECT_TOPICS = {
    "math": "Which math topic is it: algebra, geometry, calculus, statistics, or something else?",
    "physics": "Which physics topic is it: motion and forces, electricity, waves, or something else?",
    "chemistry": "Which chemistry topic is it: bonding, reactions, stoichiometry, or something else?",
    "biology": "Which biology topic is it: cells, genetics, ecology, or something else?",
    "history": "Which period or event in history is it about?",
    "science": "Which science topic is it?",
    "economics": "Which economics topic is it: supply and demand, markets, macroeconomics, or something else?",
}
SUBJECT_ALIASES = {"maths": "math", "mathematics": "math"}
#Nouns that don't name a topic: what the work is, when it's due, who it's for
GENERIC_STUDY_NOUNS = frozenset({
    "homework", "assignment", "exam", "test", "quiz", "class", "course", "problem", "question", "exercise", "worksheet",
    "lesson", "concept", "topic", "subject", "help", "tomorrow", "today", "tonight", "week", "weekend", "time", "grade",
    "teacher", "school", "college", "university", "semester", "study", "tutor", "practice", "stuff", "thing", "unit",
    "final", "midterm", "project", "answer", "way", "lot", "bit", "basic", "basics", "fundamental", "fundamentals",
    "hour", "minute", "day", "night", "student", "kid", "son", "daughter", "child", "level"})
#"Help me learn / understand / study X": the request is to explain X, so "what should I do?" doesn't fit
LEARN_VERBS = frozenset({"learn", "understand", "study"})

#A problem described without saying what goes wrong ("my script is broken"): the task is a fix, not unclear
PROBLEM_RE = re.compile(r"\b(?:not working|(?:does|do|is|are|did|was|wo)n'?t (?:work|run|load|compile)|broken|bugs?|"
                        r"buggy|wrong|(?:issue|problem)s? with)\b", re.IGNORECASE)

REFERRING_DETERMINERS = frozenset({"this", "that", "these", "those", "the", "my", "our", "your"})
#"these reviews", "those numbers": plural pointers almost always mean items the user meant to paste
PLURAL_POINTERS = frozenset({"these", "those"})
REFERRING_PRONOUNS = frozenset({"this", "that", "these", "those", "it", "them"})

#Judgement words: fine with a standard after them ("cleaner, i.e. no nested ifs"), vague without one
JUDGEMENT_WORDS = frozenset({"better", "best", "good", "great", "nice", "cleaner", "professional", "proper", "properly",
                             "optimized", "optimised", "modern", "engaging", "interesting", "polished", "efficient",
                             "elegant", "robust", "appropriate", "perfect", "amazing", "awesome", "cool", "solid",
                             "natural", "fancy", "pretty", "beautiful", "impressive", "user-friendly", "high-quality"})
JUDGEMENT_PHRASE_RE = re.compile(r"\b(?:user-friendly|high-quality|best practices?)\b", re.IGNORECASE)
CRITERION_AFTER_RE = re.compile(
    r"\b(?:i\.e|e\.g|such as|like|meaning|for example|than|so that|without|with no|no more than|under|at least|"
    r"at most|by\s+\w+ing)\b|[:(]|\d", re.IGNORECASE)
CRITERION_WINDOW = 8 #words after a judgement word that are searched for its standard
#Social phrases, not standards: "Good morning", "Good luck", "Have a great day", "Great question"
GREETING_NOUNS = frozenset({"morning", "afternoon", "evening", "night", "luck", "question", "job"})
WISHED_NOUNS = frozenset({"day", "week", "weekend", "time"}) #only when wished: "have a great day", not "plan a great day"
WISH_VERBS = frozenset({"have", "hope", "enjoy", "wish"})
#"I hope your day is going great", "Thanks so much, I appreciate it": what's under these is small talk
SMALL_TALK_VERBS = frozenset({"hope", "wish", "trust", "thank", "appreciate"})
#"That's perfect!", "This looks great": a reaction to what's there, not a standard for what to make
REACTION_VERBS = frozenset({"be", "go", "sound", "look", "seem"})
REACTION_SUBJECTS = frozenset({"that", "this", "everything", "all", "things", "you"})

#Amounts with no number: fine when the sentence has a number, vague otherwise. "short story" is a genre
FUZZY_RE = re.compile(
    r"\b(?:some|a few|a couple(?: of)?|several|a lot(?: of)?|lots of|many|short(?! story| stories)|brief(?:ly)?|"
    r"quick(?:ly)?|long|detailed|a bit|a little|etc\.?|and so on|and stuff|or so|something like|stuff)(?!\w)", re.IGNORECASE)
FUZZY_LIST_ENDINGS = frozenset({"etc", "etc.", "and so on", "and stuff"})
FUZZY_LENGTH_WORDS = frozenset({"short", "brief", "briefly", "quick", "quickly", "long", "detailed"})

#Verbs with more than one reasonable reading, and the question that settles which
AMBIGUOUS_VERBS = {
    "test": "Should I write tests, or run it and report what happens?",
    "clean": "Clean it how: remove duplicates, fix formatting, or drop missing values?",
    "update": "Update it how: change the content, or upgrade it to a newer version?",
    "check": "Check it for what: errors, style, or whether it works?",
    "handle": "Handle it how: catch and log it, retry, or show an error?",
    "format": "Format it how, and into what?",
    "look": "Should I review it, explain it, or fix it?",
    "deal": "Deal with it how: fix it, remove it, or work around it?",
    "process": "Process it how: what should happen to each item?",
}
#The same verbs, asked about what they act on: checking an email is about typos, not "whether it works"
AMBIGUOUS_BY_DOMAIN = {
    "check": {"writing": "Check it for what: typos and grammar, tone, or clarity?",
              "code": "Check it for what: bugs, style, or whether it runs?"},
    "clean": {"code": "Clean it up how: rename things, remove dead code, or split it into smaller pieces?",
              "writing": "Clean it up how: fix typos, tighten the wording, or fix the formatting?",
              None: "Clean it how: what should be removed or fixed?"},
}

REQUEST_DEPS = frozenset({"ROOT", "conj", "xcomp", "ccomp"})

#Scope with no edge: the model decides how much to do
OPEN_SCOPE_RE = re.compile(
    r"\b(?:anything else(?: you think)?(?: is| would be)?(?: relevant| useful| helpful)?|whatever you (?:think|want|like)|"
    r"anything (?:you think|relevant|useful)|as needed|if necessary|and more(?![ \t]+[a-z])|or something|or whatever|you decide|"
    r"up to you|any other (?:ideas|suggestions|improvements))\b", re.IGNORECASE)

#Words that make a request optional. FILLER_WORDS has some of them, but here they carry meaning:
#"Maybe add tests" -> "Add tests" turns an option into a requirement
HEDGE_WORDS = frozenset({"maybe", "possibly", "perhaps", "optionally", "ideally"})
HEDGE_PHRASE_RE = re.compile(r"\b(?:if possible|if you can|if needed|if you have time|feel free to|bonus points?|"
                             r"optional(?:ly)?|nice to have)\b", re.IGNORECASE)
#Anything a rewrite can use to keep a request optional
KEEPS_OPTION_RE = re.compile(r"\b(?:maybe|possibly|perhaps|optional(?:ly)?|ideally|if possible|if you can|if needed|"
                             r"if you have time|feel free|bonus|nice to have|can|could|may|might)\b", re.IGNORECASE)

@dataclass(frozen=True)
class VagueSignal:
    kind: str #"missing slot", "empty reference", "judgement word", "fuzzy amount", "ambiguous word", "open scope", "optional"
    phrase: str #the words that triggered it (for a missing slot, what's missing)
    points: int
    question: str = "" #a clarifying question for the user, empty for "optional"

@dataclass
class VaguenessReport:
    signals: list[VagueSignal] = field(default_factory=list)
    score: int = 0
    level: str = "clear" #"clear", "somewhat vague" or "vague"
    questions: list[str] = field(default_factory=list) #at most MAX_QUESTIONS, highest points first
    optionalParts: list[str] = field(default_factory=list) #sentences with an option a rewrite must keep optional

#One asked question, laid out for the extension to show as a blank in the prompt with answers to tap
@dataclass(frozen=True)
class Clarification:
    question: str #what to ask, without the options it used to list
    label: str #a short name for the answer ("for", "length", "better"); empty when the question isn't the report's
    options: tuple[str, ...] = () #answers to tap; empty when only a typed answer fits ("Paste it or name it")
    start: int | None = None #where the words it asks about sit in the prompt; None when they aren't in it
    end: int | None = None

#Short names for the slots findMissingSlots reports, for the answer rows
SLOT_LABELS = {"audience": "for", "length or format": "length", "which language": "language", "what to improve": "goal",
               "criteria": "criteria", "target": "into", "categories": "categories", "what goes wrong": "problem",
               "what to fix": "material", "what for": "purpose"}
#Answers to offer for slots whose question doesn't list any
SLOT_OPTIONS = {"audience": ("beginners", "experts", "customers", "your team"),
                "length or format": ("about 300 words", "about 800 words", "a bulleted list"),
                "which language": ("Python", "JavaScript", "TypeScript")}
TARGET_OPTIONS = {TARGET_TRANSFORMS["translate"]: ("Spanish", "French", "German"),
                  TARGET_TRANSFORMS["convert"]: ("JSON", "CSV", "Markdown")}
#For "short", "brief", "detailed" with no number (findFuzzyAmounts' length question)
LENGTH_WORD_OPTIONS = ("about 100 words", "about 300 words", "about 800 words")
MAX_LABEL_LENGTH = 24
#"Check it for what: errors, style, or whether it works?": the ask, then the options
LISTED_OPTIONS_RE = re.compile(r"^(?P<ask>[^:]+?):\s*(?P<options>[^:]+)\?$")
#"Should I write tests, or run it and report what happens?": the options are the question
SHOULD_I_RE = re.compile(r"^Should I (?P<options>.+)\?$")
QUOTED_RE = re.compile(r'"([^"]+)"')

"""
* @brief Reads the options a question lists ("a, b, or c, or something else?").
* @post
* 1. Only a comma list counts, so "what should be removed or fixed" isn't split into two answers.
* 2. The "or" before the last option and "something else" are dropped: the extension always lets the person type.
* 3. Fewer than two options gives none.
"""
def listedOptions(text: str) -> tuple[str, ...]:
    parts = [part.strip() for part in re.split(r",\s*", text)]
    if len(parts) < 2:
        return ()
    parts[-1] = re.sub(r"^or\s+", "", parts[-1])
    options = tuple(part for part in parts if part and part.lower() != "something else")
    return options if len(options) >= 2 else ()

"""
* @brief Splits a question into what it asks and the options it lists.
* @post
* 1. "Optimize the code for what: speed, size, or something else?" -> ("Optimize the code for what?", (speed, size)).
* 2. "Should I review it, explain it, or fix it?" keeps its wording, since the options are the question.
* 3. A question that lists nothing is returned as it is, with no options.
"""
def splitOptions(question: str) -> tuple[str, tuple[str, ...]]:
    text = question.strip()
    listed = LISTED_OPTIONS_RE.match(text)
    if listed and (options := listedOptions(listed["options"])):
        return listed["ask"].strip() + "?", options
    should = SHOULD_I_RE.match(text)
    if should and (options := listedOptions(should["options"])):
        return text, options
    return text, ()

#"audience" -> "for", "what to do with my essay" -> "task", "better" -> "better"
def labelOf(signal: VagueSignal) -> str:
    if signal.phrase in SLOT_LABELS:
        return SLOT_LABELS[signal.phrase]
    if signal.phrase.startswith("what to do"):
        return "task"
    if signal.phrase.startswith("which ") and signal.phrase.endswith(" topic"):
        return "topic"
    return textwrap.shorten(signal.phrase, width=MAX_LABEL_LENGTH, placeholder="…")

"""
* @brief Where in the prompt the words a signal asks about are, for the blank the extension draws there.
* @post
* 1. The signal's own words first (for a missing slot there are none: "audience" names what's missing), then words
*    its question quotes ('What should "better" mean here').
* 2. Several length words ("short, brief") are found by the first.
* 3. The first whole-word match, ignoring case; (None, None) when none is in the prompt.
"""
def anchorOf(prompt: str, signal: VagueSignal) -> tuple[int | None, int | None]:
    phrases = [] if signal.kind == "missing slot" else [signal.phrase.split(", ")[0]]
    #"which math topic" sits on "math", "which data structures topic" on "data structures"
    topic = re.fullmatch(r"which (.+) topic", signal.phrase) if signal.kind == "missing slot" else None
    if topic:
        phrases.append(topic.group(1))
    phrases += QUOTED_RE.findall(signal.question)
    for phrase in phrases:
        match = re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", prompt, re.IGNORECASE)
        if match:
            return match.start(), match.end()
    return None, None

"""
* @brief Lays out asked questions for the extension: each as a blank in the prompt with answers to tap.
* @post
* 1. One Clarification per question, in order, so the extension can pair them with questions.
* 2. A question that's one of the report's (the vagueness questions, or the Optimizer asking one of them word for
*    word) gets the signal's label, its listed options or the slot's defaults (SLOT_OPTIONS, TARGET_OPTIONS), and
*    where its words are in prompt.
* 3. "Do you want all of these, or only one: write or test?" offers all of them, or each one alone, and a length
*    word with no number ("a short post") offers word counts (LENGTH_WORD_OPTIONS).
* 4. Another question (the Optimizer's own) keeps any options it lists, with no label and no place in the prompt.
* 5. Blanks never overlap: a later question whose words overlap an earlier one's gets no place.
"""
def clarificationsFor(prompt: str, report: VaguenessReport, questions: list[str]) -> list[Clarification]:
    bySignal = {signal.question.strip().lower(): signal for signal in report.signals if signal.question}
    placed: list[tuple[int, int]] = []
    clarifications = []
    for question in questions:
        text, options = splitOptions(question)
        signal = bySignal.get(question.strip().lower())
        if signal is None:
            clarifications.append(Clarification(text, "", options))
            continue
        if signal.kind == "open scope" and " or " in signal.phrase:
            options = ("all of them", *(f"only {verb}" for verb in signal.phrase.split(" or ")))
        if signal.kind == "fuzzy amount" and signal.phrase.split(", ")[0].lower() in FUZZY_LENGTH_WORDS:
            options = LENGTH_WORD_OPTIONS
        options = options or SLOT_OPTIONS.get(signal.phrase, ()) or TARGET_OPTIONS.get(question.strip(), ())
        start, end = anchorOf(prompt, signal)
        if start is not None and any(start < placedEnd and placedStart < end for placedStart, placedEnd in placed):
            start = end = None
        if start is not None:
            placed.append((start, end))
        clarifications.append(Clarification(text, labelOf(signal), options, start, end))
    return clarifications

"""
* @brief Tells whether the prompt has material attached for "this" / "the file" to point to.
* @post
* 1. Code blocks, inline code, URLs, file names and quoted text of 3+ words count.
* 2. So do 8+ words after a colon ("Proofread this: <pasted paragraph>").
"""
def hasAttachedInput(prompt: str) -> bool:
    if CODE_BLOCK_RE.search(prompt) or INLINE_CODE_RE.search(prompt) or URL_RE.search(prompt) or FILE_RE.search(prompt):
        return True
    if any(len(quote.split()) >= 3 for quote in QUOTE_RE.findall(prompt)):
        return True
    return PASTED_AFTER_COLON_RE.search(prompt) is not None

"""
* @brief Where the person's own wording ends and their material begins, for the local edits.
* @post
* 1. The earlier of PASTED_AFTER_COLON_RE in masked (maskProtected's output, the same length as text) and
*    locks.findPastedMaterial in text, which also finds material after a blank line ("Rewrite this FAQ...\n\nQ: ...").
* 2. len(masked) when there's neither, so the whole prompt is the person's wording.
* 3. The local edits stop here, since the lock check rejects any rewrite that changes the material.
"""
def findMaterialStart(text: str, masked: str) -> int:
    pasted = PASTED_AFTER_COLON_RE.search(masked)
    starts = [pasted.start() if pasted else len(masked), findPastedMaterial(text)]
    return min(start for start in starts if start is not None)

#Prose to look for vague words in: no code, URLs, quoted or pasted text, which are the user's material, not their wording
def proseOf(prompt: str) -> str:
    text = CODE_BLOCK_RE.sub("\n", prompt.replace("’", "'"))
    text = QUOTE_RE.sub(" ", URL_RE.sub(" ", INLINE_CODE_RE.sub(" ", text)))
    return PASTED_AFTER_COLON_RE.sub(":", text)

#"a short blog post" -> "the short blog post", for questions about it
def theObject(phrase: str | None) -> str:
    if not phrase:
        return "it"
    return "the " + re.sub(r"^(?:a|an|the|some|my|our|your|this|that|these|those)\s+", "", phrase, flags=re.IGNORECASE)

#"my homework" -> "your homework": the question is asked back to the person
def yourObject(phrase: str) -> str:
    return re.sub(r"^(?:my|our)\b", "your", phrase, flags=re.IGNORECASE)

#"the code" when the object is a thing a question can name, else "it" ("Make the design pop": the head is "pop")
def nameObject(action) -> str:
    head = action.objectHead
    return theObject(action.object) if head and (head in DOMAIN_NOUNS or head in INPUT_NOUNS) else "it"

"""
* @brief Says what a task is about (a key of DOMAIN_WORDS), so its question can offer options that fit.
* @post
* 1. The object's words are checked first, then the sentence's: "Write an email about the bug" is writing.
* 2. Within a text the first word that names a domain wins. Plurals count ("slides").
* 3. None when no word names one.
"""
def domainOf(*texts: str | None) -> str | None:
    for text in texts:
        for word in re.findall(r"[a-z]+", (text or "").lower()):
            for domain, words in DOMAIN_WORDS.items():
                if word in words or (word.endswith("s") and word[:-1] in words):
                    return domain
    return None

#"a, b, or c, or something else?"
def offer(options: tuple[str, ...]) -> str:
    return ", ".join(options) + ", or something else?"

"""
* @brief The question for a transform with no direction ("improve it" toward what?).
* @post
* 1. "optimize" asks what to optimize for; other verbs ask what should change.
* 2. Judgement words in the sentence ("cleaner", "professional") are quoted, since saying what they mean is the
*    direction. findVagueness then drops their own questions, which would ask the same thing.
* 3. The options fit the domain (code: faster, easier to read; writing: shorter, clearer).
"""
def directionQuestion(action, domain: str | None) -> str:
    target = nameObject(action)
    if action.verb in ("clean up", "tidy up"):
        cleanQuestions = AMBIGUOUS_BY_DOMAIN["clean"]
        return cleanQuestions.get(domain, cleanQuestions[None])
    if action.verb == "optimize":
        return f"Optimize {target} for what: " + offer(OPTIMIZE_OPTIONS.get(domain, OPTIMIZE_OPTIONS[None]))
    options = offer(DIRECTION_OPTIONS.get(domain, DIRECTION_OPTIONS[None]))
    judged = list(dict.fromkeys(word for word in re.findall(r"[\w-]+", action.sentence) if word.lower() in JUDGEMENT_WORDS))
    if judged:
        about = "here" if target == "it" else f"for {target}"
        return f'What should {" and ".join(f"{chr(34)}{word}{chr(34)}" for word in judged)} mean {about}: {options}'
    return f"What should change about {target}: {options}"

"""
* @brief The question for a compare/decide task with no criteria.
* @post
* 1. Judging one thing (REVIEW_VERBS: "Review my PR") asks what to look for in it; choosing between things
*    ("compare", "rank", "recommend") asks what to compare them on.
* 2. The options fit the domain: a PR review is about bugs and readability, a laptop about price and quality.
"""
def criteriaQuestion(action, domain: str | None) -> str:
    if action.verb in REVIEW_VERBS:
        target = nameObject(action)
        lookIn = "" if target == "it" else f" in {target}"
        return f"What should I look for{lookIn}: " + offer(REVIEW_FOCUS.get(domain, REVIEW_FOCUS[None]))
    criteria = offer(COMPARE_CRITERIA.get(domain, COMPARE_CRITERIA[None]))
    if action.verb in PICK_VERBS:
        return "What matters most to you: " + criteria
    return "What should I compare them on: " + criteria

"""
* @brief Finds slots each of the prompt's tasks needs but doesn't fill.
* @post
* 1. fix needs what to fix (attached input) and what goes wrong (a symptom, not "it's broken"). A fix whose
*    object says what's wrong ("fix the formatting", SELF_EVIDENT_FIXES) needs no symptom.
* 2. generate needs a length or format (code needs a language instead; a haiku or a tagline needs neither),
*    and writing meant for readers ("an email", "an explanation") needs an audience.
* 3. transform needs a direction ("improve" toward what?); translate and convert need a target.
* 4. compare/decide needs criteria, classify needs categories.
* 5. UNCLEAR tasks are missing the action itself, unless the prompt describes a problem ("my script keeps
*    crashing, can you help?"): that's a fix, which needs only what goes wrong.
* 6. Slots are looked for in the whole prompt, since constraints often sit in other sentences.
* 7. Each question offers options that fit what the task is about (domainOf), so a PR review isn't asked
*    about price, and a design isn't asked to be "faster".
"""
def findMissingSlots(prompt: str, intent, attached: bool) -> list[VagueSignal]:
    prose = proseOf(prompt)
    signals = []

    def missing(phrase: str, question: str):
        signals.append(VagueSignal("missing slot", phrase, SLOT_POINTS, question))

    def missingSymptom(domain: str | None):
        if domain == "writing":
            missing("what goes wrong", "What's wrong with it now: typos, unclear wording, the tone, or something else?")
        elif domain in ("code", None):
            missing("what goes wrong", "What goes wrong? Paste the error, or say what happens and what you expected.")
        else:
            missing("what goes wrong", "What goes wrong? Say what happens and what you expected.")

    hasNumber = NUMBER_RE.search(prose) is not None
    #"better" is a comparative but no direction: judgement words don't say which way to go
    directionProse = re.sub(r"\b(?:" + "|".join(map(re.escape, JUDGEMENT_WORDS)) + r")\b", " ", prose, flags=re.IGNORECASE)
    for action in intent.actions:
        head = action.objectHead
        domain = domainOf(action.object, action.sentence)
        if action.actionClass == UNCLEAR:
            if SYMPTOM_RE.search(prose) or PROBLEM_RE.search(prose):
                if not SYMPTOM_RE.search(prose):
                    missingSymptom(domain)
                continue
            if action.verb in LEARN_VERBS:
                continue
            target = f" with {action.object}" if action.object else ""
            question = f" with {yourObject(action.object)}" if action.object else ""
            options = UNCLEAR_OPTIONS.get(domain, UNCLEAR_OPTIONS[None])
            missing(f"what to do{target}", f"What should I do{question}: " + ", ".join(options[:-1]) + f", or {options[-1]}?")
        elif action.actionClass == "fix" and action.verb == "solve" and domain != "code":
            #"Solve this math problem": the problem is the material, and nothing "goes wrong"
            if not attached and not NUMBER_RE.search(prose) and "=" not in prose:
                missing("what to fix", "Paste the problem you want solved.")
        elif action.actionClass == "fix":
            if not attached:
                if head in FAULT_NOUNS:
                    missing("what to fix", f"Paste the code where {theObject(action.object)} happens.")
                elif head and (head in DOMAIN_NOUNS or head in INPUT_NOUNS):
                    missing("what to fix", f"Paste {theObject(action.object)} that needs fixing.")
                else:
                    missing("what to fix", "Paste the code or text that needs fixing.")
            objectWords = set(re.findall(r"[a-z]+", (action.object or "").lower()))
            if not SYMPTOM_RE.search(prompt) and not objectWords & SELF_EVIDENT_FIXES:
                missingSymptom(domain)
        elif action.actionClass == "generate":
            if head in CODE_OBJECTS:
                if not LANGUAGE_RE.search(prose) and not FILE_RE.search(prompt):
                    missing("which language", "Which programming language should it be in?")
            elif head in LENGTH_OBJECTS and not hasNumber and not LENGTH_FORMAT_RE.search(prose):
                missing("length or format", f"How long should {theObject(action.object)} be, and in what format?")
            if head in AUDIENCE_OBJECTS and not AUDIENCE_RE.search(prose):
                missing("audience", f"Who is {theObject(action.object)} for?")
        elif action.actionClass == "transform":
            verb = action.verb
            if verb in TARGET_TRANSFORMS:
                if not INTO_RE.search(prose):
                    missing("target", TARGET_TRANSFORMS[verb])
            elif verb not in DIRECTED_TRANSFORMS and not DIRECTION_RE.search(directionProse):
                missing("what to improve", directionQuestion(action, domain))
        elif action.actionClass == "compare":
            if not CRITERIA_RE.search(prose):
                missing("criteria", criteriaQuestion(action, domain))
        elif action.actionClass == "classify":
            if not CATEGORIES_RE.search(prose):
                missing("categories", "Which categories should I sort them into?")
    if not any(signal.phrase == "which language" for signal in signals) and needsLanguage(prompt, prose, intent, attached):
        missing("which language", "Which programming language are you using?")
    return signals

"""
* @brief Tells whether a programming request leaves out the language, whatever its task ("Explain recursion",
*        "How do I reverse a list?", "I want to learn to code"): examples and answers depend on it.
* @post
* 1. A coding word (CODING_RE) or, for a question or explanation, a coding verb on an everyday noun
*    (HOW_TO_CODE_RE: "reverse a list", "read a file") makes the request about programming.
* 2. A named language, a file name or attached material (whose code shows the language) fills it.
* 3. So does the person's own code ("my script", "the login bug"): pasting it shows the language, and its
*    empty reference already asks for it.
* 4. A math subject makes it math, not code ("the Euclidean algorithm in my math class").
* 5. Writing prose about code ("a limerick about a programmer", "a technical spec", PROSE_FORMS) needs none.
* 6. Only the person's own wording is read: a pasted contract that "promises" something isn't code.
"""
def needsLanguage(prompt: str, prose: str, intent, attached: bool) -> bool:
    pasted = findPastedMaterial(prose)
    prose = prose[:pasted] if pasted is not None else prose
    if attached or LANGUAGE_RE.search(prose) or FILE_RE.search(prompt) or OWN_CODE_RE.search(prose):
        return False
    if any(action.actionClass == "generate" and action.objectHead in PROSE_FORMS for action in intent.actions):
        return False
    if any(subjectOf(word) for word in re.findall(r"[a-z]+", prose.lower())):
        return False
    howTo = any(action.actionClass in (QUESTION, "explain") for action in intent.actions) and HOW_TO_CODE_RE.search(prose)
    return bool(CODING_RE.search(prose) or howTo)

#"maths" -> "math"; None for a word that isn't a broad subject (SUBJECT_TOPICS)
def subjectOf(word: str) -> str | None:
    subject = SUBJECT_ALIASES.get(word, word)
    return subject if subject in SUBJECT_TOPICS else None

"""
* @brief Finds a broad school subject with no topic ("Help me with my math homework", "I'm bad at physics,
*        teach me"): the answer depends on which part of it.
* @post
* 1. The first subject word (SUBJECT_TOPICS, "maths" counts as math) asks which topic, with options that fit it.
* 2. Any other noun that isn't generic study talk (GENERIC_STUDY_NOUNS: homework, exam, tomorrow...) names the
*    topic ("my math homework on fractions", "what a variable is in math"), and so does a number or an equation.
* 3. Attached or pasted material is the topic: nothing is asked.
"""
def findMissingTopic(doc, prose: str, attached: bool) -> list[VagueSignal]:
    if attached or NUMBER_RE.search(prose) or "=" in prose:
        return []
    subject = next((subjectOf(token.lower_) for token in doc if subjectOf(token.lower_)), None)
    if subject is None:
        return []
    for token in doc:
        lemma = token.lemma_.lower()
        if (token.pos_ in ("NOUN", "PROPN") and not subjectOf(token.lower_) and lemma not in GENERIC_STUDY_NOUNS
                and token.lower_ not in GENERIC_STUDY_NOUNS):
            return []
    return [VagueSignal("missing slot", f"which {subject} topic", SLOT_POINTS, SUBJECT_TOPICS[subject])]

#Fields too broad to explain or teach without knowing which part ("I don't understand data structures"), with the
#parts to offer. Matched as whole phrases, longest first, so "data structures and algorithms" wins over "algorithms"
BROAD_FIELDS = {
    "data structures and algorithms": ("Big-O and complexity", "arrays and linked lists", "trees and graphs",
                                       "sorting and searching"),
    "data structures": ("arrays and linked lists", "stacks and queues", "trees and graphs", "hash tables"),
    "algorithms": ("Big-O and complexity", "sorting and searching", "recursion", "dynamic programming"),
    "machine learning": ("regression", "neural networks", "decision trees", "evaluating models"),
    "computer science": ("programming basics", "data structures", "algorithms", "how computers work"),
    "programming": ("variables and types", "loops and conditions", "functions", "classes and objects"),
    "coding": ("variables and types", "loops and conditions", "functions", "classes and objects"),
    "databases": ("SQL queries and joins", "schema design", "indexes", "transactions"),
    "networking": ("TCP/IP", "HTTP", "DNS", "routing"),
    "operating systems": ("processes and threads", "memory", "file systems", "scheduling"),
    "statistics": ("probability", "distributions", "hypothesis testing", "regression"),
    "calculus": ("limits", "derivatives", "integrals", "series"),
    "linear algebra": ("vectors and matrices", "solving systems of equations", "eigenvalues", "transformations"),
}
FIELD_ALIASES = {"dsa": "data structures and algorithms", "ml": "machine learning", "cs": "computer science",
                 "os": "operating systems", "stats": "statistics"}
BROAD_FIELD_RE = re.compile(r"\b(" + "|".join(re.escape(name) for name in sorted([*BROAD_FIELDS, *FIELD_ALIASES], key=len,
                                                                                    reverse=True)) + r")\b", re.IGNORECASE)
#Trouble with something ("I don't understand", "I'm lost in", "struggling with"), which asks for teaching, not a task
CONFUSION_RE = re.compile(r"\b(?:(?:do(?:n'?t| not)|dont|can'?t|cannot|still don'?t)\s+(?:really\s+|fully\s+)?"
                          r"(?:understand|get|grasp)|confus(?:ed|ing)|struggl\w*|lost|bad at|stuck (?:on|with))\b",
                          re.IGNORECASE)
LEARNING_RE = re.compile(r"\b(?:help me (?:with|understand|learn|study)|(?:want|need|trying|have) to (?:learn|understand|"
                         r"study)|teach me|explain|learn(?:ing)?|study(?:ing)?|get better at)\b", re.IGNORECASE)
#Words that already say which part: "data structures, especially linked lists", "algorithms like quicksort"
NARROWING_RE = re.compile(r"\b(?:especially|particularly|specifically|in particular|such as|like|e\.g|for example|"
                          r"mainly|mostly|only)\b|:", re.IGNORECASE)
#Words that already say what it's for
PURPOSE_RE = re.compile(r"\b(?:for (?:my|an?|the|our)\s+\w+|exams?|tests?|midterms?|finals?|quiz(?:zes)?|interviews?|"
                        r"class(?:es)?|courses?|homework|assignments?|job|work|project|because|so (?:that|i)|"
                        r"in order to|leetcode|bootcamp|certification)\b", re.IGNORECASE)
PURPOSE_OPTIONS = ("a class or exam", "job interviews", "a project", "general understanding")
#Actions a learning request can have: none ("I don't understand X"), or explaining / answering
LEARNING_CLASSES = frozenset({"explain", QUESTION, UNCLEAR})

"""
* @brief Finds a learning request about a broad field that doesn't say which part or what for ("I don't understand
*        data structures and algorithms", "Explain machine learning"): what to explain, and how, depends on both.
* @post
* 1. Only a request to understand, learn or have something explained counts (CONFUSION_RE, LEARNING_RE) whose
*    tasks are all explaining or answering, or that has none: "Write a function, I'm learning programming" is a task.
* 2. The field is the first BROAD_FIELDS name (or alias: "dsa", "ml"). It's narrowed, and nothing is asked about which
*    part, when the prompt names one of its parts, uses a narrowing word ("especially", "such as", ":"), has a number,
*    or has material attached.
* 3. With no purpose word (PURPOSE_RE: an exam, interviews, a project...) it also asks what it's for, with
*    PURPOSE_OPTIONS.
* 4. Both are missing slots (SLOT_POINTS), so one broad field with neither is "vague" and gets asked about.
"""
def findBroadField(prose: str, intent, attached: bool) -> list[VagueSignal]:
    confused = CONFUSION_RE.search(prose)
    if not (confused or LEARNING_RE.search(prose)):
        return []
    if any(action.actionClass not in LEARNING_CLASSES for action in intent.actions):
        return []
    match = BROAD_FIELD_RE.search(prose)
    if match is None:
        return []
    field = FIELD_ALIASES.get(match.group(1).lower(), match.group(1).lower())
    parts = BROAD_FIELDS[field]
    signals = []
    rest = (prose[:match.start()] + " " + prose[match.end():]).lower()
    narrowed = (attached or NUMBER_RE.search(prose) or NARROWING_RE.search(rest)
                or any(re.search(r"\b" + re.escape(word) + r"\b", rest)
                       for part in parts for word in re.split(r"\s+and\s+|\s+", part.lower()) if len(word) > 3))
    if not narrowed:
        ask = "is giving you trouble" if confused else "should I focus on"
        signals.append(VagueSignal("missing slot", f"which {field} topic", SLOT_POINTS,
                                   f"Which part of {field} {ask}: " + offer(parts)))
    if not PURPOSE_RE.search(prose):
        signals.append(VagueSignal("missing slot", "what for", SLOT_POINTS,
                                   "What do you need it for: " + ", ".join(PURPOSE_OPTIONS[:-1])
                                   + f", or {PURPOSE_OPTIONS[-1]}?"))
    return signals

"""
* @brief Finds "this", "it", "the file", "my essay" when there's nothing for them to point to.
* @post
* 1. Nothing is reported if the prompt has attached input (code, a URL, a file name, quoted or pasted text).
* 2. A referring pronoun ("fix this", "make it better") counts when no noun comes before it in the prompt.
*    "it" as the subject of "be" ("it's important that...") doesn't count.
* 3. A material noun (INPUT_NOUNS) with "this/the/my...", or any noun with "these/those", counts when it wasn't mentioned earlier and
*    isn't named ("the README file", "auth.py"). Something the prompt asks to create ("write my bio") doesn't count.
"""
def findEmptyReferences(doc, intent, attached: bool) -> list[VagueSignal]:
    if attached:
        return []
    created = {action.objectHead for action in intent.actions if action.actionClass == "generate"}
    earlierNouns: set[str] = set()
    signals = []
    for token in doc:
        lemma = token.lemma_.lower()
        if token.pos_ in ("NOUN", "PROPN"):
            determiner = next((child for child in token.children if child.dep_ in ("det", "poss")
                               and child.lower_ in REFERRING_DETERMINERS), None)
            #"the README file", "the orders table", "auth.py": a qualifier says which one
            named = any(child.pos_ == "PROPN" or child.dep_ == "compound" or FILE_RE.search(child.text) for child in token.children)
            pointsAtInput = determiner is not None and (lemma in INPUT_NOUNS or determiner.lower_ in PLURAL_POINTERS)
            #"for the website", "to the team" say where the result goes, not what to work on
            destination = token.dep_ == "pobj" and token.head.lower_ in ("for", "to")
            if (pointsAtInput and not destination and lemma not in earlierNouns
                    and lemma not in created and not named and token.pos_ == "NOUN"):
                signals.append(VagueSignal("empty reference", f"{determiner.text} {token.text}", REFERENCE_POINTS,
                                           f'Which {token.text}? Paste it or name it.'))
            earlierNouns.add(lemma)
        elif (token.pos_ == "PRON" and token.lower_ in REFERRING_PRONOUNS and token.tag_ != "WDT"
              and not earlierNouns and not (token.lower_ == "it" and token.head.lemma_ == "be")
              and token.dep_ != "expl"):
            signals.append(VagueSignal("empty reference", token.text, REFERENCE_POINTS,
                                       f'What does "{token.text}" refer to? Paste it or name it.'))
    return signals

"""
* @brief Tells whether a judgement word is small talk ("Good morning", "I hope your day is going great",
*        "Thanks, that's perfect!") rather than a standard for the answer.
* @post
* 1. A greeting noun after it ("good morning", "good luck", "great question") makes it small talk; a day or week
*    only when wished ("have a great day", not "plan a great day").
* 2. So does sitting under "hope", "wish", "thank" or "appreciate".
* 3. So does a reaction to what's there: "that / this / everything" + "is / looks / sounds" + the word, unless
*    the verb says what should be ("this should be better").
"""
def isSmallTalk(token) -> bool:
    head = token.head
    if token.dep_ == "amod" and (head.lemma_.lower() in GREETING_NOUNS
                                 or (head.lemma_.lower() in WISHED_NOUNS and head.head.lemma_.lower() in WISH_VERBS)):
        return True
    if any(ancestor.lemma_.lower() in SMALL_TALK_VERBS for ancestor in token.ancestors):
        return True
    return (head.lemma_.lower() in REACTION_VERBS
            and any(child.dep_ == "nsubj" and child.lower_ in REACTION_SUBJECTS for child in head.children)
            and not any(child.dep_ == "aux" and child.lemma_.lower() in ("should", "must", "need") for child in head.children))

#Judgement words with no standard in the next CRITERION_WINDOW words
def findJudgementWords(doc) -> list[VagueSignal]:
    signals = []
    for token in doc:
        if token.lower_ not in JUDGEMENT_WORDS or token.pos_ not in ("ADJ", "ADV"):
            continue
        #"It would be amazing if..." is politeness about the request, not a standard for the answer
        if token.head.lemma_ == "be" and any(child.lower_ == "it" for child in token.head.children):
            continue
        if isSmallTalk(token):
            continue
        after = token.doc[token.i + 1:min(token.i + 1 + CRITERION_WINDOW, token.sent.end)].text
        if CRITERION_AFTER_RE.search(after):
            continue
        signals.append(VagueSignal("judgement word", token.text, WORD_POINTS, f'What would "{token.text}" look like when it\'s done?'))
    for match in JUDGEMENT_PHRASE_RE.finditer(doc.text):
        signals.append(VagueSignal("judgement word", match.group(0), WORD_POINTS, f'What does "{match.group(0)}" mean here?'))
    return signals

"""
* @brief Finds amounts with no number in their sentence ("a few", "short", "etc.").
* @post
* 1. A sentence with a number is skipped: "a short 300-word story" says how short.
* 2. Length words ("quick", "short", "nothing too long or detailed") are one wish about length,
*    however many times it's repeated, so they make one signal together.
* 3. "etc." / "and so on" ask what else the list includes.
"""
def findFuzzyAmounts(prose: str) -> list[VagueSignal]:
    signals = []
    lengthWords: list[str] = []
    for sentence in splitSentences(prose):
        if NUMBER_RE.search(sentence):
            continue
        for match in FUZZY_RE.finditer(sentence):
            phrase = match.group(0)
            if phrase.lower() in FUZZY_LENGTH_WORDS:
                lengthWords.append(phrase)
                continue
            question = (f'What else does "{phrase}" include? List everything you want.' if phrase.lower() in FUZZY_LIST_ENDINGS
                        else f'How much is "{phrase}"? Give a number if it matters.')
            signals.append(VagueSignal("fuzzy amount", phrase, WORD_POINTS, question))
    if lengthWords:
        signals.append(VagueSignal("fuzzy amount", ", ".join(dict.fromkeys(lengthWords)), WORD_POINTS,
                                   "How long should it be? Give a number of words or sentences if it matters."))
    return signals

"""
* @brief Finds request verbs with more than one reasonable reading ("test it": write tests, or run it?).
* @post
* 1. Only verbs in a request position count (the main verb, or one joined to it): in "a function that
*    checks passwords", "checks" describes the function, it isn't something to do.
* 2. A command word the small model tags as a noun or adjective ("Clean the data") counts if it has an object.
* 3. "check" and "clean" ask about what they act on (AMBIGUOUS_BY_DOMAIN): its object first, then its sentence.
"""
def findAmbiguousWords(doc) -> list[VagueSignal]:
    signals = []
    for token in doc:
        lemma = token.lemma_.lower()
        if lemma not in AMBIGUOUS_VERBS or token.dep_ not in REQUEST_DEPS:
            continue
        #"look at it" has two readings, "make it look professional" has one
        if lemma == "look" and not any(child.lower_ in ("at", "over", "into", "through") for child in token.children):
            continue
        #"clean up my code" is a transform, whose direction question already asks this (directionQuestion)
        if lemma == "clean" and any(child.dep_ == "prt" and child.lower_ == "up" for child in token.children):
            continue
        objects = [child for child in token.children if child.dep_ == "dobj"]
        if token.pos_ == "VERB" or objects:
            byDomain = AMBIGUOUS_BY_DOMAIN.get(lemma, {})
            domain = domainOf(" ".join(child.text for child in objects), token.sent.text)
            question = byDomain.get(domain, byDomain.get(None, AMBIGUOUS_VERBS[lemma]))
            signals.append(VagueSignal("ambiguous word", token.text, WORD_POINTS, question))
    return signals

#Tasks joined by "or", and phrases that leave the scope to the model ("anything else you think is relevant")
def findOpenScope(prose: str, intent) -> list[VagueSignal]:
    signals = []
    if intent.hasAlternatives:
        verbs = " or ".join(dict.fromkeys(action.verb for action in intent.actions))
        signals.append(VagueSignal("open scope", verbs, WORD_POINTS, f"Do you want all of these, or only one: {verbs}?"))
    for match in OPEN_SCOPE_RE.finditer(prose):
        signals.append(VagueSignal("open scope", match.group(0), WORD_POINTS, f'What exactly should "{match.group(0)}" cover?'))
    return signals

"""
* @brief Finds sentences that make a request optional ("Maybe add tests.", "If possible, use TypeScript.").
* @post
* 1. A hedge word counts when it modifies the request verb itself, not a wrapper:
*    "Maybe add tests" is an option, "I was wondering if you could maybe help me" is just politeness.
* 2. Phrases like "if possible", "feel free to", "optionally" always count.
* 3. Returns each such sentence once, in order. Without the spaCy model, only the phrases are found.
* 4. Cached by text (one run asks about the same few texts many times, mostly through auditor.maskProtected);
*    each call gets its own list.
"""
def findOptionalMarkers(prompt: str) -> list[str]:
    return list(optionalMarkers(prompt))

@lru_cache(maxsize=1024)
def optionalMarkers(prompt: str) -> tuple[str, ...]:
    prose = proseOf(prompt)
    sentences = [sentence for sentence in splitSentences(prose) if HEDGE_PHRASE_RE.search(sentence)]
    nlp = loadNlp()
    if nlp is not None:
        for token in parse(prose):
            head = token.head
            if (token.lower_ in HEDGE_WORDS and head.pos_ == "VERB" and head.lemma_.lower() not in WRAPPER_VERBS
                    and not any(child.lower_ == "you" and child.dep_ == "nsubj" for child in head.children)):
                sentences.append(token.sent.text.strip())
    return tuple(sorted(dict.fromkeys(sentences), key=prose.find))

"""
* @brief Scores how vague a prompt is and says which words made it so.
* @post
* 1. Missing slots and empty references score SLOT_POINTS / REFERENCE_POINTS each; judgement words,
*    fuzzy amounts, ambiguous words and open scope score WORD_POINTS each.
* 2. Optional parts ("maybe add tests") are listed with 0 points, so they're protected, not "fixed".
* 3. Each scored signal has a clarifying question; the report keeps the MAX_QUESTIONS most important,
*    without repeats, so the extension can ask instead of letting the Optimizer guess. Among equal points the
*    material comes first ("What does 'it' refer to?"), and a judgement word quoted by a missing slot's question
*    ('What should "cleaner" mean...') isn't asked about again (it still scores).
* 4. level is "vague" from VAGUE_SCORE, "somewhat vague" from SOMEWHAT_VAGUE_SCORE, else "clear".
* 5. Non-English prompts and a missing spaCy model give an empty report: the checks can't read them.
* 6. With hasAttachments (the person attached files alongside the prompt), "fix this" / "the file" count as
*    having material to point to, the same as pasted text, so neither is asked about.
"""
#Where a question goes among those worth the same points: the material, then a subject's topic, then the rest
def questionTier(signal: VagueSignal) -> int:
    if signal.kind == "empty reference" or signal.phrase == "what to fix":
        return 0
    if signal.kind == "missing slot" and signal.phrase.startswith("which ") and signal.phrase.endswith(" topic"):
        return 1
    #What a learning request is for decides how it's explained, so it comes before the language to show code in
    if signal.phrase == "what for":
        return 2
    return 3

def findVagueness(prompt: str, hasAttachments: bool = False) -> VaguenessReport:
    nlp = loadNlp()
    prose = proseOf(prompt)
    #Tasks are read from the instructions alone: pasted text after "Proofread this:" would merge into their sentence
    intent = detectIntent(prose)
    if nlp is None or intent is None or not intent.isEnglish or not prompt.strip():
        return VaguenessReport()

    doc = parse(prose)
    attached = hasAttachments or hasAttachedInput(prompt)
    optionalParts = findOptionalMarkers(prompt)
    signals = (findMissingSlots(prompt, intent, attached) + findMissingTopic(doc, prose, attached)
               + findBroadField(prose, intent, attached)
               + findEmptyReferences(doc, intent, attached)
               + findJudgementWords(doc) + findFuzzyAmounts(prose) + findAmbiguousWords(doc) + findOpenScope(prose, intent))
    #"Fix this." is one gap, not two: the empty "this" already asks what to fix
    if any(signal.kind == "empty reference" for signal in signals):
        signals = [signal for signal in signals if signal.phrase != "what to fix"]
    signals = list(dict.fromkeys(signals)) #the same phrase found twice counts once
    signals += [VagueSignal("optional", shorten(sentence), OPTION_POINTS) for sentence in optionalParts]

    score = sum(signal.points for signal in signals)
    #Material first: nothing else can be answered about "it" until the person says what "it" is. Then a broad
    #subject's topic ("Help me with math": which part of math?), which frames what to do with it
    ranked = sorted((signal for signal in signals if signal.points),
                    key=lambda signal: (-signal.points, questionTier(signal)))
    #A direction question that quotes "cleaner" already asks what "cleaner" means: one question, not two
    slotQuestions = " ".join(signal.question for signal in ranked if signal.kind == "missing slot")
    ranked = [signal for signal in ranked
              if not (signal.kind == "judgement word" and f'"{signal.phrase}"' in slotQuestions)]
    questions = list(dict.fromkeys(signal.question for signal in ranked))[:MAX_QUESTIONS]
    level = "vague" if score >= VAGUE_SCORE else "somewhat vague" if score >= SOMEWHAT_VAGUE_SCORE else "clear"
    return VaguenessReport(signals, score, level, questions, optionalParts)

"""
* @brief Checks that a rewrite kept every optional request optional. Runs locally, no API call.
* @post
* 1. For each optional sentence of the original, the rewrite sentence that shares most of its
*    content words must still contain something that keeps it optional ("maybe", "if possible", "can"...).
* 2. A rewrite that drops the optional request entirely is reported too.
* 3. Returns readable reasons, written to be passed back to the Optimizer like findBrokenLocks.
"""
def findDroppedOptions(original: str, rewrite: str) -> list[str]:
    if original.strip() == rewrite.strip():
        return []
    rewriteSentences = [(sentence, contentWords(sentence)) for sentence in splitSentences(proseOf(rewrite))]
    reasons = []
    for sentence in findOptionalMarkers(original):
        words = contentWords(HEDGE_PHRASE_RE.sub(" ", sentence)) - HEDGE_WORDS
        if not words:
            continue
        best = max(rewriteSentences, key=lambda pair: len(words & pair[1]), default=None)
        if best is None or len(words & best[1]) / len(words) < 0.5:
            reasons.append(f'optional request dropped: "{shorten(sentence)}"')
        elif not KEEPS_OPTION_RE.search(best[0]):
            reasons.append(f'optional request made required (keep the "maybe" / "if possible"): "{shorten(sentence)}"')
    return reasons


if __name__ == "__main__":
    samples = [
        "Make it better.",
        "Fix this.",
        "Could you write a function that checks passwords?",
        "Write a short blog post about remote work. Maybe add a few statistics.",
        "Improve my essay and make it more professional.",
        "Compare React and Vue.",
        "Can you help me with my essay?",
        "Write a 300-word cover letter for a junior data analyst job, professional but warm.",
        "Fix this:\n```python\ndef add(a, b): return a - b\n```\nIt returns -1 for add(1, 2) instead of 3.",
        "Clean the data and test it. Add anything else you think is relevant.",
    ]
    for sample in samples:
        report = findVagueness(sample)
        print(f"{sample[:70]!r}\n  score={report.score} level={report.level}")
        for signal in report.signals:
            print(f"    [{signal.points}] {signal.kind}: {signal.phrase!r}")
        for question in report.questions:
            print(f"    ? {question}")
        print()
