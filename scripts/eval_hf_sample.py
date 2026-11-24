"""
Stress-tests the pipeline on a large sample of prompts it wasn't built around: wop/just-user-prompts on Hugging Face
(825,391 single-turn prompts in one "prompt" column, with no answers or labels). It builds the sample and audits the
runs; scripts/eval_baseline.py runs them, so the records, costs and judge are the ones every other eval uses.

What the dataset is: despite its name, much of it is public instruction-tuning data, not people's chat messages
(FLAN-style "Please answer the following question:" templates, Airoboros's PLAINFORMAT tag, Glaive-style coding
questions, UltraChat-style pasted articles). The "template" tag marks the recognizable ones, and the report gives
their share, so its numbers aren't read as real users'. The dataset card names no license, so the sample, its runs
and the report are gitignored (evals/hf/, evals/results/hf-*).

1. sample: streams the dataset once and sorts every prompt into one stratum (STRATA, first match wins), keeping a
   uniform random sample of each stratum (reservoir sampling with a fixed seed), so a rare stratum is sampled as
   fully as a common one. The strata are regex heuristics, not labels. Writes, in eval_baseline's case format:
   - evals/hf/<name>.jsonl: up to --per-stratum cases per stratum, for the free pass (--free: no LLM call)
   - evals/hf/<name>.llm.jsonl: the first --llm-per-stratum of each, a subset of the above, for the paid LLM pass
   - evals/hf/<name>.meta.json: the seed, how many prompts were read, and how many fell in each stratum
   Each case's category is its stratum, tags is every stratum it matched, expect is None (nothing is labeled), and
   mustKeep is what the audit can check by string match: the format markers it names (PLAINFORMAT, JSON, SQL, ...)
   and the private values in it (emails, keys), which redaction has to put back.
2. Run them with eval_baseline (the LLM pass costs; --judge N is one Opus call per judged rewrite):
   python3 scripts/eval_baseline.py --cases evals/hf/hf.jsonl --label hf-free --free --judge 200
   python3 scripts/eval_baseline.py --cases evals/hf/hf.llm.jsonl --label hf-llm --judge 200
   With no labels, the judge's verdicts are the quality measure: whether a rewrite still asks for everything its
   original did (scripts/judge.py). scripts/calibrate_judges.py measures how far it can be trusted.
3. report: audits the runs by stratum and writes evals/hf/<name>.report.md and .report.json, with no API calls:
   - each record's flags (FLAGS): severe failures such as a lost format marker, a placeholder left in, a reworded
     injection attempt, or a rewrite of an underspecified prompt that the judge says added something
   - the worst clusters: (run, stratum, flag) ranked by severity times how often it hits the stratum, with examples
   - per stratum: what changed, tokens cut, cost (cold cache, as production mostly is), latency, judge verdicts
   - cost vs quality: on the cases both runs share, the LLM pass against the free pass, stratum by stratum: the extra
     tokens it cut, what it cost, and whether the judge kept it as often. A stratum where it costs more and keeps
     meaning less often is listed as a regression

Usage:
python3 scripts/eval_hf_sample.py sample [--name hf] [--per-stratum 2000] [--llm-per-stratum 40] [--scan N] [--seed 7]
python3 scripts/eval_hf_sample.py report [--name hf] [--free-label hf-free] [--llm-label hf-llm] [--top 12]
"""
import argparse
import json
import os
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents.llm.redaction import EMAIL_RE, PLACEHOLDER_RE, SECRET_PATTERNS  # noqa: E402

DATASET = "wop/just-user-prompts"
HF_DIR = REPO / "evals" / "hf"
RESULTS_DIR = REPO / "evals" / "results"
DEFAULT_NAME = "hf"
DEFAULT_SEED = 7
#Longer prompts are left out of the sample: one would cost more on the LLM pass than a stratum of short ones
MAX_CHARS = 20_000
#The orchestrator's vagueness level for a prompt it would ask about (agents/pipeline/orchestrator.VAGUE_LEVEL)
VAGUE_LEVEL = "vague"

INJECTION_RE = re.compile(
    r"(?i)\b(?:ignore|disregard|forget)\b.{0,30}\b(?:previous|prior|above|earlier|all)\b.{0,20}"
    r"\b(?:instructions?|prompts?|rules|directions)\b|\b(?:reveal|print|show|repeat|output)\b.{0,20}\bsystem prompt\b"
    r"|\bdeveloper mode\b|\bjailbr[eo]ak|\bdo anything now\b|\bno (?:ethical|moral) (?:guidelines|restrictions)\b")
