"""
Offline tests for the MCP server (mcp_server/server.py), through the SDK's in-process client. The free tools run the
real local pipeline; clarify_prompt's pipeline run is faked, so no API call is made
"""
import os

import anyio
import pytest
from mcp import Client

from agents.llm import tokens
from agents.audit.auditor import AuditResult
from agents.llm.calls import LLMCall
from agents.pipeline.results import OrchestrationResult
from mcp_server import server

PADDED = "Hi there! Could you please kindly write me a short poem about cats? Thank you so much!"


#Opens a client on the server, runs the session's calls, and returns what they returned
def withClient(calls):
    async def go():
        async with Client(server.mcp) as client:
            return await calls(client)
    return anyio.run(go)


def callTool(name, arguments, progress=None):
    return withClient(lambda client: client.call_tool(name, arguments, progress_callback=progress))


def test_lists_four_tools_with_annotations():
    tools = {tool.name: tool for tool in withClient(lambda client: client.list_tools()).tools}
    assert set(tools) == {"count_tokens", "audit_prompt", "clean_prompt", "clarify_prompt"}
    for name in ("count_tokens", "audit_prompt", "clean_prompt"):
        assert tools[name].annotations.read_only_hint is True
        assert tools[name].annotations.open_world_hint is False
    #Paid calls: not read-only, so clients ask before running it
    assert tools["clarify_prompt"].annotations.read_only_hint is False
    assert tools["clarify_prompt"].annotations.open_world_hint is True
    assert tools["clean_prompt"].input_schema["properties"]["target"]["enum"] == ["chatgpt", "claude"]
    assert tools["clean_prompt"].output_schema is not None


def test_count_tokens_chatgpt_is_exact():
    result = callTool("count_tokens", {"text": PADDED, "target": "chatgpt"})
    assert not result.is_error
    assert result.structured_content["tokens"] == tokens.countTokens(PADDED, tokens.CHATGPT)
    assert result.structured_content["exact"] is True


def test_count_tokens_claude_without_key_is_an_estimate(monkeypatch):
    monkeypatch.setattr(tokens.client, "api_key", None)
    result = callTool("count_tokens", {"text": PADDED, "target": "claude"})
    assert result.structured_content == {
        "tokens": tokens.estimateTokens(PADDED, tokens.CLAUDE),
        "estimatedCostUsd": pytest.approx(result.structured_content["estimatedCostUsd"]),
        "exact": False,
    }


def test_unknown_target_is_a_tool_error():
    result = callTool("count_tokens", {"text": "hi", "target": "gemini"})
    assert result.is_error
    assert "chatgpt" in result.content[0].text


def test_too_long_prompt_is_rejected():
    result = callTool("clean_prompt", {"prompt": "word " * server.MAX_PROMPT_CHARS})
    assert result.is_error


def test_audit_prompt_finds_filler():
    result = callTool("audit_prompt", {"prompt": PADDED})
    assert not result.is_error
    audit = result.structured_content
    assert audit["tokens"] > 0
    assert any(finding["cuttable"] for finding in audit["findings"])
    assert audit["removableTokens"] > 0
    assert audit["vagueness"]["level"] in ("clear", "somewhat vague", "vague")


def test_clean_prompt_cuts_filler_for_free(monkeypatch):
    #The free path must not reach an agent
    monkeypatch.setattr("agents.pipeline.orchestrator.optimizePrompt", lambda *a, **k: pytest.fail("Optimizer called"))
    result = callTool("clean_prompt", {"prompt": PADDED})
    cleanup = result.structured_content
    assert cleanup["changed"] is True
    assert cleanup["tokensSaved"] > 0
    assert len(cleanup["finalPrompt"]) < len(PADDED)
    assert "cats" in cleanup["finalPrompt"]


#Stands in for runPipeline: reports stages and calls through the hook the way the real one does
def fakeRun(result, calls=()):
    seen = {}

    def run(prompt, target, hook=None, conversation=None, llm=True, freeResultShown=False, **_):
        seen.update(prompt=prompt, target=target, conversation=conversation, llm=llm, freeResultShown=freeResultShown)
        for stage in ("auditing", "optimizing", "validating"):
            hook.updateStage(stage)
        for call in calls:
            hook.saveLLMCall(call)
        return result
    return run, seen


