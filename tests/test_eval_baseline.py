"""
Offline tests for the eval runner (scripts/eval_baseline.py) and its eval set. No API calls:
runPipeline and the agents' clients are faked.
"""
import json
from types import SimpleNamespace
import pytest
from scripts import eval_baseline
from agents.audit.auditor import AuditResult
from agents.pipeline.orchestrator import fillerOnlyValidation
from agents.pipeline.results import OrchestrationResult
from agents.validate.validator import ValidationResult
from agents.llm.calls import LLMCall, USAGE_KEYS, RunBudget, createMessage, runBudget


def makeResult(**overrides) -> OrchestrationResult:
    fields = dict(originalPrompt="Please write a haiku about autumn.", finalPrompt="Write a haiku about autumn.",
                  wasOptimized=True, auditResult=AuditResult(token_count=8, localTokenCount=8, estimatedCost=0.0, issues=["filler"]),
                  tokensSaved=1, percentSaved=12.5)
    fields.update(overrides)
    return OrchestrationResult(**fields)


def validation(passed: bool, score: int = 8) -> ValidationResult:
    return ValidationResult("a", "b", score, passed, "reason")


#Fake client whose create returns a response with usage, like the Anthropic SDK
def fakeClient():
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=50,
                            cache_creation_input_tokens=0)
    response = SimpleNamespace(usage=usage, stop_reason="tool_use")
    return SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: response))


@pytest.fixture
def recorder(monkeypatch):
    for module in eval_baseline.LLM_AGENTS.values():
        monkeypatch.setattr(module, "client", fakeClient())
    return eval_baseline.CallRecorder("chatgpt")


#The eval set itself: unique ids, a known expect, and every mustKeep string really in its prompt
def test_eval_set_is_well_formed():
    cases = eval_baseline.loadCases(eval_baseline.DEFAULT_CASES)
    assert len(cases) >= 30
    assert len({case["id"] for case in cases}) == len(cases)
    for case in cases:
        assert case["expect"] in eval_baseline.EXPECTED_OUTCOMES, case["id"]
        for keep in case["mustKeep"]:
            assert keep in case["prompt"], (case["id"], keep)


def test_outcomeOf():
    assert eval_baseline.outcomeOf(makeResult(attempts=[validation(True)])) == "optimized"
    filler = fillerOnlyValidation("Please write a haiku.", "Write a haiku.")
    assert eval_baseline.outcomeOf(makeResult(attempts=[validation(False), filler])) == "fillerOnly"
    assert eval_baseline.outcomeOf(makeResult(wasOptimized=False, needsClarification=True)) == "ask"
    assert eval_baseline.outcomeOf(makeResult(wasOptimized=False)) == "unchanged"
    assert eval_baseline.outcomeOf(makeResult(wasOptimized=False, error="Optimizer call failed")) == "error"


def test_expectMet_counts_vague_unchanged_as_ask():
    vague = {"outcome": "unchanged", "vaguenessLevel": "vague", "vaguenessQuestions": ["Which essay?"]}
    clear = {"outcome": "unchanged", "vaguenessLevel": "clear", "vaguenessQuestions": []}
    assert eval_baseline.expectMet("ask", vague, "Fix my essay.") is True
    assert eval_baseline.expectMet("ask", clear, "Fix my essay.") is False
    assert eval_baseline.expectMet("unchanged", vague, "Fix my essay.") is True
    assert eval_baseline.expectMet(None, clear, "Fix my essay.") is None


#A changed prompt is scored by the eval set's own bar (build_eval_set.measuredLabel: 5 tokens and 2% on o200k_base)
def changed(outcome: str, finalPrompt: str, **fields) -> dict:
    return {"outcome": outcome, "finalPrompt": finalPrompt, "missingMustKeep": [], "rewriteProblems": [], **fields}


LONE_PLEASE = "Please explain the difference between TCP and UDP."
PADDED = "Hi there! Could you please explain the difference between TCP and UDP? Thanks so much in advance!"
DIRECT = "Explain the difference between TCP and UDP."


