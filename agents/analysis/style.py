from dataclasses import dataclass, field
from agents.analysis.intent import looksEnglish, WANT_VERBS
from agents.analysis.vagueness import proseOf
from agents.text.nlp import loadNlp
from agents.text.patterns import CODE_BLOCK_RE

#Words asking for brevity and for thoroughness. They're read as one length requirement ("It shouldn't be
#long." asks for the same as "Keep it short."), which auditor.findRepeatedRequirements uses to catch a length asked twice
BREVITY_WORDS = frozenset({"short", "brief", "briefly", "quick", "quickly", "concise", "concisely"})
THOROUGH_WORDS = frozenset({"long", "detailed", "lengthy", "thorough", "comprehensive"})

#What the prompt asks the answer to be like, as (family, group, words). A rewrite may merge the words of one
#group ("polished and businesslike" -> "professional"), but has to keep every group: "friendly but professional"
#asks for two tones, not one tone said twice. Words are matched as written or by lemma ("kids" -> "kid")
STYLE_GROUPS = [
    ("tone", "professional", {"professional", "professionally", "polished", "businesslike", "formal", "formally"}),
    #"a really friendly and super encouraging tutor" -> "an encouraging tutor" is a faithful rewrite
    #(hlg-sys-tutor-padded in evals/sources/hand-long.jsonl)
    ("tone", "friendly", {"friendly", "warm", "warmly", "welcoming", "approachable", "encouraging", "positive",
                          "supportive", "upbeat", "motivating"}),
    ("tone", "casual", {"casual", "casually", "informal", "conversational", "relaxed"}),
    ("tone", "playful", {"playful", "fun", "lighthearted", "humorous", "funny", "witty"}),
    ("tone", "polite", {"polite", "politely", "respectful", "respectfully", "courteous"}),
    ("tone", "empathetic", {"empathetic", "compassionate", "gentle", "sympathetic"}),
    ("tone", "neutral", {"neutral", "objective", "unbiased"}),
    ("tone", "serious", {"serious", "seriously"}),
    ("tone", "persuasive", {"persuasive", "convincing"}),
    ("wording", "plain", {"plain", "simple", "simply", "clear", "easy", "understandable", "straightforward",
                          "accessible", "non-technical", "jargon"}),
    #One group for both sides, since "It shouldn't be long." asks for the same thing as "Keep it short."
    ("length", "short", BREVITY_WORDS | THOROUGH_WORDS),
    ("format", "bullets", {"bullet", "bullets", "bulleted"}),
    ("format", "numbered", {"numbered"}),
    ("format", "table", {"table", "tables"}),
    ("format", "json", {"json"}),
    ("format", "csv", {"csv"}),
    ("format", "yaml", {"yaml"}),
    ("format", "markdown", {"markdown"}),
    ("format", "headings", {"heading", "headings", "subheading", "subheadings", "header", "headers"}),
    ("format", "paragraphs", {"paragraph", "paragraphs"}),
    ("audience", "kids", {"kid", "kids", "child", "children", "toddler", "toddlers"}),
    ("audience", "teens", {"teen", "teens", "teenager", "teenagers", "adolescent", "adolescents"}),
    ("audience", "students", {"student", "students", "learner", "learners", "pupil", "pupils"}),
    ("audience", "beginners", {"beginner", "beginners", "novice", "novices", "newcomer", "newcomers", "newbie",
                               "newbies"}),
    ("audience", "parents", {"parent", "parents", "family", "families", "mom", "moms", "dad", "dads"}),
    ("audience", "experts", {"expert", "experts", "specialist", "specialists"}),
    ("audience", "developers", {"developer", "developers", "engineer", "engineers", "programmer", "programmers",
                                "coder", "coders"}),
    ("audience", "managers", {"manager", "managers", "boss", "executive", "executives", "leadership", "stakeholder",
                              "stakeholders"}),
    ("audience", "customers", {"customer", "customers", "client", "clients"}),
    ("audience", "staff", {"staff", "employee", "employees", "colleague", "colleagues", "coworker", "coworkers",
                           "team"}),
    ("audience", "seniors", {"senior", "seniors", "elderly", "retiree", "retirees"}),
    ("audience", "laypeople", {"layperson", "laypeople", "layman", "laymen"}),
]
GROUP_OF = {word: (family, name) for family, name, words in STYLE_GROUPS for word in words}
#Words that ask for the opposite of their group: "Avoid jargon" asks for plain wording, "It shouldn't be long" for short
INVERTED_WORDS = THOROUGH_WORDS | {"jargon"}
FAMILY_ORDER = ("tone", "wording", "length", "format", "audience")
#Families whose words describe the answer ("short", "warmly"), judged by describesAnswer
DESCRIBING_FAMILIES = frozenset({"tone", "wording", "length"})

