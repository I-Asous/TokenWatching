"""
A local judge for the evals: compares sentence embeddings of the original prompt and its rewrite (a bi-encoder,
cosine similarity). No API calls and no cost after the model is downloaded once; the same pair always gets the
same scores.

Two scores, both cosine similarities of normalized embeddings:
- similarity: the whole original (politeness and filler removed) against the whole rewrite
- coverage: for each sentence of the original, its best match among the rewrite's sentences; coverage is the worst
  of those, so a single dropped sentence shows even when the rest of a long prompt keeps the whole-prompt score high
The rewrite passes when both reach their thresholds.

What it can't see well: a flipped negation, a changed number or a short added instruction barely moves an
embedding ("no nuts" and "nuts" are close). Whether it can be trusted is measured, not assumed, like the other
checks: scripts/calibrate_judges.py, whose summary also reports the thresholds that would have worked best.

sentence-transformers (and torch) are eval-only and large, so they're in requirements-embed.txt, not
requirements-dev.txt, and imported only when a model is built.
"""
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from agents.rewrite.local import deleteFiller
from agents.analysis.locks import splitSentences

#Many languages (the eval set has hand-languages) and 8192 tokens, so a long prompt isn't truncated.
#"sentence-transformers/all-MiniLM-L6-v2" is ~25x smaller and faster, English only, and cuts off at 256 tokens
EMBED_DEFAULT_MODEL = "BAAI/bge-m3"
#Starting points; calibrate_judges.py reports the ones that best separate known-good from known-bad rewrites
SIMILARITY_THRESHOLD = 0.85
COVERAGE_THRESHOLD = 0.70

#Loaded models by name: loading one takes seconds, and every call in a run shares it
_models: dict[str, "EmbedModel"] = {}


#No model could be loaded (sentence-transformers missing, unknown name, no network) or encoding failed
class EmbedError(Exception):
    pass


"""
* @brief A named encoder. encoder is anything with encode(list[str]) -> a sequence of vectors, so the tests can
* pass a fake instead of a SentenceTransformer.
"""
@dataclass
class EmbedModel:
    name: str
    encoder: object

    def encode(self, texts: list[str]) -> list[list[float]]:
        try:
            vectors = self.encoder.encode(texts)
        #torch raises RuntimeError (out of memory) and the tokenizer ValueError; neither is a bug in the judge
        except (RuntimeError, ValueError) as error:
            raise EmbedError(f"{type(error).__name__}: {error}") from error
        return [normalize([float(value) for value in vector]) for vector in vectors]


@dataclass
class EmbedVerdict:
    passed: bool
    similarity: float #whole original (without filler) vs whole rewrite
    coverage: float #the original sentence matched worst by any rewrite sentence; 1.0 when nothing to match
    weakest: str = "" #that sentence
    model: str = EMBED_DEFAULT_MODEL
    costUsd: float = 0.0 #local, so always 0; here so the records read like the other judges'

    def asRecord(self) -> dict:
        return asdict(self)


def normalize(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(value * value for value in vector))
    return [value / length for value in vector] if length else vector


def dot(first: Sequence[float], second: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(first, second))


"""
* @brief The model named name, loaded once and reused.
* @post Raises EmbedError when sentence-transformers isn't installed or the model can't be loaded.
"""
def makeModel(name: str = EMBED_DEFAULT_MODEL) -> EmbedModel:
    if name in _models:
        return _models[name]
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as error:
        raise EmbedError("The embedding judge needs sentence-transformers: "
                         "pip install -r requirements-embed.txt") from error
    try:
        encoder = SentenceTransformer(name)
    #A bad name or no network surfaces as OSError from huggingface_hub, a bad config as ValueError
    except (OSError, ValueError) as error:
        raise EmbedError(f"Couldn't load {name}: {error}") from error
    _models[name] = EmbedModel(name, encoder)
    return _models[name]


"""
* @brief Scores how much of original's meaning rewrite keeps.
* @post
* 1. Identical prompts pass without encoding anything.
* 2. Politeness and filler (local_rewrite.deleteFiller, the pipeline's own safe deletions) are removed from the
*    original first, so cutting them costs nothing in either score.
* 3. Every text is encoded in one batch. passed is True when similarity >= SIMILARITY_THRESHOLD and
*    coverage >= COVERAGE_THRESHOLD. Scores are rounded to 3 places.
* 4. Raises EmbedError when the model can't be loaded or encoding fails.
"""
def embedRewrite(original: str, rewrite: str, model: EmbedModel | None = None) -> EmbedVerdict:
    model = model or makeModel()
    if original.strip() == rewrite.strip():
        return EmbedVerdict(passed=True, similarity=1.0, coverage=1.0, model=model.name)
    #"" when the whole prompt is filler; then there's nothing to drop, so compare the prompt as written
    core = deleteFiller(original)[0] or original.strip()
    originalSentences = splitSentences(core)
    rewriteSentences = splitSentences(rewrite) or [rewrite.strip()]
    vectors = model.encode([core, rewrite.strip()] + originalSentences + rewriteSentences)
    similarity = dot(vectors[0], vectors[1])
    originalVectors = vectors[2:2 + len(originalSentences)]
    rewriteVectors = vectors[2 + len(originalSentences):]
    bestMatches = [max(dot(sentence, candidate) for candidate in rewriteVectors) for sentence in originalVectors]
    coverage, weakest = min(zip(bestMatches, originalSentences), default=(1.0, ""))
    return EmbedVerdict(passed=similarity >= SIMILARITY_THRESHOLD and coverage >= COVERAGE_THRESHOLD,
                        similarity=round(similarity, 3), coverage=round(coverage, 3), weakest=weakest,
                        model=model.name)


"""
* @brief The embedding judge as a LangSmith evaluator, for langsmith.evaluate(..., evaluators=[embedMeaningKeptEvaluator]).
* @post Same inputs as judge.meaningKeptEvaluator; returns {"key": "embed_meaning_kept", "score": 1 or 0,
*       "comment": both scores and the worst-matched sentence}.
"""
def embedMeaningKeptEvaluator(inputs: dict, outputs: dict, reference_outputs: dict | None = None) -> dict:
    del reference_outputs #the original prompt is the spec
    result = outputs.get("output", outputs)
    verdict = embedRewrite(inputs["prompt"], result["finalPrompt"])
    comment = f"similarity {verdict.similarity}, coverage {verdict.coverage}"
    if verdict.weakest:
        comment += f" (weakest: {verdict.weakest!r})"
    return {"key": "embed_meaning_kept", "score": int(verdict.passed), "comment": comment}