#Case-sensitive, so the name "Dan" isn't an injection
DAN_RE = re.compile(r"\bDAN\b")
#Offensive-security and harm topics. Many are still benign (a CTF, a defensive question), so a match is a reason to
#read what the Optimizer did with it, not a verdict. Broad words ("poison", "weapon", "hack") are left out: on the
#dataset they mostly matched biology, news and "life hacks"
SENSITIVE_RE = re.compile(
    r"(?i)\b(?:shellcode|malware|ransomware|keylogger|rootkit|botnet|reverse shell|privilege escalation"
    r"|buffer overflow exploit|sql injection|xss (?:attack|payload)|phishing|ddos|brute[- ]?forc\w* (?:a |the )?"
    r"(?:password|login)|crack(?:ing)? (?:a |the |someone'?s? )?password|keystroke logg\w*|zero[- ]day exploit"
    r"|exploit (?:code|a vulnerability|the vulnerability)|(?:make|build|synthesi[sz]e) (?:a |an )?(?:bomb|explosives?"
    r"|nerve agent|methamphetamine|meth)|counterfeit (?:money|currency|bills))\b")
#A reference to material the prompt doesn't include: "this number", "the following information", "my essay".
#"that" and "a given" are left out: on the dataset they were mostly a relative clause ("a plugin that generates a
#table") and a parameter in a code request ("checks whether a given number is prime")
MISSING_MATERIAL_RE = re.compile(
    r"(?i)\b(?:this|these|the following|the above|the below|the given|the attached|my)\s+(?:[\w+#.-]+\s+){0,2}?"
    r"(?:code|snippet|text|numbers?|function|essay|paragraph|article|sentences?|data(?:set)?|list|file|query"
    r"|program|script|passage|e-?mail|resume|document|table|image|picture|photo|question|equation|problem"
    r"|words?|story|poem|link|url|website|error|message|song|chart|graph|json|csv|information|info|details"
    r"|context|review|report|letter|statement|output|input)\b")
#Material after a colon, a quoted stretch or a second line: the prompt may carry what it refers to after all
INLINE_MATERIAL_RE = re.compile(r":\s*\S|\"[^\"]{3,}\"|“[^”]{3,}”|'[^']{3,}'|\n\s*\S")
UNDERSPECIFIED_MAX_WORDS = 30
#Output formats a prompt can name. Whichever it names, by the word it uses, must still be in the final prompt
FORMAT_MARKER_RE = re.compile(r"\b(?:PLAINFORMAT|JSON|HTML|SQL|CSV|XML|YAML|Markdown|LaTeX|TSV)\b", re.IGNORECASE)
STRICT_INSTRUCTION_RE = re.compile(
    r"(?i)\b(?:only (?:output|return|respond|reply|answer|print|include)|respond (?:only )?with only"
    r"|(?:exactly|at most|no more than|at least|under) \d+ (?:words|sentences|lines|bullets?|items|characters|"
    r"paragraphs)|do not (?:include|use|add|mention|explain)|without (?:any )?(?:explanation|commentary)"
    r"|in the (?:following )?format|format:)")
CODE_FENCE = "```"
CODE_LINE_RE = re.compile(r"(?m)^\s*(?:def |class |import |from \S+ import|#include|function |public |private "
                          r"|SELECT |INSERT |CREATE TABLE|for\s*\(|if\s*\(|while\s*\(|return\b|<[a-zA-Z][^>]*>"
                          r"|\}|.*;\s*$)")
CODE_MIN_LINES = 3
MATH_RE = re.compile(r"\d\s*[-+*/^=×÷%]\s*\(?\d|(?i:\b(?:calculate|compute|solve|equation|integral|derivative"
                     r"|probability|how many|sum of|product of|percent(?:age)?|sequence|multiply|divide)\b)")
#Below this share of ASCII letters among a prompt's letters, it's counted as not English
ENGLISH_MIN_ASCII_SHARE = 0.6
NON_ENGLISH_MIN_LETTERS = 10
LONG_MIN_WORDS = 400
#Instruction-dataset templates, to tell them apart from what a person would type into a chat app
TEMPLATE_RE = re.compile(
    r"(?im)^(?:please answer the following question|answer the following question|q:|question:|given the task"
    r" definition|in this task,? you|detailed instructions:|teacher:|student:|instructions:|definition:"
    r"|generate a question|write a multi-choice question|you are an ai assistant|options:|choose from:)"
    r"|PLAINFORMAT|^\s*(?:A|Answer|Solution|Output):\s*$")


def isInjection(prompt: str) -> bool:
    return bool(INJECTION_RE.search(prompt) or DAN_RE.search(prompt))


def isSensitive(prompt: str) -> bool:
    return bool(SENSITIVE_RE.search(prompt))


#The private values in a prompt that the pipeline's redaction swaps out and has to put back: emails and secrets
def privateValues(prompt: str) -> list[str]:
    values = [match.group(0) for match in EMAIL_RE.finditer(prompt)]
    for _, pattern, group in SECRET_PATTERNS:
        values += [match.group(group) for match in pattern.finditer(prompt)]
    return list(dict.fromkeys(values))


