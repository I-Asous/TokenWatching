import os
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import tiktoken
from anthropic import Anthropic, APIError

from agents.llm import redaction
from agents.llm.calls import loadPrices

#The count is only shown, never decided on, and the local estimate stands in when it fails, so a slow call isn't
#waited for or retried while the person waits
COUNT_TIMEOUT_SECONDS = 3.0
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"), timeout=COUNT_TIMEOUT_SECONDS, max_retries=0)
logger = logging.getLogger(__name__)

#Which LLM the user is prompting, since each one tokenizes text differently
CHATGPT = "chatgpt"
CLAUDE = "claude"
TARGETS = (CHATGPT, CLAUDE)
DEFAULT_TARGET = CHATGPT

#had the old stuff...
#GPT-4o and every newer gpt model use o200k_base
CHATGPT_ENCODING = "o200k_base"

#Claude tokenizer soso count against the current claude.ai model
CLAUDE_COUNT_MODEL = "claude-sonnet-5-5"
#Claude tokens per o200k_base token. Claude's tokenizer isn't public, so estimateTokens multiplies the local
#count by this. Measured with scripts/calibrate_claude_tokens.py on 10/28/2026 (14 samples, 1.19-1.90 per prompt);
#re-run it when CLAUDE_COUNT_MODEL changes, and on real prompts once there are some
CLAUDE_TOKEN_RATIO = 1.48

#Claude models on the tokenizer used before Opus 4.7. Anthropic says the newer one counts the same text as roughly
#1x-1.35x as many tokens (about 30% more), so the local estimate for these divides that out. Not measured here:
#run scripts/calibrate_claude_tokens.py against one of them to replace it
LEGACY_TOKENIZER_MODELS = frozenset({"claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5", "claude-haiku-3"})
LEGACY_CLAUDE_TOKEN_RATIO = round(CLAUDE_TOKEN_RATIO / 1.3, 2)

#The model the person picked on the site they're prompting (the extension reads it off the page), for the run being
#counted. None when it couldn't be read, and everything counts and prices as before
promptModel: ContextVar[str | None] = ContextVar("promptModel", default=None)

@contextmanager
def countingFor(model: str | None) -> Iterator[None]:
    token = promptModel.set(model)
    try:
        yield
    finally:
        promptModel.reset(token)

#The model a Claude count is made with: the person's, when it's a Claude model config/prices.yaml lists (so nothing
#the page said is sent to the API unchecked), otherwise CLAUDE_COUNT_MODEL
def claudeCountModel() -> str:
    model = promptModel.get()
    return model if model and model.startswith("claude-") and model in loadPrices() else CLAUDE_COUNT_MODEL

def checkTarget(target: str):
    if target not in TARGETS:
        raise ValueError(f"Unknown target '{target}', expected one of {TARGETS}")

#Whether countTokens counts this target without an API call (ChatGPT's tokenizer is public; Claude's isn't)
def countsLocally(target: str) -> bool:
    checkTarget(target)
    return target == CHATGPT

#o200k_base count, no API call. The pipeline's thresholds are all set on this count, whatever the target (auditor.AuditResult)
@lru_cache(maxsize=1024)
def localTokenCount(text: str) -> int:
    return len(tiktoken.get_encoding(CHATGPT_ENCODING).encode(text))

#Tokens a rewrite saves on the local count, and that as a percent of the original. Every saving bar (the orchestrator's
#MIN_TOKENS_SAVED and the Auditor's MIN_REMOVABLE_TOKENS) is checked on this, never on the target's count
def localSaving(original: str, rewritten: str) -> tuple[int, float]:
    originalTokens = localTokenCount(original)
    saved = originalTokens - localTokenCount(rewritten)
    return saved, round(saved / originalTokens * 100, 2) if originalTokens else 0.0

"""
* @brief Counts the number of tokens in a text string, as the target LLM would.
* @post
* 1. An unknown target raises a ValueError.
* 2. Empty text returns 0 without any API call.
* 3. ChatGPT text is encoded locally with the o200k_base tokenizer.
* 4. Claude text is counted by Anthropic's count_tokens endpoint, with the person's model when it's known
*    (claudeCountModel); if that call fails, or there's no ANTHROPIC_API_KEY to make it with, estimateTokens is used instead.
*    Private values (agents/llm/redaction.py) are masked before the text is sent; the count is then adjusted for the
*    placeholders with local estimates, so it isn't exact.
* 5. Exact Claude counts are cached, so counting the same prompt twice (Auditor then
*    Optimizer) costs only one API call. A failed call isn't, so the next count tries again.
* 6. Use this for counts the user sees. Decisions use localTokenCount / localSaving.
"""
def countTokens(text: str, target: str = DEFAULT_TARGET) -> int:
    return countTokensWithSource(text, target)[0]

