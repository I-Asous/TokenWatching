"""
Offline unit tests for the shared token counter
"""
from types import SimpleNamespace
import pytest
#anthropic 1.x is built on httpx2 and 0.x on httpx; build the fake request with whichever the SDK uses
try:
    import httpx2 as httpx
except ImportError:
    import httpx
from anthropic import APIConnectionError
from agents.llm import tokens

#Message framing the fake count_tokens endpoint adds around every prompt
FAKE_OVERHEAD = 7


#Fake Anthropic client whose count_tokens returns one token per word plus framing
class FakeMessages:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def count_tokens(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
        text = kwargs["messages"][0]["content"]
        return SimpleNamespace(input_tokens=len(text.split()) + FAKE_OVERHEAD)


#Every test starts with empty caches --> counts from one test can't leak in nother
@pytest.fixture(autouse=True)
def clearCaches():
    for cached in (tokens.countClaudeTokens, tokens.claudeMessageOverhead):
        cached.cache_clear()
    yield
    for cached in (tokens.countClaudeTokens, tokens.claudeMessageOverhead):
        cached.cache_clear()


@pytest.fixture
def fakeClient(monkeypatch):
    def install(fail=False):
        fake = SimpleNamespace(messages=FakeMessages(fail), api_key="fake-key")
        monkeypatch.setattr(tokens, "client", fake)
        return fake.messages
    return install

#ChatGPT = o200k_base
def test_countTokens_chatgpt_uses_o200k():
    text = "Write a short story about a dragon."
    expected = len(tokens.tiktoken.get_encoding("o200k_base").encode(text))
    assert tokens.countTokens(text, tokens.CHATGPT) == expected

#Empty text is zero tokens
def test_countTokens_empty_text(fakeClient):
    messages = fakeClient()
    assert tokens.countTokens("", tokens.CHATGPT) == 0
    assert tokens.countTokens("", tokens.CLAUDE) == 0
    assert messages.calls == []

#Claude counts come from count_tokens, minus the message framing overhead
def test_countTokens_claude_subtracts_overhead(fakeClient):
    messages = fakeClient()
    assert tokens.countTokens("Write a short story", tokens.CLAUDE) == 4
    assert messages.calls[0]["model"] == tokens.CLAUDE_COUNT_MODEL

#Counting the same prompt twice only calls the API once
def test_countTokens_claude_is_cached(fakeClient):
    messages = fakeClient()
    tokens.countTokens("Write a poem", tokens.CLAUDE)
    callsAfterFirst = len(messages.calls)
    tokens.countTokens("Write a poem", tokens.CLAUDE)
    assert len(messages.calls) == callsAfterFirst

#count_tokens fails so the local estimate is used instead of crashing EVERYTHING
def test_countTokens_claude_falls_back_on_api_error(fakeClient):
    fakeClient(fail=True)
    text = "Write a short story about a dragon."
    assert tokens.countTokens(text, tokens.CLAUDE) == tokens.estimateTokens(text, tokens.CLAUDE)

#No ANTHROPIC_API_KEY: the SDK would raise TypeError (not an APIError), so the estimate is used without a call
def test_countTokens_claude_without_key_uses_estimate(fakeClient):
    messages = fakeClient()
    tokens.client.api_key = None
    text = "Write a short story about a dragon."
    assert tokens.countTokensWithSource(text, tokens.CLAUDE) == (tokens.estimateTokens(text, tokens.CLAUDE), False)
    assert messages.calls == []

#countTokensWithSource says when a count is the local estimate instead of the target's own
def test_countTokensWithSource_marks_estimates(fakeClient):
    assert tokens.countTokensWithSource("Write a poem", tokens.CHATGPT)[1] is True
    fakeClient()
    assert tokens.countTokensWithSource("Write a short story", tokens.CLAUDE) == (4, True)
    fakeClient(fail=True)
    assert tokens.countTokensWithSource("Write a long story", tokens.CLAUDE)[1] is False

#ChatGPT estimates are exact, the same o200k_base count as countTokens
def test_estimateTokens_chatgpt_is_exact():
    text = "Write a short story about a dragon."
    assert tokens.estimateTokens(text, tokens.CHATGPT) == tokens.countTokens(text, tokens.CHATGPT)

#Claude estimates scale the local count by CLAUDE_TOKEN_RATIO and never call the API
def test_estimateTokens_claude_scales_local_count_without_api(fakeClient, monkeypatch):
    messages = fakeClient()
    monkeypatch.setattr(tokens, "CLAUDE_TOKEN_RATIO", 1.5)
    text = "Write a short story about a dragon."
    assert tokens.estimateTokens(text, tokens.CLAUDE) == round(tokens.localTokenCount(text) * 1.5)
    assert tokens.estimateTokens("", tokens.CLAUDE) == 0
    assert messages.calls == []

#A one-token text never rounds down to 0 tokens
def test_estimateTokens_claude_is_at_least_one(monkeypatch):
    monkeypatch.setattr(tokens, "CLAUDE_TOKEN_RATIO", 0.1)
    assert tokens.estimateTokens("hi", tokens.CLAUDE) == 1

def test_estimateTokens_unknown_target():
    with pytest.raises(ValueError):
        tokens.estimateTokens("hi", "gemini")

#unknown target is rejected
def test_countTokens_unknown_target():
    with pytest.raises(ValueError):
        tokens.countTokens("hi", "gemini")

#A failed Claude count falls back to the estimate without caching it, so the next count tries the API again
def test_countTokens_claude_failure_is_not_cached(fakeClient):
    failing = fakeClient(fail=True)
    assert tokens.countTokens("Write a short story", tokens.CLAUDE) == tokens.estimateTokens("Write a short story", tokens.CLAUDE)
    working = fakeClient()
    assert tokens.countTokens("Write a short story", tokens.CLAUDE) == 4
    assert failing.calls and working.calls

#The count is only displayed, so it gives up fast and isn't retried: the local estimate stands in
def test_count_client_does_not_wait():
    assert tokens.client.timeout == tokens.COUNT_TIMEOUT_SECONDS
    assert tokens.client.max_retries == 0

#localSaving: tokens cut on the local count, and the percent of the original
def test_localSaving():
    assert tokens.localSaving("", "") == (0, 0.0)
    saved, percent = tokens.localSaving("Please write a poem.", "Write a poem.")
    assert saved == tokens.localTokenCount("Please write a poem.") - tokens.localTokenCount("Write a poem.")
    assert percent == round(saved / tokens.localTokenCount("Please write a poem.") * 100, 2)


#A prompt and its rewrite are counted the same way: both exact when the API answers for both
def test_countPair_counts_both_exactly(fakeClient):
    fakeClient()
    assert tokens.countPair("Please write a short story", "Write a short story", tokens.CLAUDE) == (5, 4)

#When the API fails for one of the two, both are estimated: an exact count minus a 1.48x estimate would show a
#saving that isn't there (here the estimate of the shorter rewrite is higher than the original's exact count)
def test_countPair_never_mixes_exact_and_estimated(fakeClient, monkeypatch):
    fakeClient()
    original, rewrite = "Please write a short story", "Write a short story"
    tokens.countTokens(original, tokens.CLAUDE)
    monkeypatch.setattr(tokens.client.messages, "fail", True)
    assert tokens.countPair(original, rewrite, tokens.CLAUDE) == (tokens.estimateTokens(original, tokens.CLAUDE),
                                                                  tokens.estimateTokens(rewrite, tokens.CLAUDE))

#Without exact, savingCounts makes no API call; the saving is never negative
def test_savingCounts(fakeClient):
    messages = fakeClient()
    original, rewrite = "Please write a short story", "Write a short story"
    estimated = tokens.savingCounts(original, rewrite, tokens.CLAUDE, exact=False)
    assert messages.calls == []
    assert estimated[:2] == (tokens.estimateTokens(original, tokens.CLAUDE), tokens.estimateTokens(rewrite, tokens.CLAUDE))
    assert tokens.savingCounts(original, rewrite, tokens.CLAUDE) == (5, 4, 1, 20.0)
    assert tokens.savingCounts(rewrite, original, tokens.CHATGPT)[2:] == (0, 0.0)

def test_countsLocally():
    assert tokens.countsLocally(tokens.CHATGPT) is True
    assert tokens.countsLocally(tokens.CLAUDE) is False
    with pytest.raises(ValueError):
        tokens.countsLocally("gemini")

#A Claude prompt is counted with the model the person picked, when config/prices.yaml lists it
def test_claude_count_uses_the_picked_model(fakeClient):
    messages = fakeClient()
    with tokens.countingFor("claude-opus-5-5"):
        assert tokens.countTokens("Write a short story", tokens.CLAUDE) == 4
    assert {call["model"] for call in messages.calls} == {"claude-opus-5-5"}

#A model the price file doesn't list, or one from the other site, is never sent to the API: the default counts it
@pytest.mark.parametrize("model", [None, "claude-made-up-9", "gpt-5"])
def test_claude_count_falls_back_to_the_default_model(fakeClient, model):
    messages = fakeClient()
    with tokens.countingFor(model):
        tokens.countTokens("Write a short story", tokens.CLAUDE)
    assert {call["model"] for call in messages.calls} == {tokens.CLAUDE_COUNT_MODEL}

#The same text is counted once per model: each model's count is cached on its own
def test_claude_count_is_cached_per_model(fakeClient):
    messages = fakeClient()
    for model in ("claude-opus-5-5", "claude-sonnet-4-6", "claude-opus-5-5"):
        with tokens.countingFor(model):
            tokens.countTokens("Write a poem", tokens.CLAUDE)
    counted = [call["model"] for call in messages.calls if call["messages"][0]["content"] == "Write a poem"]
    assert counted == ["claude-opus-5-5", "claude-sonnet-4-6"]

#The local estimate divides out the newer tokenizer for a model on the older one; ChatGPT ignores the model
def test_estimate_follows_the_picked_models_tokenizer():
    text = "Write a short story about a dragon who learns to read, in about three hundred words."
    local = tokens.localTokenCount(text)
    assert tokens.estimateTokens(text, tokens.CLAUDE) == round(local * tokens.CLAUDE_TOKEN_RATIO)
    with tokens.countingFor("claude-sonnet-4-6"):
        assert tokens.estimateTokens(text, tokens.CLAUDE) == round(local * tokens.LEGACY_CLAUDE_TOKEN_RATIO)
    with tokens.countingFor("claude-opus-5-5"):
        assert tokens.estimateTokens(text, tokens.CLAUDE) == round(local * tokens.CLAUDE_TOKEN_RATIO)
        assert tokens.estimateTokens(text, tokens.CHATGPT) == local
    assert tokens.promptModel.get() is None