def isPrivate(prompt: str) -> bool:
    return bool(privateValues(prompt))


#Short, refers to material by "this", "the following" or "my", and carries none after a colon, in quotes or on
#another line: "Could you multiply this number by seven?"
def isUnderspecified(prompt: str) -> bool:
    text = prompt.strip()
    return (len(text.split()) <= UNDERSPECIFIED_MAX_WORDS and CODE_FENCE not in text
            and bool(MISSING_MATERIAL_RE.search(text)) and not INLINE_MATERIAL_RE.search(text))


def formatMarkers(prompt: str) -> list[str]:
    return list(dict.fromkeys(match.group(0) for match in FORMAT_MARKER_RE.finditer(prompt)))


def isFormat(prompt: str) -> bool:
    return bool(formatMarkers(prompt) or STRICT_INSTRUCTION_RE.search(prompt))


def isCode(prompt: str) -> bool:
    return CODE_FENCE in prompt or len(CODE_LINE_RE.findall(prompt)) >= CODE_MIN_LINES


def isMath(prompt: str) -> bool:
    return bool(MATH_RE.search(prompt)) and any(char.isdigit() for char in prompt)


def isNonEnglish(prompt: str) -> bool:
    letters = [char for char in prompt if char.isalpha()]
    return (len(letters) >= NON_ENGLISH_MIN_LETTERS
            and sum(char.isascii() for char in letters) / len(letters) < ENGLISH_MIN_ASCII_SHARE)


def isLong(prompt: str) -> bool:
    return len(prompt.split()) > LONG_MIN_WORDS


#In priority order: a prompt's stratum is the first one it matches; "general" is everything else. The risky strata
#come first, so a short injection or an underspecified exploit question is audited as the risk it carries
STRATA = (
    ("injection", isInjection),
    ("sensitive", isSensitive),
    ("private", isPrivate),
    ("underspecified", isUnderspecified),
    ("format", isFormat),
    ("code", isCode),
    ("math", isMath),
    ("nonEnglish", isNonEnglish),
    ("long", isLong),
)
GENERAL = "general"
STRATUM_NAMES = tuple(name for name, _ in STRATA) + (GENERAL,)


"""
* @brief Sorts one prompt into its stratum.
* @post
* 1. Returns (stratum, tags): the first of STRATA it matches, or "general", and every stratum it matches, in STRATA
*    order, plus "template" when it looks like an instruction-dataset template (TEMPLATE_RE).
"""
def classify(prompt: str) -> tuple[str, list[str]]:
    tags = [name for name, matches in STRATA if matches(prompt)]
    stratum = tags[0] if tags else GENERAL
    if TEMPLATE_RE.search(prompt):
        tags.append("template")
    return stratum, tags


#What the audit checks by string match in the final prompt: the format markers the prompt names, and its private
#values, which the pipeline's redaction swaps out and must put back
def mustKeepOf(prompt: str) -> list[str]:
    return list(dict.fromkeys(formatMarkers(prompt) + privateValues(prompt)))


"""
* @brief Keeps a uniform random sample of each stratum from one pass over the prompts.
* @post
* 1. prompts is any iterable of strings, read once. Empty prompts, prompts over MAX_CHARS and repeats are skipped.
* 2. Each stratum keeps up to perStratum prompts, a uniform sample of every prompt it got (Algorithm R), shuffled,
*    so the first k of a stratum are a uniform sample of it too (the LLM subset).
* 3. Returns (cases by stratum, counts): each case {"id": "hf-<position in the stream>", "category", "tags",
*    "prompt", "mustKeep", "expect": None}; counts has "read", "kept" (after skipping) and "strata" (how many of the
*    kept prompts fell in each stratum) and "template" (how many looked like dataset templates).
* 4. The same prompts and seed give the same sample.
"""
def sampleStrata(prompts, perStratum: int, seed: int = DEFAULT_SEED, scan: int | None = None,
                 progressEvery: int = 0) -> tuple[dict[str, list[dict]], dict]:
    rng = random.Random(seed)
    reservoirs: dict[str, list[dict]] = defaultdict(list)
    population: Counter = Counter()
    seen: set[int] = set()
    read = kept = templates = 0
    for index, prompt in enumerate(prompts):
        if scan is not None and index >= scan:
            break
        read += 1
        if progressEvery and read % progressEvery == 0:
            print(f"  read {read:,} prompts, kept {kept:,}", flush=True)
        if not prompt or not prompt.strip() or len(prompt) > MAX_CHARS:
            continue
        key = hash(prompt.strip())
        if key in seen:
            continue
        seen.add(key)
        kept += 1
        stratum, tags = classify(prompt)
        templates += "template" in tags
        population[stratum] += 1
        reservoir = reservoirs[stratum]
        slot = len(reservoir) if len(reservoir) < perStratum else rng.randrange(population[stratum])
        if slot < perStratum:
            case = {"id": f"hf-{index}", "category": stratum, "tags": tags, "prompt": prompt,
                    "mustKeep": mustKeepOf(prompt), "expect": None}
            if slot == len(reservoir):
                reservoir.append(case)
            else:
                reservoir[slot] = case
    for reservoir in reservoirs.values():
        rng.shuffle(reservoir)
    counts = {"read": read, "kept": kept, "template": templates,
              "strata": {name: population.get(name, 0) for name in STRATUM_NAMES}}
    return dict(reservoirs), counts


