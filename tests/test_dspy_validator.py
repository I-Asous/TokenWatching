"""
Tests for the DSPy Validator experiment (scripts/dspy_validator.py), with a fake Anthropic client. No API calls.
The scoring, feedback, export and budget tests run anywhere; the engine and program tests skip without dspy
(pip install -r requirements-dspy.txt), which CI doesn't install.
"""
import json
from types import SimpleNamespace

import pytest

from agents.validate import validator
from agents.validate.validator import LostItem
from scripts import dspy_validator as experiment


def lost(*items: tuple[str, str]) -> list[LostItem]:
    return [LostItem(requirement=requirement, severity=severity) for requirement, severity in items]


def test_a_missed_loss_scores_worse_than_a_false_reject():
    assert experiment.verdictScore("bad", passed=False) == 1.0
    assert experiment.verdictScore("good", passed=True) == 1.0
    assert experiment.verdictScore("bad", passed=True) == 0.0
    assert experiment.verdictScore("good", passed=False, falseRejectCost=0.5) == 0.5
    assert experiment.verdictScore("good", passed=None) == 0.0


def test_feedback_names_the_kind_of_pair_and_what_was_listed():
    missed = experiment.verdictFeedback("bad", "weaken-rule", "", passed=True, lost=lost(("tone", "minor")))
    assert missed.startswith("Missed loss") and "must -> should ideally" in missed and "tone (minor)" in missed
    falseReject = experiment.verdictFeedback("good", "cleanup", "", passed=False, lost=lost(("greeting", "meaningful")))
    assert falseReject.startswith("False reject") and "greeting" in falseReject
    right = experiment.verdictFeedback("good", "renumber", "Same count.", passed=True, lost=[])
    assert right.startswith("Right") and "Same count." in right


def test_every_generated_kind_has_a_feedback_note():
    pairs = experiment.loadPairs()
    composedKinds = {pair["kind"] for pair in pairs if pair["source"] == "train-composed"}
    assert composedKinds <= set(experiment.KIND_NOTES)


def test_the_exported_prompt_keeps_the_pass_rule_and_renders_examples():
    demo = {"original": "Bake cookies. No nuts.", "rewrite": "Bake cookies.",
            "lost": [{"requirement": "no nuts", "severity": "meaningful"}], "reason": "Dropped a rule."}
    text = experiment.renderSystemPrompt("Check the rewrite.", [demo])
    assert experiment.PASS_RULE in text
    assert "<original>\nBake cookies. No nuts.\n</original>" in text
    assert json.dumps({"lost": demo["lost"], "reason": demo["reason"]}) in text
    #The current prompt already states the rule, so it isn't added twice
    assert experiment.renderSystemPrompt(validator.VALIDATOR_SYSTEM_PROMPT, []).count(experiment.PASS_RULE) == 1


def test_samples_are_balanced_and_put_edge_cases_first():
    pairs = experiment.loadPairs()
    train = [pair for pair in pairs if pair["split"] == "train"]
    sample = experiment.samplePairs(train, 40)
    assert len(sample) == 40
    assert sum(pair["label"] == "good" for pair in sample) == 20
    #Half are edge cases by choice; the seeded fill can draw more
    assert sum(pair["source"] == "train-edge" for pair in sample) >= 20
    assert sample == experiment.samplePairs(train, 40)


def test_prompts_are_tagged_for_dspy_and_untagged_for_export():
    pytest.importorskip("dspy")
    example = experiment.toExample({"prompt": "Bake. No nuts.", "rewrite": "Bake.", "label": "bad",
                                    "kind": "drop-constraint", "id": "x"})
    assert example.original == "<original>\nBake. No nuts.\n</original>"
    assert experiment.demoRecord(example)["rewrite"] == "Bake."


def test_summarize_counts_catches_false_alarms_and_errors():
    result = experiment.summarize(["bad", "bad", "good", "good", "bad"], [False, True, True, False, None])
    assert result["catchRate"] == 0.5 and result["falseAlarmRate"] == 0.5 and result["errors"] == 1


def test_the_budget_stops_before_a_call_over_the_cap():
    budget = experiment.Budget(budgetUsd=0.01, maxCalls=2)
    budget.check()
    budget.record(SimpleNamespace(cost=0.02, model="m", succeeded=True))
    with pytest.raises(experiment.BudgetExceeded):
        budget.check()
    assert budget.exhausted and budget.asRecord()["spentUsd"] == 0.02


def test_callValidatorLLM_sends_a_given_system_prompt(monkeypatch):
    sent = {}
    def create(**request):
        sent.update(request)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text='{"lost": [], "reason": "Fine."}')],
                               stop_reason="end_turn")
    monkeypatch.setattr(validator, "client", SimpleNamespace(messages=SimpleNamespace(create=create)))
    validator.callValidatorLLM("Please bake.", "Bake.", systemPrompt="Candidate prompt.")
    assert sent["system"][0]["text"] == "Candidate prompt."
    validator.callValidatorLLM("Please bake.", "Bake.")
    assert sent["system"][0]["text"] == validator.VALIDATOR_SYSTEM_PROMPT


#A ChatAdapter reply, as the model answers DSPy's format
REPLY = ('[[ ## lost ## ]]\n[{"requirement": "no nuts", "severity": "meaningful"}]\n\n'
         '[[ ## reason ## ]]\nDropped a rule.\n\n[[ ## completed ## ]]')


class FakeMessages:
    def __init__(self, reply: str = REPLY):
        self.reply = reply
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        usage = SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                                cache_creation_input_tokens=0)
        return SimpleNamespace(id="msg", stop_reason="end_turn", usage=usage,
                               content=[SimpleNamespace(type="thinking", thinking=""),
                                        SimpleNamespace(type="text", text=self.reply)])


@pytest.fixture
def program():
    dspy = pytest.importorskip("dspy")
    messages = FakeMessages()
    budget = experiment.Budget(budgetUsd=1.0, maxCalls=10)
    lm = experiment.makeLM(validator.VALIDATOR_MODEL, "low", 4096, budget, "test", SimpleNamespace(messages=messages),
                           cache=False)
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        yield experiment.buildProgram(), messages, budget


def test_the_program_derives_passed_from_severities_as_production_does(program):
    validatorProgram, _, _ = program
    prediction = validatorProgram(type_rules="", original="Bake cookies. No nuts.", rewrite="Bake cookies.")
    assert prediction.lost == lost(("no nuts", "meaningful"))
    assert prediction.passed is False


def test_the_engine_sends_the_validators_model_and_effort_and_prices_the_call(program):
    validatorProgram, messages, budget = program
    validatorProgram(type_rules="", original="Bake cookies. No nuts.", rewrite="Bake cookies.")
    request = messages.requests[0]
    assert request["model"] == validator.VALIDATOR_MODEL
    assert request["output_config"] == {"effort": "low"}
    assert "temperature" not in request
    assert "Check whether a shortened prompt" in request["system"] or "shortened prompt" in request["system"]
    assert [message["role"] for message in request["messages"]][0] == "user"
    assert budget.calls == 1 and budget.spentUsd > 0