def orchestration(prompt, final, **fields):
    return OrchestrationResult(originalPrompt=prompt, finalPrompt=final, wasOptimized=final != prompt,
                               auditResult=AuditResult(token_count=20, localTokenCount=20, estimatedCost=0.0), **fields)


def test_clarify_prompt_returns_rewrite_cost_and_progress(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = [LLMCall(agent="optimizer", model="claude-haiku-5-5", cost=0.0004),
             LLMCall(agent="validator", model="claude-haiku-5-5", cost=0.0002)]
    run, seen = fakeRun(orchestration(PADDED, "Write a short poem about cats.", tokensSaved=12, percentSaved=60.0,
                                      changes=["cut filler"]), calls)
    monkeypatch.setattr(server, "runPipeline", run)
    stages = []

    async def progress(_value, _total, message):
        stages.append(message)

    result = callTool("clarify_prompt", {"prompt": PADDED, "target": "claude",
                                         "answers": [{"question": "How long?", "answer": "4 lines"}]}, progress)
    assert not result.is_error, result.content
    clarified = result.structured_content
    assert clarified["finalPrompt"] == "Write a short poem about cats."
    assert clarified["tokensSaved"] == 12
    assert clarified["llmCalls"] == 2
    assert clarified["costUsd"] == pytest.approx(0.0006)
    assert clarified["needsClarification"] is False
    #Called the way the backend calls it for "Make it clearer"
    assert seen["llm"] is True and seen["freeResultShown"] is True and seen["target"] == "claude"
    #The answers become a conversation that guides the rewrite, never text added to the prompt
    assert seen["prompt"] == PADDED
    assert [(message.role, message.content) for message in seen["conversation"]] == [
        ("assistant", "How long?"), ("user", "4 lines")]
    assert seen["conversation"][0].questions == ["How long?"]
    assert stages == ["auditing", "optimizing", "validating"]


def test_clarify_prompt_passes_questions_back(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    run, _ = fakeRun(orchestration(PADDED, PADDED, needsClarification=True, questions=["Which audience?"]))
    monkeypatch.setattr(server, "runPipeline", run)
    clarified = callTool("clarify_prompt", {"prompt": PADDED}).structured_content
    assert clarified["needsClarification"] is True
    assert clarified["questions"] == ["Which audience?"]
    assert clarified["changed"] is False


#A model with no price makes the run's cost unknown instead of understated
def test_clarify_prompt_cost_unknown_without_price(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    run, _ = fakeRun(orchestration(PADDED, PADDED), [LLMCall(agent="optimizer", model="unpriced", cost=None)])
    monkeypatch.setattr(server, "runPipeline", run)
    assert callTool("clarify_prompt", {"prompt": PADDED}).structured_content["costUsd"] is None


def test_clarify_prompt_without_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(server, "runPipeline", lambda *a, **k: pytest.fail("pipeline ran without a key"))
    result = callTool("clarify_prompt", {"prompt": PADDED})
    assert result.is_error
    assert "ANTHROPIC_API_KEY" in result.content[0].text


def test_tighten_this_prompt():
    prompt = withClient(lambda client: client.get_prompt("tighten_this", {"prompt": PADDED}))
    assert "clean_prompt" in prompt.messages[0].content.text
    assert PADDED in prompt.messages[0].content.text


#Live: a real clarify_prompt run through the MCP client. Skipped by default; run with pytest -m live
@pytest.mark.live
@pytest.mark.skipif(not os.getenv("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set")
def test_clarify_prompt_live():
    prompt = ("Hey, so I was wondering if you could maybe help me out by writing a Python function that basically "
              "takes in a list of numbers and then returns the list sorted from the smallest number to the largest "
              "number, and it should not use the built-in sorted function. Thanks so much in advance!")
    stages = []

    async def progress(_value, _total, message):
        stages.append(message)

    result = callTool("clarify_prompt", {"prompt": prompt}, progress)
    assert not result.is_error, result.content
    clarified = result.structured_content
    assert clarified["llmCalls"] >= 1
    assert clarified["costUsd"] is not None and clarified["costUsd"] > 0
    assert "sorted" in clarified["finalPrompt"]
    assert stages and stages[0] == "auditing"