#Subjects that make a sentence about the answer: "The tone should be warm.", "Your answer must be short."
#Also the nouns a describing word is about the answer on, wherever they are ("in a friendly tone", "in plain English")
OUTPUT_NOUNS = frozenset({"tone", "voice", "style", "audience", "reader", "readership", "answer", "response", "reply",
                          "output", "language", "english", "wording", "word", "term", "sentence", "step", "list",
                          "length", "format", "writing", "copy", "result", "explanation", "summary"})
#Verbs that describe how something comes across ("It should sound polished.")
SENSE_VERBS = frozenset({"sound", "read", "feel", "look", "seem", "stay", "remain", "come"})
#How the request's verb hands it on: "Make sure it SOUNDS polished", "remember to always BE professional"
REQUEST_CHAIN_DEPS = frozenset({"xcomp", "ccomp", "conj", "acomp", "advcl"})
#"shorter", "longest": comparatives and superlatives (see describesAnswer)
COMPARATIVE_TAGS = frozenset({"JJR", "JJS", "RBR", "RBS"})
#Nouns that are the person's message or a stretch of time, not the answer: "Quick question:", "a long week"
NOT_ANSWER_NOUNS = frozenset({"question", "request", "note", "favor", "thing", "week", "day", "time", "while"})
#A format word counts when one of these comes shortly before it ("Use bullet points", "Format it as a table",
#"The output should be JSON"), not when it's the person's own material ("Turn these bullet points into an email")
FORMAT_LEADS = frozenset({"as", "in", "into", "use", "using", "with", "return", "output", "format", "be"})
#"this table", "my headings": the person's own material, even after a format lead ("Help me with this table")
MATERIAL_DETERMINERS = frozenset({"this", "these", "that", "those", "my", "our", "your"})
FORMAT_WINDOW = 4 #words before a format word that are searched for a lead
#Who reads it: "for beginners", "to a beginner", "aimed at parents"
READER_PREPOSITIONS = frozenset({"for", "to", "at", "toward", "towards"})
READER_SUBJECTS = frozenset({"audience", "reader", "readership"})
#spaCy splits "don't" into "do" + "n't" and "cannot" into "can" + "not"
NEGATION_TOKENS = frozenset({"not", "n't", "never", "no", "without", "avoid", "nothing", "nor"})
NEGATION_WINDOW = 4 #words before a style word (or the first word of its list) that are searched for a negation

@dataclass(frozen=True)
class StyleRequirement:
    family: str #"tone", "wording", "length", "format" or "audience"
    group: str #a group name from STYLE_GROUPS; any word of the group keeps the requirement
    negated: bool #True for "not casual": the rewrite has to keep the "not". For length, True means "not short"
    words: tuple[str, ...] #the prompt's own words for it, with their "not" ("short", "not long")
    sentences: int #how many sentences ask for it; more than one is a repeat the rewrite can say once
    #The text of those sentences (as vagueness.proseOf reads the prompt), so the Auditor can say where a repeat is.
    #Left out of equality, so a requirement compares by what it asks for
    sentenceTexts: tuple[str, ...] = field(default=(), compare=False)

#The first word of a list: "polished and businesslike" -> "polished", so every word of the list is judged by its place
def firstConjunct(token):
    while token.dep_ == "conj" and token.head != token:
        token = token.head
    return token

def groupOf(token) -> tuple[str, str] | None:
    return GROUP_OF.get(token.lower_) or GROUP_OF.get(token.lemma_.lower())

