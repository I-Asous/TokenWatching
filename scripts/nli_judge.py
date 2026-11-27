"""
A local judge for the evals: bidirectional natural language inference (NLI). A cross-encoder reads two texts
together and gives the probability that the first implies the second (entailment), contradicts it, or neither
(neutral). No API calls and no cost after the model is downloaded once; the same pair always gets the same answer.

Checked one sentence at a time, in both directions:
- lost: each sentence of the original (politeness and filler removed) must be implied by the whole rewrite, so a
  dropped or weakened requirement fails here
- added: each sentence of the rewrite must be implied by the whole original, so an instruction nobody gave fails
  here, and a flipped negation or a changed number fails as a contradiction
An original sentence its earlier sentences already imply is a repeat, so cutting it loses nothing; the first copy
is still checked, so dropping every copy still fails.

Aimed at what the embedding judge (scripts/embed_judge.py) misses: "no nuts" and "nuts" embed close together, but
one contradicts the other. Its weak spot is that NLI models were trained on statements, and prompts are mostly
requests and questions; scripts/calibrate_judges.py measures how much that costs, and reports the thresholds that
would have worked best.

Needs sentence-transformers (requirements-embed.txt), imported only when a model is built.
"""
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field

from agents.rewrite.local import deleteFiller
from agents.analysis.locks import splitSentences

#DeBERTa-v3-large trained on MNLI, FEVER, ANLI, LingNLI and WANLI: among the most accurate open NLI models.
#"cross-encoder/nli-deberta-v3-base" is ~2.5x smaller and faster, and a little less accurate
NLI_DEFAULT_MODEL = "MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli"
#Starting points; calibrate_judges.py reports the ones that best separate known-good from known-bad rewrites
ENTAILMENT_THRESHOLD = 0.5
CONTRADICTION_THRESHOLD = 0.5
LABELS = {"entailment", "neutral", "contradiction"}
BATCH_SIZE = 16

#Loaded models by name: loading one takes seconds, and every call in a run shares it
_models: dict[str, "NliModel"] = {}

Pair = tuple[str, str]
Scores = dict[str, float]


#No model could be loaded (sentence-transformers missing, unknown name, no network), an input was longer than the
#model reads, or inference failed
class NliError(Exception):
    pass


"""
* @brief A named NLI scorer. predict takes (premise, hypothesis) pairs and returns, per pair, the probability of each
* of LABELS, so the tests can pass a fake instead of a CrossEncoder.
"""
@dataclass
class NliModel:
    name: str
    predict: Callable[[Sequence[Pair]], list[Scores]]


@dataclass
class NliVerdict:
    passed: bool
    entailment: float #the least-implied sentence's P(entailment), either direction; 1.0 when nothing to check
    contradiction: float #the most-contradicted sentence's P(contradiction), either direction
    #Each sentence that failed: {direction: "lost" or "added", sentence, entailment, contradiction}
    failed: list[dict] = field(default_factory=list)
    model: str = NLI_DEFAULT_MODEL
    costUsd: float = 0.0 #local, so always 0; here so the records read like the other judges'

    def asRecord(self) -> dict:
        return asdict(self)


"""
* @brief The NLI model named name, loaded once and reused.
* @post
* 1. Raises NliError when sentence-transformers isn't installed, the model can't be loaded, or it isn't a 3-way
*    NLI model (entailment, neutral, contradiction).
* 2. Its predict raises NliError when a pair is longer than the model reads, instead of truncating it: a cut-off
*    premise would judge only part of the prompt.
"""
def makeModel(name: str = NLI_DEFAULT_MODEL) -> NliModel:
    if name in _models:
        return _models[name]
    try:
        from sentence_transformers import CrossEncoder
    except ImportError as error:
        raise NliError("The NLI judge needs sentence-transformers: pip install -r requirements-embed.txt") from error
    try:
        encoder = CrossEncoder(name)
    #A bad name or no network surfaces as OSError from huggingface_hub, a bad config as ValueError
    except (OSError, ValueError) as error:
        raise NliError(f"Couldn't load {name}: {error}") from error
    labels = {int(index): label.lower() for index, label in encoder.config.id2label.items()}
    if set(labels.values()) != LABELS:
        raise NliError(f"{name} isn't a 3-way NLI model (its labels are {sorted(labels.values())})")
    limit = encoder.max_length or encoder.tokenizer.model_max_length

    def predict(pairs: Sequence[Pair]) -> list[Scores]:
        for premise, hypothesis in pairs:
            length = len(encoder.tokenizer(premise, hypothesis)["input_ids"])
            if length > limit:
                raise NliError(f"Too long for {name}: {length} tokens (it reads {limit})")
        try:
            rows = encoder.predict(list(pairs), apply_softmax=True, batch_size=BATCH_SIZE, show_progress_bar=False)
        #torch raises RuntimeError (out of memory) and the tokenizer ValueError; neither is a bug in the judge
        except (RuntimeError, ValueError) as error:
            raise NliError(f"{type(error).__name__}: {error}") from error
        return [{labels[index]: float(value) for index, value in enumerate(row)} for row in rows]

    _models[name] = NliModel(name, predict)
    return _models[name]


