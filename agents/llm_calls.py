import time
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from anthropic import APIError

logger = logging.getLogger(__name__)

PRICES_FILE = Path(__file__).resolve().parent.parent / "config" / "prices.yaml"
#The call was billed, but its reply can't be used (the agent falls back or raises), so it's recorded as failed
UNUSABLE_STOP_REASONS = ("refusal", "max_tokens")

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

OnCall = Callable[[LLMCall], None]

"""
* @brief Turns config/prices.yaml into a USD price per token for each usage field the API reports.
* @post
* 1. Cache reads are the input price less cache_read_discount, cache writes the input price times
*    cache_write_multiplier (the agents use the 5-minute cache).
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
        }
    return prices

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

def elapsedMs(started: float) -> int:
    return round((time.monotonic() - started) * 1000)

#The record for a request that returned: its usage, priced, and whether the reply is usable
def callFromResponse(agent: str, model: str, response, latencyMs: int) -> LLMCall:
    usage = response.usage
    counts = {
        "input_tokens": usage.input_tokens or 0,
        "output_tokens": usage.output_tokens or 0,
        "cache_read_input_tokens": usage.cache_read_input_tokens or 0,
        "cache_creation_input_tokens": usage.cache_creation_input_tokens or 0,
    }
    price = loadPrices().get(model)
    succeeded = response.stop_reason not in UNUSABLE_STOP_REASONS
    return LLMCall(
        agent=agent,
        model=model,
        inputTokens=(counts["input_tokens"] + counts["cache_read_input_tokens"]
                     + counts["cache_creation_input_tokens"]),
        outputTokens=counts["output_tokens"],
        cacheReadTokens=counts["cache_read_input_tokens"],
        cacheWriteTokens=counts["cache_creation_input_tokens"],
        cost=sum(price[key] * count for key, count in counts.items()) if price else None,
        latencyMs=latencyMs,
        succeeded=succeeded,
        error=None if succeeded else f"stop reason: {response.stop_reason}",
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
"""
def createMessage(client, agent: str, onCall: OnCall | None, **request):
    started = time.monotonic()
    try:
        response = client.messages.create(**request)
    except APIError as error:
        if onCall:
            onCall(LLMCall(agent=agent, model=request["model"], latencyMs=elapsedMs(started),
                           succeeded=False, error=str(error)))
        raise
    if onCall:
        onCall(callFromResponse(agent, request["model"], response, elapsedMs(started)))
    return response
