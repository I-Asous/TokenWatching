"""
Offline unit tests for third agent
"""
import json
from types import SimpleNamespace
import pytest
from agents.validate import validator
from agents.validate.validator import ValidationResult


#Fake Anthropic client that records the request and returns a canned reply
#Haiku 5.5 thinks by default, so the reply starts with a thinking block (empty text, as the API returns it)
class FakeMessages:
    def __init__(self, reply, stopReason="end_turn", thinking=True):
        self.reply = reply
        self.stopReason = stopReason
        self.thinking = thinking
        self.calls = 0
        self.lastRequest = None

    def create(self, **kwargs):
        self.calls += 1
        self.lastRequest = kwargs
        content = [SimpleNamespace(type="thinking", thinking="", signature="sig")] if self.thinking else []
        if self.reply is not None:
            content.append(SimpleNamespace(type="text", text=self.reply))
        return SimpleNamespace(content=content, stop_reason=self.stopReason)


@pytest.fixture
def fakeClient(monkeypatch):
    def install(reply, stopReason="end_turn", thinking=True):
        fake = SimpleNamespace(messages=FakeMessages(reply, stopReason, thinking))
        monkeypatch.setattr(validator, "client", fake)
        return fake.messages
    return install

#A reply as the structured output returns it. lost takes (requirement, severity) pairs
def verdict(reason="Fine.", lost=()):
    return json.dumps({"lost": [{"requirement": requirement, "severity": severity} for requirement, severity in lost],
                       "reason": reason})

#Both prompts are included, each in its own tags
def test_buildUserMessage_labels_both_prompts():
    message = validator.buildUserMessage("Please write a poem.", "Write a poem.")
    assert message == "<original>\nPlease write a poem.\n</original>\n\n<rewrite>\nWrite a poem.\n</rewrite>"

#Type rules come first, one bullet per type, with the note that weakening one is a meaningful loss
def test_buildUserMessage_with_type_rules():
    message = validator.buildUserMessage("Please fix my code.", "Fix my code.",
                                         typeRules="Code prompt: never change code.\nSecurity prompt: keep every rule.")
    assert "- Code prompt: never change code.\n- Security prompt: keep every rule." in message
    assert "is a meaningful loss, not a phrasing difference or a minor one" in message
    assert message.index("Code prompt") < message.index("<original>") < message.index("<rewrite>")

#The type rules reach the request sent to the LLM
def test_validatePrompt_sends_type_rules(fakeClient):
    messages = fakeClient(verdict())
    validator.validatePrompt("Please fix my code.", "Fix my code.", typeRules="Code prompt: never change code.")
    assert "- Code prompt: never change code." in messages.lastRequest["messages"][0]["content"]

#Nothing lost passes with the top score, and the trace says nothing was lost
def test_parseVerdict_nothing_lost():
    score, passed, reason, trace = validator.parseVerdict(verdict("Only filler was removed."))
    assert (score, passed, reason, trace) == (validator.SCORE_NOTHING_LOST, True, "Only filler was removed.",
                                              "Nothing lost.")

#A meaningful loss fails, and it's added to the reason (what the Optimizer's retry is told) and to the trace
def test_parseVerdict_meaningful_loss_fails():
    score, passed, reason, trace = validator.parseVerdict(
        verdict("Dropped the word limit.", [("100-word limit", "meaningful")]))
    assert score == validator.SCORE_MEANINGFUL_LOSS
    assert passed is False
    assert reason == "Dropped the word limit. Lost: 100-word limit."
    assert trace == "Lost (meaningful): 100-word limit"

#Minor losses alone pass (phase9: a rewrite failed for dropping "really" and "super"), and stay on record
def test_parseVerdict_minor_losses_pass():
    score, passed, reason, trace = validator.parseVerdict(
        verdict("Same request, less emphasis.", [("'really' friendly", "minor"), ("'super' encouraging", "minor")]))
    assert score == validator.SCORE_MINOR_LOSSES
    assert passed is True
    assert reason == "Same request, less emphasis. Minor, doesn't fail it: 'really' friendly; 'super' encouraging."
    assert trace == "Lost (minor): 'really' friendly; 'super' encouraging"

#One meaningful loss fails the rewrite whatever else is minor; the reason leads with the meaningful one
def test_parseVerdict_any_meaningful_loss_fails():
    score, passed, reason, trace = validator.parseVerdict(
        verdict("Dropped the size limit.", [("'really' important", "minor"), ("reject files over 50 MB", "meaningful")]))
    assert (score, passed) == (validator.SCORE_MEANINGFUL_LOSS, False)
    assert reason == "Dropped the size limit. Lost: reject files over 50 MB. Minor, doesn't fail it: 'really' important."
    assert trace == "Lost (meaningful): reject files over 50 MB | Lost (minor): 'really' important"