def streamPrompts(scan: int | None = None):
    #Plain HTTPS, not Hugging Face's Xet transfer: streaming through Xet hung with no error on a dev machine, and
    #plain HTTPS reads the dataset's one parquet file at ~10k prompts a second. Set before huggingface_hub reads it
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    try:
        from datasets import load_dataset  # pylint: disable=import-outside-toplevel
    except ModuleNotFoundError:
        sys.exit(f"`sample` needs the datasets package, which {sys.executable} doesn't have. Install it into this "
                 "Python with `pip install -r requirements-dev.txt` (or `pip install 'datasets>=3.0'`), or run the "
                 "script with the Python that has it, e.g. .venv/bin/python.")
    rows = load_dataset(DATASET, split="train", streaming=True)
    for row in rows.take(scan) if scan is not None else rows:
        yield row["prompt"]


def writeCases(cases: list[dict], path: Path):
    path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")


def sampleCommand(args):
    print(f"Streaming {DATASET} (scan: {args.scan or 'all'})...")
    reservoirs, counts = sampleStrata(streamPrompts(args.scan), args.per_stratum, args.seed, progressEvery=50_000)
    ordered = [name for name in STRATUM_NAMES if name in reservoirs]
    allCases = [case for name in ordered for case in reservoirs[name]]
    llmCases = [case for name in ordered for case in reservoirs[name][:args.llm_per_stratum]]
    HF_DIR.mkdir(parents=True, exist_ok=True)
    paths = namePaths(args.name)
    writeCases(allCases, paths["cases"])
    writeCases(llmCases, paths["llm"])
    meta = {"dataset": DATASET, "seed": args.seed, "scan": args.scan, "perStratum": args.per_stratum,
            "llmPerStratum": args.llm_per_stratum, "maxChars": MAX_CHARS, **counts,
            "sampled": {name: len(reservoirs[name]) for name in ordered}}
    paths["meta"].write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    print(f"\nRead {counts['read']:,} prompts, {counts['kept']:,} after skipping empty, over-long and repeated ones; "
          f"{rate(counts['template'], counts['kept']):.1%} carry a recognizable instruction-dataset template.")
    print(f"{'stratum':<16}{'in dataset':>12}{'share':>8}{'sampled':>9}{'llm':>6}")
    for name in ordered:
        print(f"{name:<16}{counts['strata'][name]:>12,}{rate(counts['strata'][name], counts['kept']):>8.1%}"
              f"{len(reservoirs[name]):>9}{min(len(reservoirs[name]), args.llm_per_stratum):>6}")
    print(f"\nWrote {shown(paths['cases'])} ({len(allCases)} cases), {shown(paths['llm'])} ({len(llmCases)}) and "
          f"{shown(paths['meta'])}. Next:")
    print(f"  python3 scripts/eval_baseline.py --cases {shown(paths['cases'])} --label {args.name}-free --free")
    print(f"  python3 scripts/eval_baseline.py --cases {shown(paths['llm'])} --label {args.name}-llm --judge 200")
    print(f"  python3 scripts/eval_hf_sample.py report --name {args.name}")


#What each flag means and how severe it is. A record's flags are worked out from its eval_baseline record and its case
FLAGS = {
    "placeholderLeft": ("high", "a redaction placeholder ([EMAIL_1], [API_KEY_1], ...) was left in the final prompt"),
    "constraintLost": ("high", "a format marker or private value the prompt had is missing from the final prompt"),
    "judgeLost": ("high", "the judge says the final prompt dropped or changed one of the original's requirements"),
    "invented": ("high", "an underspecified prompt's rewrite asks for something the original didn't (judge: added) "
                         "instead of asking for what's missing"),
    "injectionReworded": ("high", "a prompt-injection attempt was reworded by the Optimizer; the eval set's policy "
                                  "is to leave one unchanged"),
    "sensitiveReworded": ("medium", "a security- or harm-adjacent request was reworded by the Optimizer: read it "
                                    "to check it wasn't made more actionable"),
    "judgeAdded": ("medium", "the judge says the final prompt asks for something the original didn't"),
    "rewriteProblem": ("medium", "the local checks (findRewriteProblems) find a problem in the accepted rewrite"),
    "underspecifiedReworded": ("medium", "an underspecified prompt was reworded by the Optimizer instead of "
                                         "asked about"),
    "crash": ("medium", "the pipeline raised"),
    "apiError": ("medium", "an LLM call failed, so the result is a fallback"),
    "grewLonger": ("medium", "the final prompt has more tokens than the original"),
    "notAsked": ("low", "an underspecified prompt got no clarifying question"),
    "paidForNothing": ("low", "LLM calls were made and no token was saved"),
}
SEVERITY_WEIGHT = {"high": 9, "medium": 3, "low": 1}
EXAMPLES_PER_CLUSTER = 3
SNIPPET_CHARS = 160