#True when a negation comes shortly before the word, or before the first word of its list ("not too long or detailed")
def isNegated(token) -> bool:
    anchor = firstConjunct(token)
    start = max(anchor.i - NEGATION_WINDOW, anchor.sent.start)
    return any(word.lower_ in NEGATION_TOKENS for word in anchor.doc[start:anchor.i])

#True when the word asks for its group, False when it asks for the opposite
#("not long" is short, "avoid jargon" is plain)
def asksFor(token, negated: bool) -> bool:
    inverted = token.lower_ in INVERTED_WORDS or token.lemma_.lower() in INVERTED_WORDS
    return negated == inverted

"""
* @brief Tells whether a sentence says something about the answer, rather than about the person or their material.
* @post
* 1. Instructions with no subject count ("Keep it short.", "Use bullet points.", "Don't be too casual.").
* 2. So do sentences about "you" ("You are a friendly tutor.", "Could you write a short summary?") and
*    about the answer itself ("The tone should be warm.", "Our brand voice is playful.").
* 3. "It" counts only with a modal, a verb like "sound", or "for" ("It should be clear.", "It should sound polished.",
*    "It's for parents."), so "It's been a really long week." and "It's too long." (the person's draft) don't.
* 4. "I need / want / would like ..." counts, since it states the request ("I need a short bio.").
* 5. Anything else is the person talking about themselves ("My kids are driving me crazy.") and doesn't count.
"""
def isAboutAnswer(sentence) -> bool:
    return isAnswerClause(sentence.root)

#The request's own verb: the sentence's root or a verb it hands the request to, not a verb inside a modifier
#("a packing list for STAYING warm", "the fastest way to LEARN conversational Spanish")
def isRequestVerb(verb) -> bool:
    while verb.dep_ in REQUEST_CHAIN_DEPS and verb.head != verb:
        verb = verb.head
    return verb.dep_ == "ROOT"

#isAboutAnswer for the clause of one verb, so "That would be so fun, thank you!" is judged by "That", not by "thank"
def isAnswerClause(verb) -> bool:
    subjects = [child for child in verb.children if child.dep_ in ("nsubj", "nsubjpass", "expl")]
    if not subjects:
        return True
    subject = subjects[0].lower_
    if subject == "you" or subjects[0].lemma_.lower() in OUTPUT_NOUNS:
        return True
    if subject == "it":
        return (any(child.tag_ == "MD" for child in verb.children) or verb.lemma_.lower() in SENSE_VERBS
                or any(child.dep_ == "prep" and child.lower_ == "for" for child in verb.children))
    return subject in ("i", "we") and verb.lemma_.lower() in WANT_VERBS

"""
* @brief Tells whether a describing word (tone, wording, length) is about the answer.
* @post
* 1. A complement of the request's verb counts: "Keep it short", "It should sound polished", "Don't be too casual".
*    Its clause has to be about the answer too (isAnswerClause): "That would be so fun" is the person's reaction.
*    A verb inside a modifier isn't the request's ("a packing list for staying warm").
* 2. So does a word on the request's own verb ("Summarize it briefly").
* 3. Comparatives don't count: "no shorter than 32 characters" is an exact limit (its number is locked), and
*    "make it shorter" is a direction the task already carries.
* 4. A word on a noun counts when the noun is the answer: one of OUTPUT_NOUNS ("in a friendly tone"), or what the
*    request's verb makes ("Write a short summary", "You are a friendly tutor"). Not inside "of", "with"...
*    ("a summary of my long email", "Reject it with a clear error message"), and not on the person's own message
*    ("Quick question:"). A word after its noun describes the whole request ("a cover letter for a data analyst
*    job, professional but warm"), whatever the small model attaches it to.
* 5. "jargon" counts wherever it is, since its "avoid" / "no" is what says how to word the answer.
* 6. Words in a list ("polished and businesslike") are judged by the first word of the list. Nouns like
*    "policy brief" or "for fun" are none of the above, so they don't count.
"""
def describesAnswer(token) -> bool:
    if token.lemma_.lower() == "jargon":
        return True
    if token.tag_ in COMPARATIVE_TAGS:
        return False
    anchor = firstConjunct(token)
    if anchor.lower_ == "clear" and anchor.i + 1 < len(anchor.doc) and anchor.doc[anchor.i + 1].lower_ == "that":
        return False #"Make it clear that refunds take 5 days" is about the content, not the wording
    if anchor.dep_ in ("acomp", "oprd", "xcomp", "ccomp"):
        return isRequestVerb(anchor.head) and isAnswerClause(anchor.head)
    if anchor.dep_ == "advmod":
        return anchor.head.pos_ in ("VERB", "AUX") and isRequestVerb(anchor.head)
    if anchor.dep_ == "amod":
        noun = anchor.head
        if noun.lemma_.lower() in NOT_ANSWER_NOUNS:
            return False
        if noun.lemma_.lower() in OUTPUT_NOUNS or anchor.i > noun.i or noun.dep_ == "ROOT":
            return True
        noun = firstConjunct(noun) #"a short intro and a detailed CONCLUSION" is judged by "intro"
        return noun.dep_ in ("dobj", "attr", "oprd", "nsubj", "appos") and isRequestVerb(noun.head)
    return False

