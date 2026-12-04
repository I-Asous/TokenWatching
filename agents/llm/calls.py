import time
import logging
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from anthropic import APIError

from agents.llm import redaction
from agents.observability.tracing import llmSpan
from agents.paths import CONFIG_DIR

logger = logging.getLogger(__name__)

PRICES_FILE = CONFIG_DIR / "prices.yaml"
#The call was billed, but its reply can't be used (the agent falls back or raises), so it's recorded as failed
UNUSABLE_STOP_REASONS = ("refusal", "max_tokens")

runApiKey: ContextVar[str | None] = ContextVar("runApiKey", default=None)

#How long the Optimizer's and the Validator's fixed prefixes (system prompt, and the Optimizer's tools) stay cached.
#Prompt caches are isolated per workspace, and every paid call runs on the person's own key (runApiKey), so an entry
#is only ever read by that person's next call, never by other people's traffic (the evals ran on one shared key,
#which is why phase9 read 894k cached tokens for 38k written). A 1-hour write costs 2x the input price and a 5-minute
#one 1.25x, so the 1-hour TTL only pays when the person's next call is 5 to 60 minutes away:
#- a first send: most people send it and leave, so the 5-minute entry costs less to write
#- in a conversation: they reply after reading the last answer, often more than 5 minutes later, and every reply
#  is another call, so the 1-hour entry is read more than once
#Check per-user cache reads against writes in the llm_call table before changing either
FIRST_SEND_CACHE_TTL = "5m"
CHAT_CACHE_TTL = "1h"

def promptCacheTtl(inConversation: bool) -> str:
    return CHAT_CACHE_TTL if inConversation else FIRST_SEND_CACHE_TTL

#One API request an agent made, for OrchestrationHooks.saveLLMCall. Failed requests are recorded too
@dataclass
class LLMCall:
    agent: str #"optimizer" or "validator"
    model: str
    #Every input token sent, cache reads and writes included. cost prices each kind at its own rate
    inputTokens: int | None = None
    outputTokens: int | None = None
    cacheReadTokens: int = 0
    cacheWriteTokens: int = 0
    #USD, from config/prices.yaml. None for a model the file has no price for, or a call that raised
    cost: float | None = None
    latencyMs: int = 0
    succeeded: bool = True
    error: str | None = None
    #The exception's class name for a request that raised ("AuthenticationError"), None otherwise
    errorType: str | None = None
    stopReason: str | None = None
    #The response's usage as USAGE_KEYS counts (cache writes split by TTL), empty for a request that raised. The eval
    #(scripts/eval_baseline.py) prices and reprices runs from these, so it records calls from saveLLMCall instead of
    #wrapping the agents' clients: createMessage sends on a copy of the client (budgetedClient, with_options) that a
    #wrapper on the original never sees
    usage: dict[str, int] = field(default_factory=dict)

OnCall = Callable[[LLMCall], None]

"""
* @brief Turns config/prices.yaml into a USD price per token for each usage field the API reports.
* @post
* 1. Cache reads are the input price less cache_read_discount, 5-minute cache writes the input price times
*    cache_write_multiplier, and 1-hour writes (the Optimizer's system prompt) times cache_write_1h_multiplier.
* 2. The eval (scripts/eval_baseline.py) prices its runs with this too, so both agree on what a call cost.
"""
def tokenPrices(config: dict) -> dict[str, dict[str, float]]:
    modifiers = config["modifiers"]
    prices = {}
    for model, price in config["models"].items():
        inputPrice = price["input"] / 1_000_000
        prices[model] = {
            "input_tokens": inputPrice,
            "output_tokens": price["output"] / 1_000_000,
            "cache_read_input_tokens": inputPrice * (1 - modifiers["cache_read_discount"]),
            "cache_creation_input_tokens": inputPrice * modifiers["cache_write_multiplier"],
            "cache_creation_1h_input_tokens": inputPrice * modifiers["cache_write_1h_multiplier"],
        }
    return prices

#The usage fields a call is priced by (tokenPrices). cache_creation_input_tokens is the 5-minute writes only here:
#the API's total is split by TTL (usageCounts), since a 1-hour write costs more
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
              "cache_creation_1h_input_tokens")