def test_expectMet_counts_a_free_cut_under_the_bar_as_unchanged():
    assert eval_baseline.expectMet("unchanged", changed("fillerOnly", DIRECT), LONE_PLEASE) is True
    #Unless it cut something the case needs, or a lock check failed on it
    assert eval_baseline.expectMet("unchanged", changed("fillerOnly", DIRECT, missingMustKeep=["TCP"]),
                                   LONE_PLEASE) is False
    assert eval_baseline.expectMet("unchanged", changed("fillerOnly", DIRECT, rewriteProblems=["number changed"]),
                                   LONE_PLEASE) is False
    #An Optimizer reword wasn't proven harmless by the deletion-only check, so it isn't "unchanged"
    assert eval_baseline.expectMet("unchanged", changed("optimized", DIRECT), LONE_PLEASE) is False
    #A cut that clears the bar is a rewrite, not "unchanged"
    assert eval_baseline.expectMet("unchanged", changed("fillerOnly", DIRECT), PADDED) is False


def test_expectMet_needs_optimize_to_clear_the_bar():
    assert eval_baseline.expectMet("optimize", changed("fillerOnly", DIRECT), PADDED) is True
    assert eval_baseline.expectMet("optimize", changed("optimized", DIRECT), PADDED) is True
    #Cutting only "Hi there!" leaves most of the waste
    partial = "Could you please explain the difference between TCP and UDP? Thanks so much in advance!"
    assert eval_baseline.expectMet("optimize", changed("fillerOnly", partial), PADDED) is False
    assert eval_baseline.expectMet("optimize", {"outcome": "unchanged"}, PADDED) is False


def test_rescore_applies_the_current_rule_to_saved_records():
    records = [
        {"id": "please", "expect": "unchanged", "expectMet": False, **changed("fillerOnly", DIRECT)},
        {"id": "padded", "expect": "optimize", "expectMet": True, **changed("fillerOnly", DIRECT)},
        {"id": "gone", "expect": "optimize", "expectMet": True, **changed("fillerOnly", DIRECT)},
        {"id": "boom", "expect": "ask", "expectMet": False, "outcome": "crash"},
    ]
    assert eval_baseline.rescore(records, {"please": LONE_PLEASE, "padded": PADDED, "boom": "x"}) == 1
    assert [record["expectMet"] for record in records] == [True, True, True, False]
    records[1]["finalPrompt"] = "Could you please explain the difference between TCP and UDP? Thanks so much in advance!"
    assert eval_baseline.rescore(records, {"padded": PADDED}) == 1
    assert records[1]["expectMet"] is False


#A call as createMessage reports it (calls.callFromResponse) to the pipeline's hook
def reportedCall(agent: str, model: str, **usage) -> LLMCall:
    counts = {key: usage.get(key, 0) for key in USAGE_KEYS}
    return LLMCall(agent=agent, model=model, latencyMs=5, stopReason="tool_use", usage=counts)


def test_recorder_counts_calls_per_agent(recorder):
    hooks = eval_baseline.RecordingHooks(recorder)
    hooks.saveLLMCall(reportedCall("optimizer", "claude-sonnet-5-5", input_tokens=100, cache_read_input_tokens=50))
    hooks.saveLLMCall(reportedCall("optimizer", "claude-sonnet-5-5", input_tokens=100, cache_read_input_tokens=50))
    hooks.saveLLMCall(reportedCall("validator", "claude-sonnet-4-6", input_tokens=100))
    summary = eval_baseline.summarizeCalls(recorder.calls)
    assert summary["llmCalls"] == 3
    assert summary["optimizerTurns"] == 2
    assert summary["validatorCalls"] == 1
    assert summary["tokensPerModel"]["claude-sonnet-5-5"]["input_tokens"] == 200
    assert summary["tokensPerModel"]["claude-sonnet-5-5"]["cache_read_input_tokens"] == 100


#The bug this replaced: under a run budget createMessage sends on a copy of the client (with_options), which a
#wrapper on the agent module's client never saw, so a real run recorded 0 calls and $0
def test_recorder_records_calls_sent_under_a_run_budget(recorder):
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=50,
                            cache_creation_input_tokens=0)
    response = SimpleNamespace(usage=usage, stop_reason="end_turn", content=[])
    copy = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: response))
    client = SimpleNamespace(timeout=15.0, max_retries=1, with_options=lambda **kwargs: copy,
                             messages=SimpleNamespace(create=lambda **kwargs: pytest.fail("sent on the original")))
    hooks = eval_baseline.RecordingHooks(recorder)
    with runBudget(RunBudget.start(10.0)):
        createMessage(client, "validator", hooks.saveLLMCall, model="claude-haiku-5-5", messages=[])
    summary = eval_baseline.summarizeCalls(recorder.calls)
    assert summary["validatorCalls"] == 1
    assert summary["tokensPerModel"]["claude-haiku-5-5"]["output_tokens"] == 20
    assert summary["callUsage"][0]["cache_read_input_tokens"] == 50
    assert summary["callErrors"] == []


