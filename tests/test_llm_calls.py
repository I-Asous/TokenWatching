"""
Offline tests for the LLM call records the agents report (agents/llm/calls.py)
"""
from types import SimpleNamespace
import pytest
#anthropic 1.x is built on httpx2 and 0.x on httpx; build the fake request with whichever the SDK uses
try:
    import httpx2 as httpx
except ImportError:
    import httpx
from anthropic import APIConnectionError
from agents.rewrite import optimizer
from agents.validate import validator
from agents.llm.calls import (createMessage, loadPrices, runApiKey, tokenPrices, RunBudget, runBudget, BudgetExhausted,
                              MIN_SECONDS_FOR_A_CALL)

MODEL = "claude-haiku-5-5"


def usage(inputTokens=0, outputTokens=0, cacheRead=0, cacheWrite=0):
    return SimpleNamespace(input_tokens=inputTokens, output_tokens=outputTokens,
                           cache_read_input_tokens=cacheRead, cache_creation_input_tokens=cacheWrite)

#A client whose messages.create records each request and returns response, or raises error
def fakeClient(response=None, error=None):
    requests = []
    def create(**kwargs):
        requests.append(kwargs)
        if error:
            raise error
        return response
    return SimpleNamespace(messages=SimpleNamespace(create=create)), requests

#Cache reads cost the input price less the discount, cache writes the input price times the multiplier for their TTL
def test_tokenPrices_applies_cache_modifiers():
    config = {"models": {"m": {"input": 2.0, "output": 10.0}},
              "modifiers": {"cache_read_discount": 0.9, "cache_write_multiplier": 1.25, "cache_write_1h_multiplier": 2.0}}
    prices = tokenPrices(config)["m"]
    assert prices["input_tokens"] == pytest.approx(2 / 1_000_000)
    assert prices["output_tokens"] == pytest.approx(10 / 1_000_000)
    assert prices["cache_read_input_tokens"] == pytest.approx(0.2 / 1_000_000)
    assert prices["cache_creation_input_tokens"] == pytest.approx(2.5 / 1_000_000)
    assert prices["cache_creation_1h_input_tokens"] == pytest.approx(4 / 1_000_000)

#Both agents' models have a price, so their calls get a cost
def test_loadPrices_prices_the_agents_models():
    prices = loadPrices()
    assert optimizer.OPTIMIZER_MODEL in prices and validator.VALIDATOR_MODEL in prices

#A missing price file leaves costs unset instead of failing the run
def test_loadPrices_missing_file(tmp_path):
    assert loadPrices(tmp_path / "missing.yaml") == {}

#A call that returns is reported with its tokens (cache reads and writes in the input total), cost and latency,
#and the response comes back unchanged
def test_createMessage_reports_usage_and_cost():
    response = SimpleNamespace(stop_reason="end_turn", usage=usage(100, 20, cacheRead=1000, cacheWrite=50))
    client, requests = fakeClient(response)
    calls = []
    assert createMessage(client, "validator", calls.append, model=MODEL, max_tokens=10) is response

    assert requests == [{"model": MODEL, "max_tokens": 10}]
    [call] = calls
    assert (call.agent, call.model, call.succeeded, call.error) == ("validator", MODEL, True, None)
    assert (call.inputTokens, call.outputTokens) == (1150, 20)
    assert (call.cacheReadTokens, call.cacheWriteTokens) == (1000, 50)
    price = loadPrices()[MODEL]
    assert call.cost == pytest.approx(100 * price["input_tokens"] + 20 * price["output_tokens"]
                                      + 1000 * price["cache_read_input_tokens"]
                                      + 50 * price["cache_creation_input_tokens"])
    assert call.latencyMs >= 0