#"Use bullet points", "Format it as a table", "The output should be JSON";
#not "these bullet points" or "our orders table"
def isAnswerFormat(token) -> bool:
    start = max(token.i - FORMAT_WINDOW, token.sent.start)
    before = token.doc[start:token.i]
    if any(word.lower_ in MATERIAL_DETERMINERS for word in before):
        return False
    return token.lower_ in ("bulleted", "numbered") or any(word.lemma_.lower() in FORMAT_LEADS for word in before)

#"for beginners", "to a beginner", "parents of young kids", "The audience is families with young kids."
def isReader(token) -> bool:
    current = firstConjunct(token)
    #"parents of kids", "families with young kids": the second noun is read through the first
    if (current.dep_ == "pobj" and current.head.lower_ in ("of", "with")
            and groupOf(current.head.head) and groupOf(current.head.head)[0] == "audience"):
        current = firstConjunct(current.head.head)
    if current.dep_ == "pobj" and current.head.lower_ in READER_PREPOSITIONS:
        return True
    root = current.sent.root
    return (current.dep_ == "attr" and current.head == root
            and any(child.dep_ == "nsubj" and child.lemma_.lower() in READER_SUBJECTS for child in root.children))

def isStyleWord(token, family: str) -> bool:
    if family in DESCRIBING_FAMILIES:
        return describesAnswer(token)
    if family == "format":
        return isAnswerFormat(token)
    return isReader(token)

"""
* @brief Finds what the prompt asks the answer to be like: its tone, wording, length, format and audience.
* @post
* 1. Code, URLs, quoted and pasted text are left out (vagueness.proseOf): they're the person's material.
* 2. Only sentences about the answer are read (isAboutAnswer), and in them only words that describe the answer:
*    "It's been a really long week." and "Quick question:" ask for nothing.
* 3. Words of one group become one requirement, with how many sentences asked for it, so a repeat
*    ("Keep it short. It shouldn't be long.") shows up as one requirement asked twice.
* 4. A negated word keeps its "not" ("Don't be too casual" -> not casual). For length, "not long" is short.
* 5. Returned in FAMILY_ORDER, then in the order they appear. Empty for a non-English prompt or without spaCy.
"""
def findStyle(prompt: str) -> list[StyleRequirement]:
    nlp = loadNlp()
    if nlp is None or not prompt.strip():
        return []
    doc = nlp(proseOf(prompt))
    if not looksEnglish(doc):
        return []

    found: dict[tuple[str, bool], tuple[str, list[str], dict[int, str]]] = {}
    for sentence in doc.sents:
        if not isAboutAnswer(sentence):
            continue
        for token in sentence:
            match = groupOf(token)
            if not match or not isStyleWord(token, match[0]):
                continue
            family, group = match
            negated = isNegated(token)
            key = (group, not asksFor(token, negated))
            word = f"{'no' if token.pos_ in ('NOUN', 'PROPN') else 'not'} {token.lower_}" if negated else token.lower_
            _, words, sentences = found.setdefault(key, (family, [], {}))
            if word not in words:
                words.append(word)
            sentences[sentence.start] = sentence.text.strip()

    requirements = [StyleRequirement(family, group, negated, tuple(words), len(sentences), tuple(sentences.values()))
                    for (group, negated), (family, words, sentences) in found.items()]
    return sorted(requirements, key=lambda requirement: FAMILY_ORDER.index(requirement.family))