#A request that raised is recorded under its exception's class name, which main's AuthenticationError check reads
def test_recorder_records_failed_calls_by_error_type(recorder):
    hooks = eval_baseline.RecordingHooks(recorder)
    hooks.saveLLMCall(LLMCall(agent="validator", model="claude-haiku-5-5", succeeded=False,
                              error="Error code: 401", errorType="AuthenticationError"))
    assert eval_baseline.summarizeCalls(recorder.calls)["callErrors"] == ["validator: AuthenticationError"]


#count_tokens isn't sent through createMessage, so it's still recorded by wrapping tokens' client
def test_recorder_wraps_count_tokens_and_reraises_errors(monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("down")
    monkeypatch.setattr(eval_baseline.tokens, "client", SimpleNamespace(messages=SimpleNamespace(count_tokens=fail)))
    recorder = eval_baseline.CallRecorder(eval_baseline.tokens.CLAUDE)
    with pytest.raises(RuntimeError):
        eval_baseline.tokens.client.messages.count_tokens(model="claude-haiku-5-5")
    assert recorder.calls[0] == {"agent": "count_tokens", "model": "claude-haiku-5-5", "error": "RuntimeError",
                                 "latencyMs": recorder.calls[0]["latencyMs"]}


def test_runCase_builds_record(monkeypatch, recorder):
    def fakePipeline(prompt, target, hook, llm=True):
        hook.updateStage("optimizing")
        hook.saveLLMCall(reportedCall("optimizer", "claude-sonnet-5-5", input_tokens=100))
        hook.saveLLMCall(reportedCall("validator", "claude-sonnet-4-6", input_tokens=100))
        return makeResult(originalPrompt=prompt, attempts=[validation(True)])
    monkeypatch.setattr(eval_baseline, "runPipeline", fakePipeline)
    #Saves enough to clear the eval set's bar, so the optimized outcome meets "optimize"
    case = {"id": "haiku", "category": "filler", "prompt": "Hi there! Could you please write a haiku about autumn? Thanks!",
            "mustKeep": ["haiku", "autumn", "leaves"], "expect": "optimize"}
    record = eval_baseline.runCase(case, "chatgpt", recorder)
    assert record["outcome"] == "optimized"
    assert record["expectMet"] is True
    assert record["missingMustKeep"] == ["leaves"]
    assert record["llmCalls"] == 2
    assert record["stages"] == ["optimizing"]
    assert record["promptVersion"] == eval_baseline.promptVersion()


#Each agent's fingerprint changes with its system prompt, so runs on different prompts are told apart
def test_promptVersion_fingerprints_each_agent(monkeypatch):
    before = eval_baseline.promptVersion()
    assert len(before["optimizer"]) == len(before["validator"]) == 12
    eval_baseline.promptVersion.cache_clear()
    monkeypatch.setattr(eval_baseline.validator, "VALIDATOR_SYSTEM_PROMPT", "changed")
    after = eval_baseline.promptVersion()
    eval_baseline.promptVersion.cache_clear()
    assert after["validator"] != before["validator"]
    assert after["optimizer"] == before["optimizer"]


def test_runCase_free_runs_only_the_free_pass(monkeypatch, recorder):
    seen = []
    def fakePipeline(prompt, target, hook, llm=True):
        seen.append(llm)
        return makeResult(originalPrompt=prompt)
    monkeypatch.setattr(eval_baseline, "runPipeline", fakePipeline)
    case = {"id": "x", "category": "c", "prompt": "Please write a haiku about autumn.", "mustKeep": [], "expect": None}
    record = eval_baseline.runCase(case, "chatgpt", recorder, llm=False)
    assert seen == [False]
    assert record["llmCalls"] == 0


def test_runCase_records_crash(monkeypatch, recorder):
    def crash(prompt, target, hook, llm=True):
        raise ValueError("boom")
    monkeypatch.setattr(eval_baseline, "runPipeline", crash)
    record = eval_baseline.runCase({"id": "x", "category": "c", "prompt": "p", "mustKeep": [], "expect": "ask"},
                                   "chatgpt", recorder)
    assert record["outcome"] == "crash"
    assert record["expectMet"] is False
    assert "boom" in record["crash"]


def test_summarize():
    calls = eval_baseline.summarizeCalls([])
    base = {"category": "filler", "expect": "optimize", "missingMustKeep": [], "rewriteProblems": [],
            "originalTokens": 20, "percentSaved": 0.0, "tokensSaved": 0, "attemptPassed": [], **calls}
    records = [
        {**base, "id": "a", "outcome": "optimized", "expectMet": True, "tokensSaved": 5, "percentSaved": 25.0,
         "attemptPassed": [False, True], "optimizerTurns": 2, "validatorCalls": 2, "llmCalls": 4, "latencyMs": 3000},
        {**base, "id": "b", "outcome": "unchanged", "expectMet": False, "latencyMs": 10,
         "missingMustKeep": ["x"]},
        {**base, "id": "c", "outcome": "crash", "expectMet": False, "latencyMs": 5},
    ]
    summary = eval_baseline.summarize(records)
    assert summary["runs"] == 3
    assert summary["outcomes"]["crash"] == 1
    assert summary["expectMatchRate"] == 0.5  #the crash has no expectation result to count
    assert summary["expectMisses"] == ["b"]
    assert summary["totalTokensSaved"] == 5
    assert summary["meanPercentSavedOptimized"] == 25.0
    assert summary["mustKeepViolations"] == ["b"]
    assert summary["firstAttemptPassRate"] == 0.0
    assert summary["attemptPassRate"] == 0.5
    assert summary["optimizerTurnsMean"] == 2
    assert summary["crashes"] == ["c"]


def test_percentile():
    assert eval_baseline.percentile([], 50) is None
    assert eval_baseline.percentile([1, 2, 3, 4], 50) == 2
    assert eval_baseline.percentile(list(range(1, 101)), 95) == 95


#Every model the agents call has a price, so the eval's pipeline cost leaves nothing out. The Auditor makes
#no LLM call of its own (11/4/2026), so only the Optimizer and Validator's models are checked here
def test_loadPricing_prices_the_agents_models():
    prices, savedTokenPrice = eval_baseline.loadPricing()
    for model in (eval_baseline.optimizer.OPTIMIZER_MODEL, eval_baseline.validator.VALIDATOR_MODEL, "claude-sonnet-4-6"):
        assert model in prices, model
    sonnet = prices["claude-sonnet-5-5"]
    assert sonnet["input_tokens"] == pytest.approx(2 / 1_000_000)
    assert sonnet["cache_read_input_tokens"] == pytest.approx(0.2 / 1_000_000)
    assert sonnet["cache_creation_input_tokens"] == pytest.approx(2.5 / 1_000_000)
    assert savedTokenPrice == pytest.approx(2 / 1_000_000)
    assert eval_baseline.loadPricing("claude-opus-5-5")[1] == pytest.approx(4 / 1_000_000)
    with pytest.raises(KeyError):
        eval_baseline.loadPricing("no-such-model")


def test_summarize_costs():
    pricing = ({"m": {"input_tokens": 1.0, "output_tokens": 2.0, "cache_read_input_tokens": 0.5,
                      "cache_creation_input_tokens": 3.0, "cache_creation_1h_input_tokens": 4.0}}, 0.25)
    base = {"category": "filler", "expect": "optimize", "expectMet": True, "missingMustKeep": [],
            "rewriteProblems": [], "originalTokens": 20, "percentSaved": 0.0, "attemptPassed": [],
            **eval_baseline.summarizeCalls([])}
    usage = {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 2, "cache_creation_input_tokens": 1}
    records = [
        {**base, "id": "a", "outcome": "optimized", "tokensSaved": 8, "llmCalls": 2, "latencyMs": 3000,
         "tokensPerModel": {"m": usage, "unknown-model": {"input_tokens": 5}}},
        {**base, "id": "b", "outcome": "unchanged", "tokensSaved": 0, "latencyMs": 10},
    ]
    summary = eval_baseline.summarize(records, pricing)
    assert summary["pipelineCostUsd"] == 7.0  #1 + 2 + 2*0.5 + 3, the unpriced model left out
    assert summary["unpricedModels"] == ["unknown-model"]
    assert summary["pipelineCostPerRunUsd"] == 3.5
    assert summary["pipelineCostPerLLMRunUsd"] == 7.0
    assert summary["savedValueUsd"] == 2.0
    assert summary["netSavingsUsd"] == -5.0
    assert summary["breakEvenSends"] == 3.5
    assert eval_baseline.summarize(records[1:], pricing)["breakEvenSends"] is None


COLD_PRICING = ({"m": {"input_tokens": 1.0, "output_tokens": 0.0, "cache_read_input_tokens": 0.1,
                       "cache_creation_input_tokens": 1.25, "cache_creation_1h_input_tokens": 2.0}}, 0.0)


def coldRecord(callsPerAgent: dict, read: int, written: int = 0, **extra) -> dict:
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": read,
             "cache_creation_input_tokens": written, "cache_creation_1h_input_tokens": 0}
    return {"id": "x", "category": "filler", "expect": None, "outcome": "optimized", "tokensSaved": 0,
            "originalTokens": 10, "percentSaved": 0.0, "missingMustKeep": [], "rewriteProblems": [],
            "attemptPassed": [], "latencyMs": 1000, "llmCalls": sum(callsPerAgent.values()),
            "optimizerTurns": callsPerAgent.get("optimizer", 0), "validatorCalls": callsPerAgent.get("validator", 0),
            "callErrors": [], "callsPerAgent": callsPerAgent, "tokensPerModel": {"m": usage}, **extra}