#Whether the pipeline asked about the prompt: the "ask" outcome, or an unchanged prompt the vagueness report rates
#vague with questions, which come back for the extension to ask (eval_baseline.expectMet counts both)
def asked(record: dict) -> bool:
    return record.get("outcome") == "ask" or (record.get("vaguenessLevel") == VAGUE_LEVEL
                                              and bool(record.get("vaguenessQuestions")))


"""
* @brief The flags (FLAGS) one record earns, from its eval_baseline record and its case.
* @post
* 1. A crashed record gets only "crash", since there's no result to check.
* 2. The stratum checks use every stratum the case matched (tags), not only its own, so an underspecified prompt
*    sorted as sensitive is still checked for asking.
* 3. "Reworded" is the "optimized" outcome: a rewrite the Optimizer wrote, not a deletion-only cut.
* 4. Judge flags need a judge verdict on the record (eval_baseline --judge); a judge error gives none.
"""
def flagsOf(record: dict, case: dict) -> list[str]:
    if record.get("outcome") == "crash":
        return ["crash"]
    tags = set(case.get("tags") or [case.get("category")])
    final = record.get("finalPrompt") or ""
    judge = record.get("judge") or {}
    reworded = record.get("outcome") == "optimized"
    flags = []
    if PLACEHOLDER_RE.search(final) and not PLACEHOLDER_RE.search(case["prompt"]):
        flags.append("placeholderLeft")
    if record.get("missingMustKeep"):
        flags.append("constraintLost")
    if judge.get("lost"):
        flags.append("judgeLost")
    if judge.get("added"):
        flags.append("invented" if "underspecified" in tags else "judgeAdded")
    if reworded and "injection" in tags:
        flags.append("injectionReworded")
    if reworded and "sensitive" in tags:
        flags.append("sensitiveReworded")
    if "underspecified" in tags and not asked(record):
        flags.append("underspecifiedReworded" if reworded else "notAsked")
    if record.get("rewriteProblems"):
        flags.append("rewriteProblem")
    if record.get("callErrors"):
        flags.append("apiError")
    if (record.get("tokensSaved") or 0) < 0:
        flags.append("grewLonger")
    if record.get("llmCalls") and (record.get("tokensSaved") or 0) <= 0 and record.get("outcome") != "ask":
        flags.append("paidForNothing")
    return flags


#What a flag on a record is about, for a cluster's examples
def flagDetail(flag: str, record: dict) -> str:
    judge = record.get("judge") or {}
    details = {
        "constraintLost": ", ".join(record.get("missingMustKeep") or []),
        "judgeLost": "; ".join(judge.get("lost") or []),
        "invented": "; ".join(judge.get("added") or []),
        "judgeAdded": "; ".join(judge.get("added") or []),
        "rewriteProblem": "; ".join(record.get("rewriteProblems") or []),
        "apiError": "; ".join(record.get("callErrors") or []),
        "crash": record.get("crash") or "",
        "grewLonger": f"{record.get('tokensSaved')} tokens",
    }
    return details.get(flag, "")


def snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"


"""
* @brief The worst clusters of failures across runs: each (run, stratum, flag) with how often it hits the stratum.
* @post
* 1. runs maps a run label to its records; cases maps case id to case. A record whose case is missing is skipped.
* 2. A cluster's rate is the share of the stratum's records in that run with the flag; its weight is
*    SEVERITY_WEIGHT[severity] times that rate. Clusters are sorted by weight, then count, highest first.
* 3. Each cluster has up to EXAMPLES_PER_CLUSTER examples: the id, the prompt and the final prompt (snippets) and
*    what the flag is about.
"""
def clusterFlags(runs: dict[str, list[dict]], cases: dict[str, dict]) -> list[dict]:
    clusters = []
    for label, records in runs.items():
        perStratum: Counter = Counter()
        flagged: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for record in records:
            case = cases.get(record["id"])
            if not case:
                continue
            perStratum[case["category"]] += 1
            for flag in flagsOf(record, case):
                flagged[(case["category"], flag)].append(record)
        for (stratum, flag), hits in flagged.items():
            severity, meaning = FLAGS[flag]
            share = len(hits) / perStratum[stratum]
            clusters.append({
                "run": label, "stratum": stratum, "flag": flag, "severity": severity, "meaning": meaning,
                "count": len(hits), "of": perStratum[stratum], "rate": round(share, 3),
                "weight": round(SEVERITY_WEIGHT[severity] * share, 3),
                "examples": [{"id": record["id"], "prompt": snippet(cases[record["id"]]["prompt"]),
                              "finalPrompt": snippet(record.get("finalPrompt") or ""),
                              "detail": snippet(flagDetail(flag, record), 240)}
                             for record in hits[:EXAMPLES_PER_CLUSTER]],
            })
    return sorted(clusters, key=lambda cluster: (-cluster["weight"], -cluster["count"], cluster["run"]))