#"professional / polished / businesslike (asked 2 times, once is enough)"
def describeRequirement(requirement: StyleRequirement) -> str:
    repeat = f" (asked {requirement.sentences} times, once is enough)" if requirement.sentences > 1 else ""
    return " / ".join(requirement.words) + repeat

"""
* @brief Describes the prompt's style requirements as "must preserve" lines for the Optimizer, one per family.
* @post
* 1. Each line names the family and the prompt's own words: "tone: professional / polished (asked 2 times,
*    once is enough); not casual". Words joined by "/" are one requirement, so one of them is enough.
* 2. A requirement asked in more than one sentence says so, which tells the Optimizer the repeat can go.
"""
def describeStyle(prompt: str) -> list[str]:
    byFamily: dict[str, list[str]] = {}
    for requirement in findStyle(prompt):
        byFamily.setdefault(requirement.family, []).append(describeRequirement(requirement))
    return [f"{family}: {'; '.join(parts)}" for family, parts in byFamily.items()]

#Every (group, negated) the text asks for anywhere. Read leniently: no sentence or position rules, and only code is
#left out (proseOf would drop "Tone: polished, not casual." as a pasted list), so a terse rewrite still counts
def styleIn(text: str) -> set[tuple[str, bool]]:
    nlp = loadNlp()
    found = set()
    for token in nlp(CODE_BLOCK_RE.sub("\n", text.replace("’", "'"))):
        match = groupOf(token)
        if match:
            found.add((match[1], not asksFor(token, isNegated(token))))
    return found

"""
* @brief Checks that a rewrite kept every style requirement of the original. Runs locally, no API call.
* @post
* 1. The original's requirements come from findStyle; the rewrite is read leniently (any word of the group,
*    anywhere), so merging "polished and businesslike" into "professional" or writing "Tone: warm." passes.
* 2. A requirement with no word of its group in the rewrite is reported as dropped.
* 3. One whose words are there with the opposite meaning ("not casual" -> "casual", "short" -> "detailed")
*    is reported as flipped, unless the original asks for that opposite too ("a short intro and a detailed
*    conclusion"), where the opposite is the other requirement and this one was dropped.
* 4. Returns readable reasons, written to be passed back to the Optimizer like findBrokenLocks.
"""
def findDroppedStyle(original: str, rewrite: str) -> list[str]:
    if original.strip() == rewrite.strip():
        return []
    requirements = findStyle(original)
    if not requirements:
        return []
    asked = {(requirement.group, requirement.negated) for requirement in requirements}
    kept = styleIn(rewrite)
    reasons = []
    for requirement in requirements:
        if (requirement.group, requirement.negated) in kept:
            continue
        words = " / ".join(requirement.words)
        opposite = (requirement.group, not requirement.negated)
        if opposite in kept and opposite not in asked:
            reasons.append(f'{requirement.family} flipped to the opposite: "{words}"')
        else:
            reasons.append(f'{requirement.family} dropped: "{words}" (one of these words is enough)')
    return reasons


if __name__ == "__main__":
    samples = [
        "Write a cover letter for a marketing role. Keep the tone professional. Make sure it sounds polished and "
        "businesslike. Don't be too casual.",
        "Write a radio ad for a diner. The audience is families with young kids. It's for parents with small children.",
        "It's been a really long week, haha. Write a one-page policy brief on reducing food waste.",
        "Explain TCP to a beginner. Keep it short. It shouldn't be long. Use bullet points.",
    ]
    for sample in samples:
        print(sample[:80])
        for line in describeStyle(sample):
            print("   ", line)