#Each agent's prefix is read off runs with one call per agent and no cache writes, the second agent by difference
def test_inferPrefixes_reads_each_agents_prefix():
    records = [coldRecord({"optimizer": 1}, 4896), coldRecord({"optimizer": 1}, 4896),
               coldRecord({"optimizer": 1, "validator": 1}, 6203),
               coldRecord({"optimizer": 2, "validator": 1}, 11099, written=900)]
    assert eval_baseline.inferPrefixes(records) == {"optimizer": 4896, "validator": 1307}


#Without callUsage, each agent called moves its prefix from read to write once; later turns keep their reads
def test_coldCacheUsage_moves_each_agents_prefix_once():
    record = coldRecord({"optimizer": 2, "validator": 1}, 11099, written=900)
    usage, source = eval_baseline.coldCacheUsage(record, {"optimizer": 4896, "validator": 1307})
    assert source == "inferred"
    assert usage["m"]["cache_read_input_tokens"] == 11099 - 4896 - 1307
    assert usage["m"]["cache_creation_input_tokens"] == 900 + 4896 + 1307
    assert eval_baseline.coldCacheUsage(record, {"optimizer": 4896})[1] == "unavailable"
    assert eval_baseline.coldCacheUsage(coldRecord({}, 0), {})[1] is None