#1-hour cache writes (the Optimizer's system prompt) are priced at the 1-hour rate, the rest of the writes at the
#5-minute one; both count as cache writes and input
def test_createMessage_prices_one_hour_cache_writes():
    written = usage(10, 5, cacheWrite=300)
    written.cache_creation = SimpleNamespace(ephemeral_5m_input_tokens=100, ephemeral_1h_input_tokens=200)
    client, _ = fakeClient(SimpleNamespace(stop_reason="end_turn", usage=written))
    calls = []
    createMessage(client, "optimizer", calls.append, model=MODEL, max_tokens=10)

    [call] = calls
    assert (call.inputTokens, call.cacheWriteTokens) == (310, 300)
    price = loadPrices()[MODEL]
    assert price["cache_creation_1h_input_tokens"] > price["cache_creation_input_tokens"]
    assert call.cost == pytest.approx(10 * price["input_tokens"] + 5 * price["output_tokens"]
                                      + 100 * price["cache_creation_input_tokens"]
                                      + 200 * price["cache_creation_1h_input_tokens"])

#A refused or cut-off reply was still billed, so its tokens are kept, but it's marked failed
@pytest.mark.parametrize("stopReason", ["refusal", "max_tokens"])
def test_createMessage_unusable_reply_is_failed(stopReason):
    client, _ = fakeClient(SimpleNamespace(stop_reason=stopReason, usage=usage(10, 5)))
    calls = []
    createMessage(client, "optimizer", calls.append, model=MODEL)
    assert calls[0].succeeded is False and calls[0].error == f"stop reason: {stopReason}"
    assert calls[0].inputTokens == 10 and calls[0].cost is not None

#A model with no price in the file is recorded without a cost
def test_createMessage_unknown_model_has_no_cost():
    client, _ = fakeClient(SimpleNamespace(stop_reason="end_turn", usage=usage(10, 5)))
    calls = []
    createMessage(client, "optimizer", calls.append, model="no-such-model")
    assert calls[0].cost is None and calls[0].inputTokens == 10

#A request that raises is reported as failed with no tokens, and the error still reaches the caller
def test_createMessage_api_error_is_reported_and_raised():
    error = APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    client, _ = fakeClient(error=error)
    calls = []
    with pytest.raises(APIConnectionError):
        createMessage(client, "validator", calls.append, model=MODEL)
    [call] = calls
    assert call.succeeded is False and call.error == str(error)
    assert call.inputTokens is None and call.cost is None

#Without onCall nothing is measured, so a response without usage is fine
def test_createMessage_without_onCall():
    response = SimpleNamespace(stop_reason="end_turn")
    client, _ = fakeClient(response)
    assert createMessage(client, "optimizer", None, model=MODEL) is response

#The Validator reports its request through validatePrompt's onCall
def test_validatePrompt_reports_its_call(monkeypatch):
    reply = SimpleNamespace(type="text", text='{"lost": [], "reason": "Same request."}')
    response = SimpleNamespace(stop_reason="end_turn", content=[reply], usage=usage(200, 30))
    client, _ = fakeClient(response)
    monkeypatch.setattr(validator, "client", client)
    calls = []
    result = validator.validatePrompt("Please write a poem.", "Write a poem.", onCall=calls.append)

    assert result.passed is True
    assert [(call.agent, call.model, call.inputTokens) for call in calls] == [
        ("validator", validator.VALIDATOR_MODEL, 200)]

#The Optimizer reports every turn of its tool loop, not just the last. Each turn here submits an edit that can't be
#applied, so it's refused until the same refusal ends the run (optimizer.MAX_REFUSALS_OF_A_KIND)
def test_optimizePrompt_reports_each_turn(monkeypatch):
    unusable = SimpleNamespace(type="tool_use", id="toolu_1", name=optimizer.SUBMIT_TOOL,
                               input={"edits": [{"sentence": 9, "op": "delete", "find": "", "replaceWith": ""}]})
    response = SimpleNamespace(stop_reason="tool_use", content=[unusable], usage=usage(50, 10))
    client, requests = fakeClient(response)
    monkeypatch.setattr(optimizer, "client", client)
    calls = []
    optimizer.optimizePrompt("Please write a poem about the sea.", [], onCall=calls.append)

    assert len(calls) == len(requests) == optimizer.MAX_REFUSALS_OF_A_KIND > 1
    assert {call.agent for call in calls} == {"optimizer"}