#countTokens, plus whether the count is exact: False when a Claude count is the local estimate (estimateTokens)
def countTokensWithSource(text: str, target: str = DEFAULT_TARGET) -> tuple[int, bool]:
    checkTarget(target)
    if not text:
        return 0, True
    if target == CLAUDE:
        #Without a key the SDK raises TypeError (not an APIError) before sending anything
        if not getattr(client, "api_key", None):
            return estimateTokens(text, target), False
        masked = redaction.maskText(text)
        model = claudeCountModel()
        try:
            if masked != text:
                adjustment = estimateTokens(text, target) - estimateTokens(masked, target)
                return max(countClaudeTokens(masked, model) + adjustment, 1), False
            return countClaudeTokens(text, model), True
        except APIError as error:
            logger.warning("Claude token count failed, using the local estimate: %s", error)
            return estimateTokens(text, target), False
    return estimateTokens(text, target), True

"""
* @brief Counts a prompt and its rewrite the same way, so what one saves is never an exact count minus an estimate.
* @post
* 1. Both are counted with countTokensWithSource. When both counts are exact, or both are estimates, they're returned.
* 2. When only one is exact (the API failed between the two calls, or only one text had private values masked),
*    both are estimated instead: an exact Claude count minus a 1.48x estimate can hide a real saving or invent one.
* 3. Use it for counts the person sees. Decisions use localSaving.
"""
def countPair(original: str, rewritten: str, target: str = DEFAULT_TARGET) -> tuple[int, int]:
    originalTokens, originalExact = countTokensWithSource(original, target)
    rewrittenTokens, rewrittenExact = countTokensWithSource(rewritten, target)
    if originalExact != rewrittenExact:
        return estimateTokens(original, target), estimateTokens(rewritten, target)
    return originalTokens, rewrittenTokens

"""
* @brief The counts shown for a rewrite: (originalTokens, optimizedTokens, tokensSaved, percentSaved).
* @post
* 1. With exact, the target's own counts (countPair), which can call the API for Claude. Without it, the local
*    estimates (estimateTokens), with no API call: for drafts and intermediate results nobody is shown.
* 2. tokensSaved is never negative, and percentSaved is 0 for an empty original.
"""
def savingCounts(original: str, rewritten: str, target: str = DEFAULT_TARGET,
                 exact: bool = True) -> tuple[int, int, int, float]:
    if exact:
        originalTokens, rewrittenTokens = countPair(original, rewritten, target)
    else:
        originalTokens, rewrittenTokens = estimateTokens(original, target), estimateTokens(rewritten, target)
    saved = max(originalTokens - rewrittenTokens, 0)
    percent = round(saved / originalTokens * 100, 2) if originalTokens else 0.0
    return originalTokens, rewrittenTokens, saved, percent

"""
* @brief Estimates tokens locally, for when the exact count isn't available.
* @post
* 1. An unknown target raises a ValueError, and empty text is 0.
* 2. ChatGPT counts are exact (o200k_base, same as countTokens).
* 3. Claude counts are the o200k_base count times CLAUDE_TOKEN_RATIO (at least 1), with no API call, or times
*    LEGACY_CLAUDE_TOKEN_RATIO when the person's model is on the older tokenizer (LEGACY_TOKENIZER_MODELS).
* 4. Not cached itself, since the ratio depends on the run's model; the o200k_base count it starts from is.
"""
def estimateTokens(text: str, target: str = DEFAULT_TARGET) -> int:
    checkTarget(target)
    if not text:
        return 0
    count = localTokenCount(text)
    if target == CHATGPT:
        return count
    ratio = LEGACY_CLAUDE_TOKEN_RATIO if claudeCountModel() in LEGACY_TOKENIZER_MODELS else CLAUDE_TOKEN_RATIO
    return max(round(count * ratio), 1)

"""
* @brief Counts tokens with Anthropic's count_tokens endpoint.
* @post
* 1. The text is sent as a single user message, counted with model.
* 2. The fixed message-framing overhead (that model's) is subtracted so only the
*    prompt's own tokens are returned.
* 3. Cached per text and model; an APIError (a timeout included) is raised and not cached.
"""
@lru_cache(maxsize=1024)
def countClaudeTokens(text: str, model: str = CLAUDE_COUNT_MODEL) -> int:
    return max(countClaudeMessage(text, model) - claudeMessageOverhead(model), 1)

def countClaudeMessage(text: str, model: str = CLAUDE_COUNT_MODEL) -> int:
    response = client.messages.count_tokens(
        model=model,
        messages=[{"role": "user", "content": text}],
    )
    return response.input_tokens

#count_tokens includes the user-turn wrapper; measure it once per model with a one-token message
@lru_cache(maxsize=32)
def claudeMessageOverhead(model: str = CLAUDE_COUNT_MODEL) -> int:
    return countClaudeMessage("a", model) - 1