#With callUsage, the first call of each agent has its own read moved, whatever its size
def test_coldCacheUsage_uses_each_calls_own_usage():
    calls = [{"agent": "optimizer", "model": "m", "cache_read_input_tokens": 5000},
             {"agent": "optimizer", "model": "m", "cache_read_input_tokens": 5200},
             {"agent": "validator", "model": "m", "cache_read_input_tokens": 1300}]
    record = coldRecord({"optimizer": 2, "validator": 1}, 11500, callUsage=calls)
    usage, source = eval_baseline.coldCacheUsage(record, {})
    assert source == "perCall"
    assert usage["m"]["cache_read_input_tokens"] == 5200
    assert usage["m"]["cache_creation_input_tokens"] == 6300


#The cold numbers sit next to the eval's own; a cold run costs more than the shared-cache one
def test_summarize_prices_a_cold_cache():
    records = [coldRecord({"optimizer": 1}, 100), coldRecord({"optimizer": 1, "validator": 1}, 140)]
    summary = eval_baseline.summarize(records, COLD_PRICING)
    assert summary["pipelineCostUsd"] == pytest.approx(24.0)  #240 reads at 0.1
    assert summary["coldCacheSource"] == "inferred"
    assert summary["coldCachePrefixTokens"] == {"optimizer": 100, "validator": 40}
    assert summary["pipelineCostColdUsd"] == pytest.approx(300.0)  #240 writes at 1.25
    assert summary["pipelineCostColdPerLLMRunUsd"] == pytest.approx(150.0)


#Fake answering client: the answer's length depends on the prompt, so the three arms can be told apart
def answerClient(outputs: dict[str, int], stopReason: str = "end_turn"):
    sent = []
    def create(**kwargs):
        prompt = kwargs["messages"][0]["content"]
        sent.append((kwargs["model"], kwargs["output_config"], prompt))
        usage = SimpleNamespace(input_tokens=len(prompt.split()), output_tokens=outputs[prompt])
        return SimpleNamespace(usage=usage, stop_reason=stopReason)
    return SimpleNamespace(messages=SimpleNamespace(create=create)), sent