#Items with a blank requirement don't count, whatever their severity
def test_parseVerdict_ignores_blank_losses():
    score, passed, _, trace = validator.parseVerdict(verdict(lost=[("", "meaningful"), ("  ", "minor")]))
    assert (score, passed, trace) == (validator.SCORE_NOTHING_LOST, True, "Nothing lost.")

#A reply that isn't a valid verdict raises instead of failing the rewrite with a made-up reason
@pytest.mark.parametrize("reply", [
    "SCORE: 8\nPASSED: Yes\nREASON: Fine.",
    '{"reason": "Fine."}',
    '{"lost": ["100-word limit"], "reason": "Old format."}',
    '{"lost": [{"requirement": "100-word limit", "severity": "major"}], "reason": "Unknown severity."}',
    '{"lost": [{"requirement": "100-word limit"}], "reason": "No severity."}',
])
def test_parseVerdict_invalid_raises(reply):
    with pytest.raises(validator.ValidatorReplyError):
        validator.parseVerdict(reply)

#The schema keeps lost before reason, so the model lists what was lost before it explains, and has no score
#field. Every object forbids extra properties, as structured outputs require
def test_verdict_format_schema():
    schema = validator.VERDICT_FORMAT["schema"]
    assert validator.VERDICT_FORMAT["type"] == "json_schema"
    assert list(schema["properties"]) == ["lost", "reason"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"lost", "reason"}
    item = schema["$defs"]["LostItem"]
    assert list(item["properties"]) == ["requirement", "severity"]
    assert item["properties"]["severity"]["enum"] == ["minor", "meaningful"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == {"requirement", "severity"}

#The system prompt says politeness and filler are never requirements, so cutting them isn't a loss
def test_system_prompt_politeness_is_not_a_requirement():
    assert "Never requirements" in validator.VALIDATOR_SYSTEM_PROMPT
    assert "politeness" in validator.VALIDATOR_SYSTEM_PROMPT

#The system prompt states the same pass rule parseVerdict applies, so the two can't disagree
def test_system_prompt_states_the_pass_rule():
    assert "passes if no item in lost is meaningful" in validator.VALIDATOR_SYSTEM_PROMPT
    assert "score" not in validator.VALIDATOR_SYSTEM_PROMPT.lower()

#The cached system prompt alone clears Haiku 5.5's 512-token cache minimum with margin (estimated offline: the local
#count times tokens.CLAUDE_TOKEN_RATIO), so a trimmed prompt can't silently stop caching
def test_system_prompt_is_cacheable():
    from agents.llm import tokens
    claudeTokens = tokens.localTokenCount(validator.VALIDATOR_SYSTEM_PROMPT) * tokens.CLAUDE_TOKEN_RATIO
    assert claudeTokens > 512 * 1.2

#LLM call sends the cached system prompt, both prompts, the verdict schema and low effort
def test_callValidatorLLM_sends_request(fakeClient):
    messages = fakeClient(verdict())
    result = validator.callValidatorLLM("Please write a poem.", "Write a poem.")

    assert result == (validator.SCORE_NOTHING_LOST, True, "Fine.", "Nothing lost.")
    request = messages.lastRequest
    assert request["system"] == [{
        "type": "text",
        "text": validator.VALIDATOR_SYSTEM_PROMPT,
        "cache_control": {"type": "ephemeral", "ttl": validator.promptCacheTtl(False)},
    }]
    assert request["model"] == validator.VALIDATOR_MODEL
    assert request["output_config"] == {"effort": validator.VALIDATOR_EFFORT, "format": validator.VERDICT_FORMAT}
    assert "Please write a poem." in request["messages"][0]["content"]
    assert "Write a poem." in request["messages"][0]["content"]

#The verdict is read from the text block after any thinking block, and without one too
@pytest.mark.parametrize("thinking", [True, False])
def test_callValidatorLLM_reads_text_block(fakeClient, thinking):
    fakeClient(verdict("Only filler was removed."), thinking=thinking)
    assert validator.callValidatorLLM("Please write a poem.", "Write a poem.") == (
        validator.SCORE_NOTHING_LOST, True, "Only filler was removed.", "Nothing lost.")

#A reply cut off by max_tokens, refused, or with no text raises instead of failing the rewrite
@pytest.mark.parametrize("reply, stopReason", [
    ('{"lost": [], "rea', "max_tokens"),
    (None, "max_tokens"),
    (None, "refusal"),
    (None, "end_turn"),
    ("   ", "end_turn"),
])
def test_callValidatorLLM_unusable_reply_raises(fakeClient, reply, stopReason):
    fakeClient(reply, stopReason)
    with pytest.raises(validator.ValidatorReplyError):
        validator.callValidatorLLM("Please write a poem.", "Write a poem.")

#Identical prompts pass automatically without calling the LLM
def test_validatePrompt_identical_skips_llm(fakeClient):
    messages = fakeClient(verdict("should not be used", [("everything", "meaningful")]))
    result = validator.validatePrompt("Write a poem.", "  Write a poem.\n")

    assert messages.calls == 0
    assert result.passed is True
    assert result.qualityScore == validator.SCORE_NOTHING_LOST

#A changed prompt is sent to the LLM and its verdict is returned
def test_validatePrompt_uses_llm_verdict(fakeClient):
    original = "Write a 100-word story about a dragon."
    optimized = "Write a story about a dragon."
    messages = fakeClient(verdict("Dropped the word limit.", [("100-word limit", "meaningful")]))

    result = validator.validatePrompt(original, optimized)

    assert messages.calls == 1
    assert isinstance(result, ValidationResult)
    assert result.originalPrompt == original
    assert result.optimizedPrompt == optimized
    assert result.qualityScore == validator.SCORE_MEANINGFUL_LOSS
    assert result.passed is False
    assert result.reasoning == "Dropped the word limit. Lost: 100-word limit."
    assert result.reactTrace == "Lost (meaningful): 100-word limit"

#The system prompt keeps cuts that are never requirements out of lost
def test_system_prompt_lost_lists_only_requirements():
    #The prompt is hard-wrapped, so a phrase can break across lines
    assert "never a cut from the first list" in " ".join(validator.VALIDATOR_SYSTEM_PROMPT.split())

#The conversation goes in its own tags before the prompts, so details the person gave there count
def test_buildUserMessage_with_conversation():
    message = validator.buildUserMessage("Write a function.", "Write a Python function.",
                                         conversation=[("assistant", "Which language?"), ("user", "Python")])
    assert "<conversation>\nAssistant: Which language?\nPerson: Python\n</conversation>" in message
    assert message.index("<conversation>") < message.index("<original>")

#In a conversation the prompt stays cached for an hour (the person's replies come minutes apart); a first send's for
#five minutes. maxTokens replaces the default, for the retry after a cut-off reply
def test_callValidatorLLM_cache_ttl_and_max_tokens(fakeClient):
    messages = fakeClient(verdict())
    validator.callValidatorLLM("Please write a poem.", "Write a poem.", conversation=[("user", "about rain")],
                               maxTokens=validator.VALIDATOR_RETRY_MAX_TOKENS)
    assert messages.lastRequest["system"][0]["cache_control"]["ttl"] == validator.promptCacheTtl(True) == "1h"
    assert messages.lastRequest["max_tokens"] == validator.VALIDATOR_RETRY_MAX_TOKENS
    validator.callValidatorLLM("Please write a poem.", "Write a poem.")
    assert messages.lastRequest["system"][0]["cache_control"]["ttl"] == validator.promptCacheTtl(False) == "5m"
    assert messages.lastRequest["max_tokens"] == validator.VALIDATOR_MAX_TOKENS


#Added words are named after the prompts as words to check; without any the message is as before
def test_buildUserMessage_names_added_words():
    message = validator.buildUserMessage("Write an email.", "Write a formal email.", added=["formal"])
    assert message.endswith('Words the rewrite wrote that the original doesn\'t have: "formal". Check whether any of '
                            "them adds a requirement; a shorter way to say the same thing doesn't.")
    assert validator.buildUserMessage("Write an email.", "Write it.").endswith("</rewrite>")

#The output section names exactly the fields the verdict schema has, so the prompt can't ask for a field structured
#output won't let the model write (the 11/23 rework asked for "passes" and a per-item "reason")
def test_system_prompt_output_rules_match_the_verdict_schema():
    import re
    rules = validator.VALIDATOR_SYSTEM_PROMPT.split("OUTPUT RULES", 1)[1].split("\n13.", 1)[0]
    named = set(re.findall(r"^\s*- (\w+):", rules, re.MULTILINE))
    expected = set(validator.Verdict.model_fields) | set(validator.LostItem.model_fields)
    assert named == expected
    assert "passes:" not in validator.VALIDATOR_SYSTEM_PROMPT


#The edits come after the prompts in their own tags, and the local checks' doubts as leads, not losses
def test_buildUserMessage_with_changes_and_warnings():
    message = validator.buildUserMessage("Please write a short email.", "Write an email.",
                                         changes=['removed "Please"', '"a short email" -> "an email"'],
                                         warnings=['constraint dropped: "short"'], added=["formal"])
    assert '<changes>\n- removed "Please"\n- "a short email" -> "an email"\n</changes>' in message
    assert message.index("</rewrite>") < message.index("<changes>") < message.index("Notes from the local checker")
    assert message.endswith('- Suspected: constraint dropped: "short"')
    assert 'doesn\'t have: "formal"' in message
    plain = validator.buildUserMessage("Please write an email.", "Write an email.")
    assert "<changes>" not in plain and "Notes from" not in plain

#The system prompt tells the Validator what each part of the message is, so it reads the new ones as leads
def test_system_prompt_describes_the_message():
    for part in ("<changes>", "<conversation>", "<lessons>", "Notes from the local checker"):
        assert part in validator.VALIDATOR_SYSTEM_PROMPT

#A minor item naming a noun or verb the rewrite dropped fails it: the Validator saw the loss but graded it minor
#(m0-baseline: hf-639101, "integration" cut from "integration and deployment")
BANK_ORIGINAL = ("Describe how a bank can use AI for fraud detection, and highlight the key factors that contribute to "
                 "the successful integration and deployment of AI-powered security measures.")
BANK_REWRITE = "Describe how a bank can use AI for fraud detection, and highlight key factors for deploying AI security."

#Escalation is off by default (validator.ESCALATE_DROPPED_CONTENT), so these tests turn it on
@pytest.fixture
def escalation(monkeypatch):
    monkeypatch.setattr(validator, "ESCALATE_DROPPED_CONTENT", True)

def test_parseVerdict_escalates_a_minor_item_naming_a_dropped_word(escalation):  # pylint: disable=redefined-outer-name,unused-argument
    score, passed, reason, _ = validator.parseVerdict(
        verdict("Mostly the same.", [('"integration" dropped, only "deploying" left', "minor")]),
        BANK_ORIGINAL, BANK_REWRITE)
    assert (score, passed) == (validator.SCORE_MEANINGFUL_LOSS, False)
    assert 'Lost: "integration" dropped' in reason

#Dropped intensifiers and politeness stay minor: an adverb or a hedge isn't a requirement
def test_parseVerdict_keeps_intensifiers_and_politeness_minor(escalation):  # pylint: disable=redefined-outer-name,unused-argument
    original = "Hi! Could you please write a really friendly email to my landlord about the broken heater? Thanks!"
    rewrite = "Write a friendly email to my landlord about the broken heater."
    score, passed, _, _ = validator.parseVerdict(
        verdict("Same request.", [("'really' friendly", "minor"), ("Removed the politeness 'please' and 'Thanks'", "minor")]),
        original, rewrite)
    assert (score, passed) == (validator.SCORE_MINOR_LOSSES, True)

#Off by default: the Validator's severities are trusted as they are
def test_parseVerdict_escalation_off_by_default():
    _, passed, _, _ = validator.parseVerdict(verdict("Same.", [('"integration" dropped', "minor")]),
                                             BANK_ORIGINAL, BANK_REWRITE)
    assert passed is True

#The call passes both prompts, so a verdict from the API is escalated too
def test_validatePrompt_escalates_dropped_words(fakeClient, escalation):  # pylint: disable=redefined-outer-name,unused-argument
    fakeClient(verdict("Same.", [('"integration" dropped', "minor")]))
    assert validator.validatePrompt(BANK_ORIGINAL, BANK_REWRITE).passed is False

#A repeated instruction dropped whole doesn't escalate: its words are said elsewhere (calibration-q1 failed 9 good
#duplicates rewrites this way before only words cut from kept sentences counted)
def test_parseVerdict_doesnt_escalate_a_repeated_sentence_dropped_whole(escalation):  # pylint: disable=redefined-outer-name,unused-argument
    original = "Summarize the report for new staff. Use plain language. Avoid jargon and keep the wording simple."
    rewrite = "Summarize the report for new staff. Use plain language."
    _, passed, _, _ = validator.parseVerdict(
        verdict("Same request.", [("Avoid jargon and keep the wording simple", "minor")]), original, rewrite)
    assert passed is True