#With runApiKey set (the backend does it for one user's run) the request goes out on a copy of the client with
#that key; without it, the client is used as is (evals, scripts, tests)
def test_createMessage_uses_the_runs_api_key():
    response = SimpleNamespace(stop_reason="end_turn", usage=usage())
    serverClient, serverRequests = fakeClient(response)
    userClient, userRequests = fakeClient(response)
    keys = []
    serverClient.with_options = lambda api_key: keys.append(api_key) or userClient

    token = runApiKey.set("sk-ant-user")
    try:
        createMessage(serverClient, "optimizer", None, model=MODEL, max_tokens=10)
    finally:
        runApiKey.reset(token)
    createMessage(serverClient, "optimizer", None, model=MODEL, max_tokens=10)

    assert keys == ["sk-ant-user"]
    assert len(userRequests) == 1 and len(serverRequests) == 1


#A request the run's budget can't cover is never sent: past the deadline, or once the call or cost cap is reached
def test_budget_stops_a_request_before_it_is_sent():
    response = SimpleNamespace(stop_reason="end_turn", usage=usage(100, 20))
    client, requests = fakeClient(response)
    with runBudget(RunBudget.start(MIN_SECONDS_FOR_A_CALL / 2)):
        with pytest.raises(BudgetExhausted):
            createMessage(client, "optimizer", None, model=MODEL, max_tokens=10)
    assert requests == []

    with runBudget(RunBudget.start(None, maxCalls=1)) as budget:
        createMessage(client, "optimizer", None, model=MODEL, max_tokens=10)
        with pytest.raises(BudgetExhausted):
            createMessage(client, "validator", None, model=MODEL, max_tokens=10)
    assert len(requests) == 1 and budget.calls == 1 and budget.costUsd > 0

    with runBudget(RunBudget.start(None, maxCostUsd=budget.costUsd / 2)):
        createMessage(client, "optimizer", None, model=MODEL, max_tokens=10)
        with pytest.raises(BudgetExhausted):
            createMessage(client, "optimizer", None, model=MODEL, max_tokens=10)

#A failed request still counts toward the budget's calls
def test_budget_counts_failed_requests():
    client, _ = fakeClient(error=APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com")))
    with runBudget(RunBudget.start(None, maxCalls=5)) as budget:
        with pytest.raises(APIConnectionError):
            createMessage(client, "optimizer", None, model=MODEL, max_tokens=10)
    assert budget.calls == 1 and budget.costUsd == 0

#A request's timeout never runs past the deadline, and the SDK's retries are off when they could
def test_budget_caps_the_request_timeout():
    response = SimpleNamespace(stop_reason="end_turn", usage=usage(1, 1))
    options = []
    class Client:
        timeout, max_retries = 15.0, 1
        messages = SimpleNamespace(create=lambda **kwargs: response)
        def with_options(self, **kwargs):
            options.append(kwargs)
            return self
    with runBudget(RunBudget.start(6.0)):
        createMessage(Client(), "optimizer", None, model=MODEL, max_tokens=10)
    [chosen] = options
    assert 5.0 < chosen["timeout"] <= 6.0 and chosen["max_retries"] == 0
    options.clear()
    with runBudget(RunBudget.start(60.0)):
        createMessage(Client(), "optimizer", None, model=MODEL, max_tokens=10)
    assert options == [{"timeout": 15.0, "max_retries": 1}]
    #Without a budget nothing changes
    createMessage(Client(), "optimizer", None, model=MODEL, max_tokens=10)
    assert len(options) == 1