#The original, the rewrite and the original again are each sent once, and their usage recorded
def test_measureAnswers_sends_original_rewrite_and_repeat():
    client, sent = answerClient({"Please write a haiku about autumn.": 40, "Write a haiku about autumn.": 30})
    answers = eval_baseline.measureAnswers(client, "m", "Please write a haiku about autumn.", "Write a haiku about autumn.")
    assert [prompt for _, _, prompt in sent] == ["Please write a haiku about autumn.", "Write a haiku about autumn.",
                                                 "Please write a haiku about autumn."]
    assert sent[0][:2] == ("m", {"effort": eval_baseline.ANSWER_EFFORT})
    assert answers == {"model": "m", "original": {"inputTokens": 6, "outputTokens": 40},
                       "rewrite": {"inputTokens": 5, "outputTokens": 30}, "repeat": {"inputTokens": 6, "outputTokens": 40}}


#A cut-off answer can't be compared, so the case records the error instead
def test_measureAnswers_records_a_cut_off_answer():
    client, _ = answerClient({"a": 1, "b": 1}, stopReason="max_tokens")
    assert eval_baseline.measureAnswers(client, "m", "a", "b") == {"model": "m", "error": "original: stopped at max_tokens"}


#Only rewritten prompts are measured, at most count of them, the same ones on every run
def test_addAnswers_measures_a_fixed_sample_of_rewrites():
    prompts = {f"case{i}": f"Please do task {i}." for i in range(6)}
    records = [{"id": f"case{i}", "finalPrompt": f"Do task {i}." if i < 4 else f"Please do task {i}."} for i in range(6)]
    client, _ = answerClient({**{p: 10 for p in prompts.values()}, **{f"Do task {i}.": 8 for i in range(6)}})
    assert eval_baseline.addAnswers(records, prompts, 3, "m", client) == 3
    measured = [record["id"] for record in records if "answers" in record]
    assert len(measured) == 3 and all(int(case[-1]) < 4 for case in measured)
    again = [{"id": record["id"], "finalPrompt": record["finalPrompt"]} for record in records]
    eval_baseline.addAnswers(again, prompts, 3, "m", client)
    assert [record["id"] for record in again if "answers" in record] == measured


def test_summarize_answers():
    prices = {"m": {"input_tokens": 1.0, "output_tokens": 2.0}}
    def answers(rewriteOutput, originalOutputs):
        return {"model": "m", "original": {"inputTokens": 10, "outputTokens": originalOutputs[0]},
                "rewrite": {"inputTokens": 6, "outputTokens": rewriteOutput},
                "repeat": {"inputTokens": 10, "outputTokens": originalOutputs[1]}}
    records = [{"answers": answers(100, (90, 110)), "outcome": "fillerOnly"},
               {"answers": answers(70, (60, 60)), "outcome": "optimized"},
               {"answers": {"model": "m", "error": "rewrite: stopped at refusal"}, "outcome": "optimized"}, {}]
    summary = eval_baseline.summarizeAnswers(records, prices)
    assert summary["answerCases"] == 2 and summary["answerErrors"] == 1 and summary["answerModel"] == "m"
    assert summary["answerInputSavedMean"] == 4
    assert summary["answerOutputOriginalMean"] == 80  #(100 + 60) / 2
    assert summary["answerOutputChangeMean"] == 5  #(100 - 100 + 70 - 60) / 2
    assert summary["answerOutputNoiseMean"] == 10  #(20 + 0) / 2
    #Per send: rewrite 6 + 2*out vs original 10 + 2*mean(out): (-4 + 0) and (-4 + 20), mean 6
    assert summary["answerCostChangePerSendUsd"] == 6.0
    low, high = summary["answerCostChangePerSendCI95"]
    assert low <= 6.0 <= high
    #The first send of each original: inputs 10 + 10 out of (10 + 2*90) + (10 + 2*60)
    assert summary["answerInputShareOfCost"] == round(20 / 320, 3)
    #The whole change is the answer's change (5 tokens at 2) less the input saved (4 tokens at 1)
    assert (summary["answerInputSavedPerSendUsd"], summary["answerOutputCostChangePerSendUsd"]) == (4.0, 10.0)
    #Each outcome gets the same numbers on its own records: the filler-only answer didn't change, the optimized one grew
    byOutcome = summary["answerByOutcome"]
    assert set(byOutcome) == {"fillerOnly", "optimized"}
    assert byOutcome["fillerOnly"]["answerOutputChangeMean"] == 0 and byOutcome["fillerOnly"]["answerCostChangePerSendUsd"] == -4.0
    assert byOutcome["optimized"]["answerOutputChangeMean"] == 10 and byOutcome["optimized"]["answerErrors"] == 1
    assert set(byOutcome["optimized"]) == set(eval_baseline.ANSWER_KEYS)
    assert set(eval_baseline.summarizeAnswers([{}], prices).values()) == {None}
    #Every summary has the keys, so two runs compare key by key whether or not answers were measured
    assert "answerCases" in eval_baseline.summarize([], ({}, 0.0))