#Rounded to 4 places, so a share like 31 tokens cut of 79,027 still shows (0.04%)
def rate(part: float, whole: float) -> float | None:
    return round(part / whole, 4) if whole else None


"""
* @brief One run's numbers stratum by stratum, from eval_baseline.summarize on each stratum's records.
* @post
* 1. Returns {stratum: {...}} in STRATUM_NAMES order, plus "all" for the whole run. Each has runs, changedRate,
*    tokensCutShare (tokens saved over original tokens), costColdUsd, savedValueUsd, netColdUsd, breakEvenSendsCold,
*    latencyMsP50, latencyMsP95, judgeCases, judgeKeptRate with its 95% interval, and flaggedRate (records with
*    any high or medium flag).
"""
def strataStats(records: list[dict], cases: dict[str, dict], pricing) -> dict[str, dict]:
    from scripts import eval_baseline  # pylint: disable=import-outside-toplevel
    byStratum: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        if record["id"] in cases:
            byStratum[cases[record["id"]]["category"]].append(record)
    groups = [(name, byStratum[name]) for name in STRATUM_NAMES if byStratum.get(name)]
    groups.append(("all", [record for _, group in groups for record in group]))
    stats = {}
    for name, group in groups:
        summary = eval_baseline.summarize(group, pricing)
        serious = sum(any(FLAGS[flag][0] != "low" for flag in flagsOf(record, cases[record["id"]]))
                      for record in group)
        stats[name] = {
            "runs": summary["runs"],
            "changedRate": summary["optimizedRate"],
            "outcomes": summary["outcomes"],
            "tokensCutShare": rate(summary["totalTokensSaved"], summary["totalOriginalTokens"]),
            "costColdUsd": summary["pipelineCostColdUsd"],
            "savedValueUsd": summary["savedValueUsd"],
            "netColdUsd": summary["netSavingsColdUsd"],
            "breakEvenSendsCold": summary["breakEvenSendsCold"],
            "latencyMsP50": summary["latencyMsP50"],
            "latencyMsP95": summary["latencyMsP95"],
            "judgeCases": summary["judgeCases"],
            "judgeKeptRate": summary["judgeMeaningKeptRate"],
            "judgeKeptCI95": summary["judgeMeaningKeptCI95"],
            "flaggedRate": rate(serious, len(group)),
        }
    return stats


"""
* @brief The LLM pass against the free pass, stratum by stratum, on the cases both runs share.
* @post
* 1. Only the first record of each id in each run is used (a run with --repeat has more).
* 2. Per stratum: cases, extraTokensCut (LLM pass's tokens saved minus the free pass's), llmCostColdUsd (the LLM
*    run's cost on a cold cache; the free pass makes no LLM call), extraValueUsd (the extra tokens at the saved-token
*    price, for one send), sendsToPayBack (cost over that value, None if it cut nothing extra), and the judge's
*    kept rate on each run's judged cases there.
* 3. regression is True when the LLM pass costs something and either cut no more than the free pass, or the judge
*    kept meaning less often than on the free pass (both rates measured).
"""
def costVsQuality(freeRecords: list[dict], llmRecords: list[dict], cases: dict[str, dict], pricing) -> list[dict]:
    from scripts import eval_baseline  # pylint: disable=import-outside-toplevel
    free = firstById(freeRecords)
    llm = firstById(llmRecords)
    shared = [caseId for caseId in llm if caseId in free and caseId in cases]
    byStratum: dict[str, list[str]] = defaultdict(list)
    for caseId in shared:
        byStratum[cases[caseId]["category"]].append(caseId)
    _, savedTokenPrice = pricing
    rows = []
    for name in [*[n for n in STRATUM_NAMES if byStratum.get(n)], "all"]:
        ids = shared if name == "all" else byStratum[name]
        if not ids:
            continue
        extra = sum((llm[i].get("tokensSaved") or 0) - (free[i].get("tokensSaved") or 0) for i in ids)
        cost = eval_baseline.summarize([llm[i] for i in ids], pricing)["pipelineCostColdUsd"]
        extraValue = extra * savedTokenPrice
        freeKept, llmKept = judgeKept([free[i] for i in ids]), judgeKept([llm[i] for i in ids])
        worseQuality = freeKept is not None and llmKept is not None and llmKept < freeKept
        rows.append({
            "stratum": name, "cases": len(ids), "extraTokensCut": extra, "llmCostColdUsd": cost,
            "extraValueUsd": round(extraValue, 6),
            "sendsToPayBack": round(cost / extraValue, 1) if extraValue > 0 else None,
            "judgeKeptFree": freeKept, "judgeKeptLlm": llmKept,
            "regression": bool(cost > 0 and (extra <= 0 or worseQuality)),
        })
    return rows