#A response's usage as USAGE_KEYS counts. The API reports cache writes as one total plus a per-TTL breakdown
#(usage.cache_creation); without the breakdown every write counts as a 5-minute one
def usageCounts(usage) -> dict[str, int]:
    written = getattr(usage, "cache_creation_input_tokens", None) or 0
    oneHour = min(getattr(getattr(usage, "cache_creation", None), "ephemeral_1h_input_tokens", None) or 0, written)
    return {
        "input_tokens": getattr(usage, "input_tokens", None) or 0,
        "output_tokens": getattr(usage, "output_tokens", None) or 0,
        "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", None) or 0,
        "cache_creation_input_tokens": written - oneHour,
        "cache_creation_1h_input_tokens": oneHour,
    }

#Read once per process. A missing or broken file leaves costs unset instead of failing the run
@lru_cache(maxsize=1)
def loadPrices(path: Path = PRICES_FILE) -> dict[str, dict[str, float]]:
    try:
        return tokenPrices(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, KeyError, TypeError) as error:
        logger.warning("Couldn't load prices from %s, LLM call costs won't be recorded: %s", path, error)
        return {}

"""
* @brief The USD price of one prompt token, for what a prompt costs to send when the person hasn't set their own rate.
* @post
* 1. It's the input price of config/prices.yaml's saved_token_model, which stands in for the model the person is
*    prompting. The eval (scripts/eval_baseline.py) values a saved token at the same price, so a prompt's cost and
*    the value of the tokens cut from it agree.
* 2. Read once per process. A missing or broken file returns None (logged), and the caller decides what to show.
"""
@lru_cache(maxsize=1)
def promptTokenPrice(path: Path = PRICES_FILE) -> float | None:
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        return config["models"][config["saved_token_model"]]["input"] / 1_000_000
    except (OSError, yaml.YAMLError, KeyError, TypeError) as error:
        logger.warning("Couldn't load the prompt token price from %s: %s", path, error)
        return None

#The USD price of one input token on model (config/prices.yaml); None for no model or one the file doesn't list
def modelInputPrice(model: str | None) -> float | None:
    price = loadPrices().get(model) if model else None
    return price["input_tokens"] if price else None

def elapsedMs(started: float) -> int:
    return round((time.monotonic() - started) * 1000)

#Fewer seconds than this left before the run's deadline and no new request is started: an Optimizer turn takes
#~2 s at p50 (phase11), so one started later would most likely time out after being billed
MIN_SECONDS_FOR_A_CALL = 2.0

#The run's budget was used up before a request could start. Raised instead of sending it, and handled like a failed
#call: the orchestrator falls back to the free result (runPipeline), so the person never waits past the deadline
class BudgetExhausted(Exception):
    pass

"""
* @brief What one pipeline run may spend on API requests: wall-clock time, requests and dollars.
* @post
* 1. check() raises BudgetExhausted when the deadline is under MIN_SECONDS_FOR_A_CALL away, maxCalls requests were
*    made, or maxCostUsd was spent. None for any limit turns it off.
* 2. record() counts a request and what it cost (a failed one costs 0 but still counts).
* 3. timeoutFor() is the client timeout a request may use: never past the deadline. When the SDK's retries could
*    carry it past the deadline, they're turned off for that request.
* 4. Set for a run with runBudget (runPipeline does); createMessage checks and records it on every request, so the
*    Optimizer's loop, the Validator, its retry and any later step are all bounded in one place.
"""
@dataclass
class RunBudget:
    deadline: float | None = None #time.monotonic() value
    maxCalls: int | None = None
    maxCostUsd: float | None = None
    calls: int = 0
    costUsd: float = 0.0

    @staticmethod
    def start(seconds: float | None, maxCalls: int | None = None, maxCostUsd: float | None = None) -> "RunBudget":
        return RunBudget(None if seconds is None else time.monotonic() + seconds, maxCalls, maxCostUsd)

    def remaining(self) -> float | None:
        return None if self.deadline is None else self.deadline - time.monotonic()

    def check(self, agent: str):
        left = self.remaining()
        if left is not None and left < MIN_SECONDS_FOR_A_CALL:
            raise BudgetExhausted(f"{agent} call not started: {max(left, 0):.1f} s left before the run's deadline")
        if self.maxCalls is not None and self.calls >= self.maxCalls:
            raise BudgetExhausted(f"{agent} call not started: the run already made {self.calls} API calls")
        if self.maxCostUsd is not None and self.costUsd >= self.maxCostUsd:
            raise BudgetExhausted(f"{agent} call not started: the run already spent ${self.costUsd:.5f}")

    def record(self, cost: float | None):
        self.calls += 1
        self.costUsd += cost or 0.0

    #(timeout, max_retries) for a request on a client with these settings, or None to leave them as they are
    def timeoutFor(self, timeout, maxRetries: int) -> tuple[float, int] | None:
        left = self.remaining()
        if left is None:
            return None
        seconds = min(timeout, left) if isinstance(timeout, (int, float)) else left
        return seconds, maxRetries if seconds * (maxRetries + 1) <= left else 0