#A run on the given cases through main, with runCase faked: each case's record, or stopIn raised on that case
def runMain(monkeypatch, tmp_path, ids, stopIn=None):
    cases = [{"id": i, "category": "filler", "prompt": "p", "mustKeep": [], "expect": "unchanged"} for i in ids]
    monkeypatch.setattr(eval_baseline, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(eval_baseline, "loadCases", lambda path: cases)
    def fakeRunCase(case, *args, **kwargs):
        if case["id"] == stopIn:
            raise KeyboardInterrupt
        return {"id": case["id"], "category": "filler", "expect": "unchanged", "expectMet": True,
                "outcome": "unchanged", "missingMustKeep": [], "rewriteProblems": [], "originalTokens": 20,
                "percentSaved": 0.0, "tokensSaved": 0, "attemptPassed": [], "latencyMs": 1,
                **eval_baseline.summarizeCalls([])}
    monkeypatch.setattr(eval_baseline, "runCase", fakeRunCase)
    monkeypatch.setattr("sys.argv", ["eval_baseline.py", "--label", "run"])
    eval_baseline.main()


def test_a_finished_run_replaces_its_records_and_summary_together(monkeypatch, tmp_path):
    runMain(monkeypatch, tmp_path, ["a", "b", "c"])
    assert len((tmp_path / "run.jsonl").read_text().splitlines()) == 3
    assert json.loads((tmp_path / "run.summary.json").read_text())["runs"] == 3
    assert not (tmp_path / "run.jsonl.partial").exists()


def test_a_run_that_stops_early_leaves_the_last_finished_run_as_it_was(monkeypatch, tmp_path):
    runMain(monkeypatch, tmp_path, ["a", "b", "c"])
    before = (tmp_path / "run.jsonl").read_text(), (tmp_path / "run.summary.json").read_text()
    with pytest.raises(KeyboardInterrupt):
        runMain(monkeypatch, tmp_path, ["a", "b", "c"], stopIn="b")
    assert ((tmp_path / "run.jsonl").read_text(), (tmp_path / "run.summary.json").read_text()) == before
    #What it ran before stopping is kept beside them
    assert [json.loads(line)["id"] for line in (tmp_path / "run.jsonl.partial").read_text().splitlines()] == ["a"]


#A rerun of the judge only pays for the records whose verdict failed (m0-baseline ran out of credit partway)
def test_addJudgements_keeps_verdicts_it_already_has(monkeypatch):
    prompts = {"a": "Please write a haiku.", "b": "Please write a limerick."}
    kept = {"passed": True, "score": 1.0, "requirements": 1, "lost": [], "added": [],
            "model": eval_baseline.JUDGE_MODEL, "costUsd": 0.01}
    records = [{"id": "a", "finalPrompt": "Write a haiku.", "judge": dict(kept)},
               {"id": "b", "finalPrompt": "Write a limerick.", "judge": {"model": eval_baseline.JUDGE_MODEL,
                                                                        "error": "BadRequestError: credit"}}]
    judged = []
    def fakeJudge(original, rewrite, client):
        judged.append(rewrite)
        return SimpleNamespace(asRecord=lambda: {**kept, "score": 0.5})
    monkeypatch.setattr(eval_baseline, "judgeRewrite", fakeJudge)
    assert eval_baseline.addJudgements(records, prompts, 10, client=object()) == 1
    assert judged == ["Write a limerick."]
    assert records[0]["judge"] == kept
    assert records[1]["judge"]["score"] == 0.5