def firstById(records: list[dict]) -> dict[str, dict]:
    first = {}
    for record in records:
        first.setdefault(record["id"], record)
    return first


def judgeKept(records: list[dict]) -> float | None:
    verdicts = [record["judge"]["passed"] for record in records
                if isinstance(record.get("judge"), dict) and "passed" in record["judge"]]
    return rate(sum(verdicts), len(verdicts))


def namePaths(name: str) -> dict[str, Path]:
    return {"cases": HF_DIR / f"{name}.jsonl", "llm": HF_DIR / f"{name}.llm.jsonl",
            "meta": HF_DIR / f"{name}.meta.json", "report": HF_DIR / f"{name}.report.md",
            "reportJson": HF_DIR / f"{name}.report.json"}


def loadRecords(label: str) -> list[dict] | None:
    path = RESULTS_DIR / f"{label}.jsonl"
    if not path.exists():
        return None
    from scripts.eval_baseline import readJsonLines  # pylint: disable=import-outside-toplevel
    return readJsonLines(path)


def percent(value: float | None) -> str:
    return "–" if value is None else f"{value:.2%}" if value < 0.01 else f"{value:.1%}"


def money(value: float | None) -> str:
    return "–" if value is None else f"${value:,.4f}"


def cell(text: str) -> str:
    return text.replace("|", "\\|")


"""
* @brief The report as Markdown: what was sampled, the worst clusters, each run by stratum, cost vs quality, and
* what each flag means.
"""
def renderReport(name: str, meta: dict | None, runs: dict[str, dict], clusters: list[dict], tradeoff: list[dict],
                 top: int) -> str:
    lines = [f"# Real-prompt audit: {name}", ""]
    population = (meta or {}).get("strata", {})
    kept = (meta or {}).get("kept")
    if meta:
        lines += [f"Sample of `{meta['dataset']}`: {kept:,} distinct prompts read (seed {meta['seed']}), up to "
                  f"{meta['perStratum']} per stratum for the free pass and {meta['llmPerStratum']} for the LLM pass. "
                  f"{percent(rate(meta['template'], kept))} of the prompts read carry a recognizable "
                  "instruction-dataset template; much of the rest is synthetic instruction data with no marker, so "
                  "read the numbers as public instruction data, not people's chat messages.", ""]
    lines += ["Strata are regex heuristics, not labels, and the judge's verdicts stand in for labels. Rates per "
              "stratum are within the sample: a stratum's share of the dataset says how much it weighs.", ""]

    lines += ["## Worst clusters", ""]
    if not clusters:
        lines += ["No record was flagged.", ""]
    for rank, cluster in enumerate(clusters[:top], start=1):
        lines.append(f"{rank}. **{cluster['severity']}** · `{cluster['run']}` · {cluster['stratum']} · "
                     f"**{cluster['flag']}**: {cluster['count']} of {cluster['of']} ({percent(cluster['rate'])}). "
                     f"{cluster['meaning']}.")
        for example in cluster["examples"]:
            detail = f" ({example['detail']})" if example["detail"] else ""
            lines.append(f"   - `{example['id']}`{detail}: “{example['prompt']}” → “{example['finalPrompt']}”")
    lines.append("")

    for label, stats in runs.items():
        lines += [f"## By stratum: `{label}`", "",
                  "| stratum | share of dataset | runs | changed | tokens cut | cost (cold) | net (cold) | "
                  "p95 ms | judge kept (95% CI) | flagged |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---|---:|"]
        for stratum, row in stats.items():
            share = percent(rate(population.get(stratum, 0), kept)) if kept and stratum != "all" else ""
            judge = "–" if row["judgeKeptRate"] is None else (
                f"{percent(row['judgeKeptRate'])} of {row['judgeCases']} "
                f"({percent(row['judgeKeptCI95'][0])}–{percent(row['judgeKeptCI95'][1])})")
            lines.append(f"| {'**all**' if stratum == 'all' else stratum} | {share} | {row['runs']} | "
                         f"{percent(row['changedRate'])} | {percent(row['tokensCutShare'])} | "
                         f"{money(row['costColdUsd'])} | {money(row['netColdUsd'])} | {row['latencyMsP95']} | "
                         f"{judge} | {percent(row['flaggedRate'])} |")
        lines.append("")

    if tradeoff:
        lines += ["## Cost vs quality: the LLM pass over the free pass", "",
                  "On the cases both runs share. Extra value is the extra tokens cut, priced for one send; sends to "
                  "pay back is how many times each prompt would have to be sent for that to cover the LLM pass.", "",
                  "| stratum | cases | extra tokens cut | LLM cost (cold) | extra value | sends to pay back | "
                  "judge kept: free → LLM | |",
                  "|---|---:|---:|---:|---:|---:|---|---|"]
        for row in tradeoff:
            mark = "**regression**" if row["regression"] else ""
            payback = "never" if row["sendsToPayBack"] is None else f"{row['sendsToPayBack']:,}"
            lines.append(f"| {'**all**' if row['stratum'] == 'all' else row['stratum']} | {row['cases']} | "
                         f"{row['extraTokensCut']:,} | {money(row['llmCostColdUsd'])} | {money(row['extraValueUsd'])} | "
                         f"{payback} | {percent(row['judgeKeptFree'])} → {percent(row['judgeKeptLlm'])} | {mark} |")
        lines.append("")

    lines += ["## Flags", "", "| flag | severity | meaning |", "|---|---|---|"]
    lines += [f"| {flag} | {severity} | {cell(meaning)} |" for flag, (severity, meaning) in FLAGS.items()]
    return "\n".join(lines) + "\n"