currentBudget: ContextVar[RunBudget | None] = ContextVar("currentBudget", default=None)

#Sets budget for everything run inside the block (one pipeline run)
@contextmanager
def runBudget(budget: RunBudget | None):
    token = currentBudget.set(budget)
    try:
        yield budget
    finally:
        currentBudget.reset(token)

#The client to send one request with under the run's budget: its timeout cut to the deadline (RunBudget.timeoutFor)
def budgetedClient(client, budget: RunBudget | None):
    if budget is None:
        return client
    limits = budget.timeoutFor(getattr(client, "timeout", None), getattr(client, "max_retries", 0) or 0)
    if limits is None or not hasattr(client, "with_options"):
        return client
    timeout, maxRetries = limits
    return client.with_options(timeout=timeout, max_retries=maxRetries)

#The record for a request that returned: its usage, priced, and whether the reply is usable
def callFromResponse(agent: str, model: str, response, latencyMs: int) -> LLMCall:
    counts = usageCounts(getattr(response, "usage", None))
    written = counts["cache_creation_input_tokens"] + counts["cache_creation_1h_input_tokens"]
    price = loadPrices().get(model)
    succeeded = response.stop_reason not in UNUSABLE_STOP_REASONS
    return LLMCall(
        agent=agent,
        model=model,
        inputTokens=counts["input_tokens"] + counts["cache_read_input_tokens"] + written,
        outputTokens=counts["output_tokens"],
        cacheReadTokens=counts["cache_read_input_tokens"],
        cacheWriteTokens=written,
        cost=sum(price[key] * count for key, count in counts.items()) if price else None,
        latencyMs=latencyMs,
        succeeded=succeeded,
        error=None if succeeded else f"stop reason: {response.stop_reason}",
        stopReason=response.stop_reason,
        usage=counts,
    )

"""
* @brief Sends one Messages API request for an agent and reports it to onCall.
* @post
* 1. client.messages.create(**request) runs as is, and its response is returned unchanged.
* 2. With onCall, the request is reported once it returns: its tokens, cost and latency, and succeeded is
*    False when the reply was refused or cut off (UNUSABLE_STOP_REASONS), since it was billed anyway.
* 3. A request that raises an APIError (a timeout included) is reported as failed, with no tokens or cost,
*    and the error is re-raised for the agent's caller to handle.
* 4. Without onCall, nothing is measured, so callers and tests that don't record calls work as before.
* 5. With runApiKey set, the request is sent with that key instead of the client's own (a copy of the client).
* 6. With local tracing on (agents/observability/tracing.py), the request and its reply (or error) are recorded as an "llm" span.
* 7. Inside a redaction session (runPipeline's, agents/llm/redaction.py), private values are masked in what's sent and
*    restored in the reply's text and tool calls before it's returned. The trace records what was actually sent and
*    received: the masked versions.
* 8. Under a run budget (runBudget), a request the budget can't cover raises BudgetExhausted before anything is sent,
*    the request's timeout never runs past the deadline, and every request is counted with its cost, failed ones too.
"""
def createMessage(client, agent: str, onCall: OnCall | None, **request):
    budget = currentBudget.get()
    if budget is not None:
        budget.check(agent)
    if apiKey := runApiKey.get():
        client = client.with_options(api_key=apiKey)
    client = budgetedClient(client, budget)
    redactor = redaction.current()
    sent = redactor.maskRequest(request) if redactor else request
    started = time.monotonic()
    try:
        #With local tracing on, the request and reply are recorded as an "llm" span (agents/observability/tracing.py)
        with llmSpan(agent, sent) as span:
            response = client.messages.create(**sent)
            span.outputs = response
    except APIError as error:
        if budget is not None:
            budget.record(0.0)
        if onCall:
            onCall(LLMCall(agent=agent, model=request["model"], latencyMs=elapsedMs(started),
                           succeeded=False, error=str(error), errorType=type(error).__name__))
        raise
    if budget is not None or onCall:
        call = callFromResponse(agent, request["model"], response, elapsedMs(started))
        if budget is not None:
            budget.record(call.cost)
        if onCall:
            onCall(call)
    if redactor:
        redactor.unmaskResponse(response)
    return response