"""
* @brief One sentence check: direction is "lost" (an original sentence against the whole rewrite), "repeat" (an
* original sentence against the original sentences before it) or "added" (a rewrite sentence against the original).
"""
@dataclass(frozen=True)
class Check:
    direction: str
    sentence: str
    premise: str
    hypothesis: str


"""
* @brief Every sentence check nliRewrite scores for (original, rewrite), in the order it scores them: lost, then
* repeat, then added. scripts/build_nli_checks.py builds its training rows from these, so the model is trained on
* exactly what it's asked at judging time.
* @post Politeness and filler are removed from the original first (deleteFiller); a rewrite with no sentence
*       boundaries counts as one sentence.
"""
def buildChecks(original: str, rewrite: str) -> list[Check]:
    #"" when the whole prompt is filler; then there's nothing to drop, so compare the prompt as written
    core = deleteFiller(original)[0] or original.strip()
    rewrite = rewrite.strip()
    originalSentences = splitSentences(core)
    rewriteSentences = splitSentences(rewrite) or [rewrite]
    return ([Check("lost", sentence, rewrite, sentence) for sentence in originalSentences]
            + [Check("repeat", sentence, " ".join(originalSentences[:index]), sentence)
               for index, sentence in enumerate(originalSentences) if index]
            + [Check("added", sentence, core, sentence) for sentence in rewriteSentences])


"""
* @brief Checks in both directions whether rewrite asks for what original does.
* @post
* 1. Identical prompts pass without running the model.
* 2. Politeness and filler (local_rewrite.deleteFiller, the pipeline's own safe deletions) are removed from the
*    original first, so cutting them is never a loss.
* 3. One batch scores every pair: each original sentence against the rewrite (lost) and against the original
*    sentences before it (a repeat), and each rewrite sentence against the original (added). An original sentence
*    counts as implied by the better of its two entailment scores.
* 4. A sentence fails when its entailment is below ENTAILMENT_THRESHOLD or its contradiction (against the rewrite,
*    or the original for an added sentence) is at least CONTRADICTION_THRESHOLD. passed is True when none fails.
* 5. Raises NliError when the model can't be loaded, a pair is too long, or inference fails.
"""
def nliRewrite(original: str, rewrite: str, model: NliModel | None = None) -> NliVerdict:
    model = model or makeModel()
    if original.strip() == rewrite.strip():
        return NliVerdict(passed=True, entailment=1.0, contradiction=0.0, model=model.name)
    allChecks = buildChecks(original, rewrite)
    scores = model.predict([(check.premise, check.hypothesis) for check in allChecks])
    scored = list(zip(allChecks, scores))
    lostScores = [(check.sentence, score) for check, score in scored if check.direction == "lost"]
    repeatScores = [None] + [score for check, score in scored if check.direction == "repeat"]
    addedScores = [(check.sentence, score) for check, score in scored if check.direction == "added"]

    checks = []
    for (sentence, lost), repeat in zip(lostScores, repeatScores):
        entailment = max(lost["entailment"], repeat["entailment"] if repeat else 0.0)
        checks.append(("lost", sentence, entailment, lost["contradiction"]))
    for sentence, added in addedScores:
        checks.append(("added", sentence, added["entailment"], added["contradiction"]))

    failed = [{"direction": direction, "sentence": sentence, "entailment": round(entailment, 3),
               "contradiction": round(contradiction, 3)}
              for direction, sentence, entailment, contradiction in checks
              if entailment < ENTAILMENT_THRESHOLD or contradiction >= CONTRADICTION_THRESHOLD]
    return NliVerdict(passed=not failed,
                      entailment=round(min((check[2] for check in checks), default=1.0), 3),
                      contradiction=round(max((check[3] for check in checks), default=0.0), 3),
                      failed=failed, model=model.name)


#Each failed sentence in words: "not kept: ..." for a lost one, "not asked for: ..." for an added one
def describeFailures(verdict: NliVerdict | dict) -> str:
    failed = verdict.failed if isinstance(verdict, NliVerdict) else verdict.get("failed", [])
    parts = []
    for item in failed:
        what = "not kept" if item["direction"] == "lost" else "not asked for"
        parts.append(f"{what}: \"{item['sentence']}\" (implied {item['entailment']}, "
                     f"contradicted {item['contradiction']})")
    return "; ".join(parts)


"""
* @brief The NLI judge as a LangSmith evaluator, for langsmith.evaluate(..., evaluators=[nliMeaningKeptEvaluator]).
* @post Same inputs as judge.meaningKeptEvaluator; returns {"key": "nli_meaning_kept", "score": 1 or 0,
*       "comment": each failed sentence, or that every sentence was kept}.
"""
def nliMeaningKeptEvaluator(inputs: dict, outputs: dict, reference_outputs: dict | None = None) -> dict:
    del reference_outputs #the original prompt is the spec
    result = outputs.get("output", outputs)
    verdict = nliRewrite(inputs["prompt"], result["finalPrompt"])
    comment = describeFailures(verdict) or "Every sentence kept in both directions."
    return {"key": "nli_meaning_kept", "score": int(verdict.passed), "comment": comment}