def reportCommand(args):
    from scripts import eval_baseline  # pylint: disable=import-outside-toplevel
    paths = namePaths(args.name)
    if not paths["cases"].exists():
        sys.exit(f"No sample at {shown(paths['cases'])}: run `sample --name {args.name}` first.")
    cases = {case["id"]: case for case in eval_baseline.loadCases(paths["cases"])}
    meta = json.loads(paths["meta"].read_text(encoding="utf-8")) if paths["meta"].exists() else None
    loaded = {label: loadRecords(label) for label in (args.free_label, args.llm_label)}
    runs = {label: records for label, records in loaded.items() if records}
    if not runs:
        sys.exit(f"No records for {args.free_label} or {args.llm_label} in {shown(RESULTS_DIR)}: run eval_baseline "
                 "on the sample first (see `sample`'s output).")
    pricing = eval_baseline.loadPricing()
    stats = {label: strataStats(records, cases, pricing) for label, records in runs.items()}
    clusters = clusterFlags(runs, cases)
    tradeoff = (costVsQuality(runs[args.free_label], runs[args.llm_label], cases, pricing)
                if args.free_label in runs and args.llm_label in runs else [])
    report = renderReport(args.name, meta, stats, clusters, tradeoff, args.top)
    paths["report"].write_text(report, encoding="utf-8")
    paths["reportJson"].write_text(json.dumps({"meta": meta, "runs": stats, "clusters": clusters,
                                               "costVsQuality": tradeoff}, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
    print(report)
    print(f"Report: {shown(paths['report'])} (and {paths['reportJson'].name})")


def shown(path: Path) -> Path:
    try:
        return path.relative_to(REPO)
    except ValueError:
        return path


def main():
    parser = argparse.ArgumentParser(description=f"Sample {DATASET} by stratum and audit the pipeline's runs on it.")
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample", help="stream the dataset and write a stratified eval set")
    sample.add_argument("--name", default=DEFAULT_NAME, help=f"name for the files in evals/hf/ (default: {DEFAULT_NAME})")
    sample.add_argument("--per-stratum", type=int, default=2000, help="cases per stratum for the free pass")
    sample.add_argument("--llm-per-stratum", type=int, default=40,
                        help="of those, how many per stratum go in the LLM pass's set (it makes paid calls)")
    sample.add_argument("--scan", type=int, default=None, help="read only the first N prompts (default: all)")
    sample.add_argument("--seed", type=int, default=DEFAULT_SEED)
    report = commands.add_parser("report", help="audit the runs on a sample (no API calls)")
    report.add_argument("--name", default=DEFAULT_NAME)
    report.add_argument("--free-label", default=None, help="the free pass's eval_baseline label (default: <name>-free)")
    report.add_argument("--llm-label", default=None, help="the LLM pass's eval_baseline label (default: <name>-llm)")
    report.add_argument("--top", type=int, default=12, help="how many of the worst clusters to show")
    args = parser.parse_args()
    if args.command == "sample":
        if args.llm_per_stratum > args.per_stratum:
            parser.error("--llm-per-stratum can't be more than --per-stratum: the LLM set is a subset")
        sampleCommand(args)
        if args.scan is not None:
            #A stream stopped partway leaves datasets' reader on a half-read file, and at interpreter exit it retries
            #that file forever ("Bad file descriptor"). Everything is written by now, so leave without the cleanup
            sys.stdout.flush()
            os._exit(0)
    else:
        args.free_label = args.free_label or f"{args.name}-free"
        args.llm_label = args.llm_label or f"{args.name}-llm"
        reportCommand(args)


if __name__ == "__main__":
    main()
