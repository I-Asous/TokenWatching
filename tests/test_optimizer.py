"""
Offline unit tests for second agent
"""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import pytest
#anthropic 1.x is built on httpx2 and 0.x on httpx; build the fake request with whichever the SDK uses
try:
    import httpx2 as httpx
except ImportError:
    import httpx
from anthropic import APIConnectionError
from agents.rewrite import optimizer
from agents.llm import tokens as optimizer_tokens
from agents.validate import validator as optimizer_validator
from agents.rewrite.optimizer import OptimizationResult, Rewrite, RejectedAttempt
from agents.rewrite.edits import applyEdits, numberSentences, splitSentences
from agents.rewrite.local import localEdits

#Heads the numbered prompt at the end of every Optimizer message
HEADER = optimizer.PROMPT_HEADER
#The submission that leaves the prompt as it is
NO_EDITS = {"edits": []}

#The edits that turn prompt into text: sentence 1 is replaced by all of text and every other sentence is deleted
def editsTo(prompt, text):
    sentences = [prompt[s.start:s.end].strip() for s in splitSentences(prompt) if s.number]
    return {"edits": [{"sentence": 1, "op": "replace", "find": sentences[0], "replaceWith": text}]
                     + [{"sentence": n, "op": "delete", "find": "", "replaceWith": ""}
                        for n in range(2, len(sentences) + 1)]}

#A Rewrite as the orchestrator and the saving check see it
def makeRewrite(text, unchanged=False, changes=None):
    return Rewrite(text, unchanged=unchanged, changes=changes if changes is not None else ["removed politeness phrasing"])


#A tool call block, as the optimizer LLM would send it
def toolUse(name, toolInput, blockId="toolu_1"):
    return SimpleNamespace(type="tool_use", id=blockId, name=name, input=toolInput)

#One turn that only submits these edits
def submitTurn(submission, blockId="toolu_1"):
    return [toolUse(optimizer.SUBMIT_TOOL, submission, blockId)]

#One turn with text and no tool call
TEXT_TURN = [SimpleNamespace(type="text", text="Here is my rewrite.")]


#Fake Anthropic client that records each request and plays back one scripted turn per call,
#repeating the last turn once the script runs out
class FakeMessages:
    def __init__(self, turns, stopReason):
        self.turns = turns
        self.stopReason = stopReason
        self.requests = []

    @property
    def lastRequest(self):
        return self.requests[-1]

    def create(self, **kwargs):
        self.requests.append(kwargs)
        content = self.turns[min(len(self.requests), len(self.turns)) - 1]
        usage = SimpleNamespace(cache_read_input_tokens=0, cache_creation_input_tokens=0)
        stopReason = self.stopReason or ("tool_use" if any(b.type == "tool_use" for b in content) else "end_turn")
        return SimpleNamespace(content=content, stop_reason=stopReason, usage=usage)


#Installs a fake client. A submission (a dict of edits) is submitted on the first turn, None is a
#reply that never calls a tool, and a list of turns is played back as given
@pytest.fixture
def fakeClient(monkeypatch):
    def install(reply, stopReason=None):
        if isinstance(reply, dict):
            turns = [submitTurn(reply)]
        elif reply is None:
            turns = [TEXT_TURN]
        else:
            turns = reply
        fake = SimpleNamespace(messages=FakeMessages(turns, stopReason))
        monkeypatch.setattr(optimizer, "client", fake)
        return fake.messages
    return install

#The tool results the optimizer sent back after a given turn (1-based)
def toolResults(messages, turn):
    return messages.lastRequest["messages"][turn * 2]["content"]

#Token counting returns a positive count for text and zero for empty input
def test_countTokens_counts_nonempty_text():
    assert optimizer.countTokens("Hello, world") > 0
    assert optimizer.countTokens("") == 0

#With no issues, the message is just the delimited prompt
def test_buildUserMessage_without_issues():
    message = optimizer.buildUserMessage("Write a poem.", [])
    assert message == f"{HEADER}\n{numberSentences('Write a poem.', counts=True)}"
    assert "Known issues" not in message

#Issues from Agent 1 are listed as bullets before the prompt
def test_buildUserMessage_with_issues():
    message = optimizer.buildUserMessage("Write a poem.", ["Filler words", "Blank lines"])
    assert message.startswith("Known issues found in prompt:\n")
    assert "- Filler words\n- Blank lines" in message
    assert message.endswith(f"{HEADER}\n{numberSentences('Write a poem.', counts=True)}")

#Rejected rewrites are shown with their reasons, between the issues and the prompt
#Attached files are named (never shown), so "this" isn't read as missing material; none, no section
def test_buildUserMessage_lists_attachments():
    context = optimizer.ToolContext(attachments=["report.pdf", "data.csv"])
    message = optimizer.buildUserMessage("Summarize this.", [], context=context)
    assert "- report.pdf\n- data.csv" in message
    assert "attached" not in optimizer.buildUserMessage("Summarize this.", []).lower()

def test_buildUserMessage_with_rejected_attempts():
    rejected = [RejectedAttempt("Write a story.", "Dropped the dragon.")]
    message = optimizer.buildUserMessage("Please write a dragon story.", ["Filler words"], rejected)

    assert "<rejected_rewrite number=\"1\">\nWrite a story.\n</rejected_rewrite>" in message
    assert "Rejected because: Dropped the dragon." in message
    assert message.index("- Filler words") < message.index("<rejected_rewrite")
    assert message.endswith(f"{HEADER}\n[1 · 6 tok] Please write a dragon story.")

#With no rejected attempts, no rejection section is added
def test_buildUserMessage_without_rejected_attempts():
    assert "rejected" not in optimizer.buildUserMessage("Write a poem.", [], []).lower()

#Rejected attempts given to optimizePrompt reach the LLM request
def test_optimizePrompt_forwards_rejected_attempts(fakeClient):
    messages = fakeClient(editsTo("Please write a dragon story.", "Write a dragon story."))
    rejected = [RejectedAttempt("Write a story.", "Dropped the dragon.")]
    optimizer.optimizePrompt("Please write a dragon story.", ["Filler words"], rejectedAttempts=rejected)

    userContent = messages.lastRequest["messages"][0]["content"]
    assert "Write a story." in userContent
    assert "Dropped the dragon." in userContent

#LLM call uses the cached optimizer system prompt and the tools, and applies the submitted edits
def test_callOptimizerLLM_sends_system_prompt(fakeClient):
    messages = fakeClient({"edits": [{"sentence": 1, "op": "delete", "find": "Please", "replaceWith": ""}]})
    result = optimizer.callOptimizerLLM("Please write a poem.", ["Filler words"])

    assert result.optimizedPrompt == "Write a poem."
    assert messages.lastRequest["system"] == [{
        "type": "text",
        "text": optimizer.OPTIMIZER_SYSTEM_PROMPT,
        "cache_control": {"type": "ephemeral", "ttl": optimizer.promptCacheTtl(False)},
    }]
    assert messages.lastRequest["tools"] is optimizer.OPTIMIZER_TOOLS
    assert messages.lastRequest["tool_choice"] == optimizer.OPTIMIZER_TOOL_CHOICE == {"type": "any"}
    #A one-turn run doesn't write the conversation to the cache: nothing would read it
    assert "cache_control" not in messages.lastRequest
    assert messages.lastRequest["output_config"] == {"effort": optimizer.OPTIMIZER_EFFORT}
    assert messages.lastRequest["thinking"] == optimizer.OPTIMIZER_THINKING
    assert messages.lastRequest["model"] == optimizer.OPTIMIZER_MODEL
    userContent = messages.lastRequest["messages"][0]["content"]
    assert "- Filler words" in userContent
    assert "[1 · 5 tok] Please write a poem." in userContent

#What each model accepts of the settings that turn the Optimizer's reasoning off (claude-api skill, 11/27/2026): the
#efforts it takes thinking "disabled" or "between_tools" at, and whether it takes a forced tool_choice. Every other
#request with these settings returns a 400 on every call, which the orchestrator only sees as a failed run
THINKING_OFF_EFFORTS = ("low", "medium", "high")
MODEL_ACCEPTS = {
    "claude-haiku-5-5": {"disabled": THINKING_OFF_EFFORTS, "between_tools": (), "forcedToolChoice": True},
    "claude-sonnet-5-5": {"disabled": (), "between_tools": THINKING_OFF_EFFORTS, "forcedToolChoice": False},
    "claude-opus-5-5": {"disabled": (), "between_tools": (), "forcedToolChoice": False},
}

#A model swap that keeps settings the new model rejects fails every Optimizer call (e.g. Sonnet 5.5 with "disabled"
#thinking and tool_choice "any"). A model missing from MODEL_ACCEPTS fails too, so its rules are looked up first
def test_model_accepts_thinking_and_tool_choice():
    accepts = MODEL_ACCEPTS.get(optimizer.OPTIMIZER_MODEL)
    assert accepts is not None, f"add {optimizer.OPTIMIZER_MODEL}'s thinking and tool_choice rules to MODEL_ACCEPTS"
    thinking = optimizer.OPTIMIZER_THINKING["type"]
    if thinking in ("disabled", "between_tools"):
        assert optimizer.OPTIMIZER_EFFORT in accepts[thinking]
    if optimizer.OPTIMIZER_TOOL_CHOICE["type"] in ("any", "tool"):
        assert accepts["forcedToolChoice"]

#A shorter rewrite produces correct token savings and percent
def test_optimizePrompt_computes_savings(fakeClient):
    original = "Please, could you kindly help me write a short story about a dragon? Thank you so much!"
    optimized = "Write a short story about a dragon."
    fakeClient({"edits": [{"sentence": 1, "op": "replace", "find": "Please, could you kindly help me write",
                           "replaceWith": "Write"},
                          {"sentence": 2, "op": "delete", "find": "", "replaceWith": ""}]})

    result = optimizer.optimizePrompt(original, mustPreserve=['task: write "a short story"'])
    originalTokens = optimizer.countTokens(original)
    optimizedTokens = optimizer.countTokens(optimized)

    assert isinstance(result, OptimizationResult)
    assert result.originalPrompt == original
    assert result.optimizedPrompt == optimized
    assert result.originalTokens == originalTokens
    assert result.optimizedTokens == optimizedTokens
    assert result.tokensSaved == originalTokens - optimizedTokens
    assert result.percentSaved == round((originalTokens - optimizedTokens) / originalTokens * 100, 2)
    #The changes and preserved constraints come from the pipeline, not from the model's output
    assert result.changes == ['"Please, could you kindly help me write" -> "Write"', 'removed "Thank you so much!"']
    assert result.preservedConstraints == ['task: write "a short story"']

#A submission with no edits keeps the original text
def test_optimizePrompt_unchanged_keeps_original(fakeClient):
    fakeClient(NO_EDITS)
    result = optimizer.optimizePrompt("Write a poem.")
    assert result.optimizedPrompt == "Write a poem."
    assert result.tokensSaved == 0
    assert result.changes == []

#A refused, truncated or never-submitted reply falls back to the original prompt
@pytest.mark.parametrize("reply, stopReason", [
    (None, None),
    (editsTo("Please write a poem.", "Write a poem"), "refusal"),
    (editsTo("Please write a poem.", "Write a"), "max_tokens"),
])
def test_optimizePrompt_unusable_reply_keeps_original(fakeClient, reply, stopReason):
    fakeClient(reply, stopReason)
    result = optimizer.optimizePrompt("Please write a poem.")
    assert result.optimizedPrompt == "Please write a poem."
    assert result.tokensSaved == 0
    assert result.changes == []

#A failed API call is raised, not hidden as "unchanged", so the orchestrator can record it
def test_optimizePrompt_api_error_is_raised(monkeypatch):
    def fail(**kwargs):
        raise APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    monkeypatch.setattr(optimizer, "client", SimpleNamespace(messages=SimpleNamespace(create=fail)))
    with pytest.raises(APIConnectionError):
        optimizer.optimizePrompt("Please write a poem.")

#Deleting every sentence never returns an empty prompt: the local checks refuse it
def test_optimizePrompt_empty_rewrite_keeps_original(fakeClient):
    fakeClient({"edits": [{"sentence": 1, "op": "delete", "find": "", "replaceWith": ""}]})
    result = optimizer.optimizePrompt("Please write a poem.")
    assert result.optimizedPrompt == "Please write a poem."

#A longer rewrite never reports negative savings
def test_optimizePrompt_never_negative(fakeClient):
    fakeClient({"edits": [{"sentence": 1, "op": "replace", "find": "story",
                           "replaceWith": "short story about a dragon with lots of extra added words"}]})
    result = optimizer.optimizePrompt("Write a story.")
    assert result.tokensSaved == 0
    assert result.percentSaved == 0.0

#Empty prompt avoids division by zero
def test_optimizePrompt_empty_prompt(fakeClient):
    fakeClient(NO_EDITS)
    result = optimizer.optimizePrompt("")
    assert result.originalTokens == 0
    assert result.percentSaved == 0.0

#Issues default to an empty list when not provided
def test_optimizePrompt_default_issues(fakeClient):
    messages = fakeClient(NO_EDITS)
    optimizer.optimizePrompt("Write a poem.")
    assert "Known issues" not in messages.lastRequest["messages"][0]["content"]

#Table shows both prompts with their token counts and costs
def test_formatComparisonTable_contains_prompts_and_counts():
    result = OptimizationResult(
        originalPrompt="Please kindly write a poem.",
        optimizedPrompt="Write a poem.",
        originalTokens=6,
        optimizedTokens=4,
        tokensSaved=2,
        percentSaved=33.33,
    )
    table = optimizer.formatComparisonTable(result)

    assert "Please kindly write a poem." in table
    assert "Write a poem." in table
    assert "| Original " in table and "| Optimized " in table
    assert "33.33%" in table
    assert "Tokens" in table and "Cost / 1K Runs" in table

#Long prompts wrap onto multiple lines and every line has the same width
def test_formatComparisonTable_wraps_long_prompts():
    longPrompt = "word " * 40
    result = OptimizationResult(longPrompt, "word", 40, 1, 39, 97.5)
    table = optimizer.formatComparisonTable(result, promptWidth=20)

    lines = table.split("\n")
    assert len({len(line) for line in lines}) == 1
    assert all(len(line) < 80 for line in lines)

#Each example's edits produce its result, and a changed one saves tokens and passes the local checks,
#so the examples never teach a rewrite submit_rewrite would refuse
@pytest.mark.parametrize("prompt, submission, result", optimizer.OPTIMIZER_EXAMPLES)
def test_examples_are_consistent(prompt, submission, result):
    applied = applyEdits(prompt, submission.edits)
    assert applied.problems == []
    assert applied.text == result
    if not submission.edits:
        assert result == prompt
    else:
        assert optimizer.countTokens(result) < optimizer.countTokens(prompt)
        assert optimizer.findRewriteProblems(prompt, result) == []

#Each conversation example's edits produce its result, pass the local checks, and add no word that neither the prompt
#nor what the person said has, so it teaches working their detail in without inventing one (the 11/23 version of this
#example had no conversation and taught adding "React portfolio" from nowhere)
@pytest.mark.parametrize("conversation, prompt, submission, reply, result", optimizer.OPTIMIZER_CONVERSATION_EXAMPLES)
def test_conversation_examples_are_consistent(conversation, prompt, submission, reply, result):
    applied = applyEdits(prompt, submission.edits)
    assert applied.problems == [] and applied.text == result
    assert optimizer.findRewriteProblems(prompt, result) == []
    said = " ".join(optimizer.userMessages(conversation))
    assert optimizer.addedWords(f"{prompt} {said}", submission.edits, result) == []
    assert optimizer.addedWords(prompt, submission.edits, result) != []
    assert reply and f'"reply": "{reply}"' in optimizer.OPTIMIZER_SYSTEM_PROMPT
    assert optimizer.renderConversation(conversation) in optimizer.OPTIMIZER_SYSTEM_PROMPT

#The examples teach both outcomes, so the model doesn't learn to always rewrite
def test_examples_include_unchanged_cases():
    assert sum(not submission.edits for _, submission, _ in optimizer.OPTIMIZER_EXAMPLES) >= 2

#One example is a long prompt, where the Optimizer earns most of its saving, with a whole sentence deleted that the
#free pass can't touch: a request repeated sentences later in other words, which no local rule finds
def test_examples_include_a_long_prompt_with_a_distant_repeat():
    long = [(prompt, submission) for prompt, submission, _ in optimizer.OPTIMIZER_EXAMPLES
            if optimizer.countTokens(prompt) >= 70]
    assert long
    prompt, submission = long[0]
    assert localEdits(prompt)[0] == prompt.strip()
    wholeDeletes = [edit.sentence for edit in submission.edits if edit.op == "delete" and not edit.find]
    assert wholeDeletes and max(wholeDeletes) >= 3

#Code in an example survives the edits character for character
def test_code_example_keeps_code_block():
    codeExamples = [(p, r) for p, _, r in optimizer.OPTIMIZER_EXAMPLES if "```" in p]
    assert codeExamples
    for prompt, result in codeExamples:
        codeBlock = prompt[prompt.index("```"):prompt.rindex("```") + 3]
        assert codeBlock in result

#Every example is rendered into the system prompt, its input numbered exactly as a real prompt is
def test_system_prompt_contains_examples():
    for prompt, submission, result in optimizer.OPTIMIZER_EXAMPLES:
        assert numberSentences(prompt, counts=True) in optimizer.OPTIMIZER_SYSTEM_PROMPT
        assert optimizer.renderSubmission(submission) in optimizer.OPTIMIZER_SYSTEM_PROMPT
        assert f"<result>\n{result}\n</result>" in optimizer.OPTIMIZER_SYSTEM_PROMPT

#The system prompt is long enough to be cached (Sonnet 5.5's minimum is 512 tokens), with margin
#since this is a ChatGPT-tokenizer estimate of a Claude count
def test_system_prompt_is_cacheable():
    assert optimizer.countTokens(optimizer.OPTIMIZER_SYSTEM_PROMPT) > 512 * 1.5

#No example reuses a prompt the __main__ cases test, so passing those cases still means something
def test_examples_do_not_reuse_main_cases():
    source = Path(optimizer.__file__).read_text(encoding="utf-8")
    mainBlock = source[source.index('if __name__ == "__main__":'):]
    for prompt, _, _ in optimizer.OPTIMIZER_EXAMPLES:
        assert prompt[:40] not in mainBlock

#Must-preserve items are listed before the prompt; the section is left out when there are none
def test_buildUserMessage_with_must_preserve():
    message = optimizer.buildUserMessage("Please write a 300-word bio.", [], mustPreserve=['task: write "a bio"', "number: 300"])
    assert "must keep" in message and '- task: write "a bio"' in message and "- number: 300" in message
    assert message.index("number: 300") < message.index(HEADER)
    assert "must keep" not in optimizer.buildUserMessage("Write a poem.", [])

#optimizePrompt passes the must-preserve list through to the LLM message
def test_optimizePrompt_forwards_must_preserve(fakeClient):
    messages = fakeClient(NO_EDITS)
    optimizer.optimizePrompt("Please write a 300-word bio.", mustPreserve=["number: 300"])
    assert "- number: 300" in messages.lastRequest["messages"][0]["content"]

#The system prompt tells the Optimizer to keep options optional and never resolve vagueness itself
def test_system_prompt_keeps_options_and_vagueness():
    assert "maybe add tests" in optimizer.OPTIMIZER_SYSTEM_PROMPT
    assert "keep it exactly as vague" in optimizer.OPTIMIZER_SYSTEM_PROMPT

#Every tool ends the task, so a clean rewrite takes one API call
def test_every_tool_ends_the_task(fakeClient):
    assert [tool["name"] for tool in optimizer.OPTIMIZER_TOOLS] == [
        optimizer.SUBMIT_TOOL, optimizer.LOCAL_TOOL, optimizer.ASK_TOOL]
    messages = fakeClient(editsTo("Please write a poem.", "Write a poem."))
    optimizer.callOptimizerLLM("Please write a poem.", [])
    assert len(messages.requests) == 1

LOCAL = OptimizationResult(originalPrompt="Hi! Please write a poem about rain. Thanks!",
                           optimizedPrompt="Write a poem about rain.", originalTokens=14, optimizedTokens=7,
                           tokensSaved=7, percentSaved=50.0, changes=["removed politeness and filler: 'Hi!'"])

#The tools are sent on every call even when a run doesn't offer them, so the cached prefix never changes
def test_tools_are_the_same_whatever_is_offered(fakeClient):
    messages = fakeClient(NO_EDITS)
    optimizer.optimizePrompt("Please write a poem.", localResult=LOCAL, questions=["Q?"], maxQuestions=2)
    assert messages.lastRequest["tools"] is optimizer.OPTIMIZER_TOOLS

#Choosing the local rewrite returns it as is, marked "local"
def test_optimizePrompt_local_choice(fakeClient):
    fakeClient([[toolUse(optimizer.LOCAL_TOOL, {"reason": "Nothing more to cut."})]])
    result = optimizer.optimizePrompt(LOCAL.originalPrompt, localResult=LOCAL)
    assert result.action == "local"
    assert result.optimizedPrompt == LOCAL.optimizedPrompt
    assert result.tokensSaved == LOCAL.tokensSaved

#Asking keeps the original prompt, saves nothing, and returns the questions
def test_optimizePrompt_ask_user(fakeClient):
    fakeClient([[toolUse(optimizer.ASK_TOOL, {"questions": ["What goes wrong?"], "reason": "Nothing attached."})]])
    result = optimizer.optimizePrompt("Please fix this.", questions=["What goes wrong?"], maxQuestions=3)
    assert result.action == "ask_user"
    assert result.questions == ["What goes wrong?"]
    assert result.optimizedPrompt == "Please fix this."
    assert result.tokensSaved == 0

#A tool the run doesn't offer is refused, and the model can still submit on the next turn
@pytest.mark.parametrize("name, toolInput", [
    (optimizer.LOCAL_TOOL, {"reason": "r"}),
    (optimizer.ASK_TOOL, {"questions": ["Who is it for?"], "reason": "r"}),
])
def test_unoffered_tool_is_refused(fakeClient, name, toolInput):
    messages = fakeClient([[toolUse(name, toolInput)], submitTurn(editsTo("Please write a poem.", "Write a poem."), "toolu_2")])
    result = optimizer.optimizePrompt("Please write a poem.")
    assert toolResults(messages, 1)[0]["is_error"] is True
    assert result.action == "rewrite"
    assert result.optimizedPrompt == "Write a poem."

#ask_user drops blank, repeated and already answered questions, and asks at most maxQuestions
def test_runTool_ask_user_cleans_questions():
    context = optimizer.ToolContext(maxQuestions=2, answered=["Who is it for?"])
    toolInput = {"questions": [" How long? ", "", "who is it for?", "How long?", "Which tone?", "Which format?"],
                 "reason": "r"}
    content, isError, choice = optimizer.runTool(optimizer.ASK_TOOL, toolInput, "Write a post.", context)
    assert isError is False
    assert choice.questions == ["How long?", "Which tone?"]

#ask_user with only answered questions is refused
def test_runTool_ask_user_refuses_answered_questions():
    context = optimizer.ToolContext(maxQuestions=2, answered=["Who is it for?"])
    content, isError, choice = optimizer.runTool(optimizer.ASK_TOOL, {"questions": ["Who is it for?"], "reason": "r"},
                                                 "Write a post.", context)
    assert isError is True and choice is None

#ask_user is offered only when there are questions to suggest
def test_optimizePrompt_no_questions_no_ask(fakeClient):
    messages = fakeClient([[toolUse(optimizer.ASK_TOOL, {"questions": ["Who?"], "reason": "r"})],
                           submitTurn(NO_EDITS, "toolu_2")])
    optimizer.optimizePrompt("Please write a poem.", questions=[], maxQuestions=3)
    assert toolResults(messages, 1)[0]["is_error"] is True

#A submission is checked against checkAgainst when set, so a number the person gave in an answer may be used
def test_submission_checked_against_answers():
    prompt = "Please write a blog post about remote work.\n\nHow long should it be? 300 words"
    context = optimizer.ToolContext(checkAgainst="Please write a blog post about remote work.\n\n300 words")
    text = "Write a 300-word blog post about remote work."
    assert optimizer.runTool(optimizer.SUBMIT_TOOL, editsTo("Write a blog post.", text), "Write a blog post.")[1] is True
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, editsTo(prompt, text), prompt, context)
    assert isError is False, content

#The message shows the conversation, the questions that may be asked and the local rewrite, before the prompt,
#which stays the person's own
def test_buildUserMessage_with_offers():
    context = optimizer.ToolContext(localRewrite="Write a poem.", maxQuestions=2)
    conversation = [optimizer.ChatMessage("assistant", "Quick one:", questions=["About what?"]),
                    optimizer.ChatMessage("user", "rain")]
    message = optimizer.buildUserMessage("Please write a poem.", [], conversation=conversation,
                                         questions=["How long?"], context=context, localSaved=3)
    assert "CONVERSATION" in message
    assert "You: Quick one:\n  (asked: About what?)\nPerson: rain" in message
    assert "at most 2" in message and "- How long?" in message
    assert "<local_rewrite>\nWrite a poem.\n</local_rewrite>" in message and "saves 3 tokens" in message
    assert message.endswith(f"{HEADER}\n[1 · 5 tok] Please write a poem.")

#Without offers, none of those sections are added
def test_buildUserMessage_without_offers():
    message = optimizer.buildUserMessage("Write a poem.", [], questions=["How long?"])
    assert message == f"{HEADER}\n{numberSentences('Write a poem.', counts=True)}"

#Every tool is strict, and submit_rewrite takes only edits, each one closed and with every field required
def test_tools_are_strict():
    for tool in optimizer.OPTIMIZER_TOOLS:
        assert tool["strict"] is True
        assert tool["input_schema"]["additionalProperties"] is False
    submit = next(t for t in optimizer.OPTIMIZER_TOOLS if t["name"] == optimizer.SUBMIT_TOOL)
    assert submit["input_schema"]["required"] == ["edits", "reply"]
    #Every tool carries the reply to the person for the chat
    assert all("reply" in tool["input_schema"]["required"] for tool in optimizer.OPTIMIZER_TOOLS)
    item = submit["input_schema"]["properties"]["edits"]["items"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == set(item["properties"]) == {"sentence", "op", "find", "replaceWith"}

#A submission that drops a lock is refused with the reasons, and the fixed one is accepted
def test_callOptimizerLLM_refuses_broken_submission(fakeClient):
    original = "Could you please write a bio for our CEO in under 300 words? Thanks!"
    messages = fakeClient([
        submitTurn(editsTo(original, "Write a bio for our CEO.")),
        submitTurn(editsTo(original, "Write a bio for our CEO in under 300 words."), "toolu_2"),
    ])
    result = optimizer.callOptimizerLLM(original, [])

    assert result.optimizedPrompt == "Write a bio for our CEO in under 300 words."
    [refusal] = toolResults(messages, 1)
    assert refusal["is_error"] is True
    assert refusal["content"].startswith("Refused.")
    assert "300" in refusal["content"]

#UNAPPLIABLE edits: sentence 9 doesn't exist
UNAPPLIABLE = {"edits": [{"sentence": 9, "op": "delete", "find": "", "replaceWith": ""}]}

#A model refused for a different reason each turn stops after MAX_TOOL_TURNS calls
def test_callOptimizerLLM_stops_at_turn_cap(fakeClient):
    original = "Could you please write a bio in under 300 words? Thanks!"
    messages = fakeClient([
        submitTurn(editsTo(original, "Write a bio."), "toolu_1"), #local checks: the 300-word limit is gone
        submitTurn(UNAPPLIABLE, "toolu_2"),
        [toolUse(optimizer.SUBMIT_TOOL, {"optimizedPrompt": "Write a bio."}, "toolu_3")], #invalid input
        [toolUse(optimizer.LOCAL_TOOL, {"reason": "x"}, "toolu_4")], #no local rewrite offered
    ])
    assert optimizer.callOptimizerLLM(original, []) is None
    assert len(messages.requests) == optimizer.MAX_TOOL_TURNS

#Two refusals for the same reason end the run, even with turns left
def test_callOptimizerLLM_stops_after_repeated_refusal(fakeClient):
    original = "Could you please write a bio in under 300 words? Thanks!"
    messages = fakeClient(editsTo(original, "Write a bio."))
    context = optimizer.ToolContext()
    assert optimizer.callOptimizerLLM(original, [], context=context) is None
    assert len(messages.requests) == optimizer.MAX_REFUSALS_OF_A_KIND < optimizer.MAX_TOOL_TURNS
    assert context.refusals == {optimizer.REFUSAL_CHECKS: optimizer.MAX_REFUSALS_OF_A_KIND}

#A refusal limit for a kind (ToolContext.refusalLimits) ends the run sooner than MAX_REFUSALS_OF_A_KIND: here the first
#too-small saving. Other kinds keep the default
def test_callOptimizerLLM_stops_at_a_kinds_refusal_limit(fakeClient):
    original = "Could you please write a bio in under 300 words? Thanks!"
    messages = fakeClient(editsTo(original, "Could you write a bio in under 300 words? Thanks!"))
    context = optimizer.ToolContext(minTokensSaved=5, refusalLimits={optimizer.REFUSAL_SAVING: 1})
    assert optimizer.callOptimizerLLM(original, [], context=context) is None
    assert len(messages.requests) == 1
    assert context.refusals == {optimizer.REFUSAL_SAVING: 1}
    assert context.refusalLimit(optimizer.REFUSAL_CHECKS) == optimizer.MAX_REFUSALS_OF_A_KIND

#optimizePrompt passes refusalLimits on to the run's ToolContext
def test_optimizePrompt_passes_refusal_limits(fakeClient):
    original = "Could you please write a bio in under 300 words? Thanks!"
    messages = fakeClient(editsTo(original, "Could you write a bio in under 300 words? Thanks!"))
    result = optimizer.optimizePrompt(original, minTokensSaved=5, refusalLimits={optimizer.REFUSAL_SAVING: 1})
    assert len(messages.requests) == 1
    assert result.optimizedPrompt == original

#Refusals for the same reason count whether they come in a row or not
def test_callOptimizerLLM_counts_refusals_not_in_a_row(fakeClient):
    original = "Could you please write a bio in under 300 words? Thanks!"
    messages = fakeClient([
        submitTurn(editsTo(original, "Write a bio."), "toolu_1"),
        submitTurn(UNAPPLIABLE, "toolu_2"),
        submitTurn(editsTo(original, "Write a bio, please."), "toolu_3"),
        submitTurn(editsTo(original, "Write a bio in under 300 words."), "toolu_4"),
    ])
    assert optimizer.callOptimizerLLM(original, []) is None
    assert len(messages.requests) == 3

#The caller can give a run fewer turns than MAX_TOOL_TURNS, and never more
@pytest.mark.parametrize("maxTurns, calls", [(1, 1), (optimizer.MAX_TOOL_TURNS + 3, optimizer.MAX_TOOL_TURNS)])
def test_optimizePrompt_turn_budget(fakeClient, maxTurns, calls):
    original = "Could you please write a bio in under 300 words? Thanks!"
    messages = fakeClient([
        submitTurn(editsTo(original, "Write a bio."), "toolu_1"),
        submitTurn(UNAPPLIABLE, "toolu_2"),
        [toolUse(optimizer.SUBMIT_TOOL, {"optimizedPrompt": "Write a bio."}, "toolu_3")],
        [toolUse(optimizer.LOCAL_TOOL, {"reason": "x"}, "toolu_4")],
        [toolUse(optimizer.ASK_TOOL, {"questions": ["Who?"], "reason": "x"}, "toolu_5")],
    ])
    result = optimizer.optimizePrompt(original, maxTurns=maxTurns)
    assert len(messages.requests) == calls
    assert result.optimizedPrompt == original

#Each kind of refused tool call is counted under its own reason
def test_runTool_counts_refusals_by_kind():
    context = optimizer.ToolContext(minTokensSaved=50)
    prompt = "Could you please write a bio in under 300 words? Thanks!"
    optimizer.runTool(optimizer.SUBMIT_TOOL, {"optimizedPrompt": "x"}, prompt, context)
    optimizer.runTool(optimizer.SUBMIT_TOOL, UNAPPLIABLE, prompt, context)
    optimizer.runTool(optimizer.SUBMIT_TOOL, editsTo(prompt, "Write a bio."), prompt, context)
    optimizer.runTool(optimizer.SUBMIT_TOOL, editsTo(prompt, "Write a bio in under 300 words."), prompt, context)
    optimizer.runTool(optimizer.LOCAL_TOOL, {"reason": "x"}, prompt, context)
    optimizer.runTool("made_up_tool", {}, prompt, context)
    assert context.refusals == {optimizer.REFUSAL_INVALID: 1, optimizer.REFUSAL_UNAPPLIABLE: 1,
                                optimizer.REFUSAL_CHECKS: 1, optimizer.REFUSAL_SAVING: 1,
                                optimizer.REFUSAL_UNAVAILABLE: 2}
    assert context.repeatedRefusal() == optimizer.REFUSAL_UNAVAILABLE

#Every turn has to call a tool, so a turn without one (only possible with tool_choice "auto") ends the run
#instead of paying for a reminder turn
def test_callOptimizerLLM_without_a_tool_call_stops(fakeClient):
    messages = fakeClient([TEXT_TURN, submitTurn(editsTo("Please write a poem.", "Write a poem."))])
    assert optimizer.callOptimizerLLM("Please write a poem.", []) is None
    assert len(messages.requests) == 1

#From the second turn on, the conversation is cached for the turn after it
def test_conversation_is_cached_only_after_the_first_turn(fakeClient):
    original = "Could you please write a bio for our CEO in under 300 words? Thanks!"
    messages = fakeClient([
        submitTurn(editsTo(original, "Write a bio for our CEO."), "toolu_1"),
        submitTurn(editsTo(original, "Write a bio for our CEO in under 300 words."), "toolu_2"),
    ])
    assert optimizer.callOptimizerLLM(original, []) is not None
    first, second = messages.requests
    assert "cache_control" not in first and second["cache_control"] == {"type": "ephemeral"}

#A submission with no edits isn't checked, since it is the original
def test_runTool_unchanged_submission_skips_check():
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, NO_EDITS, "Write a bio in under 300 words.")
    assert (content, isError) == ("Submitted.", False)
    assert submitted.unchanged is True

#A tool that no longer exists, or never did, is reported as an error
@pytest.mark.parametrize("name", ["check_rewrite", "count_tokens", "delete_everything"])
def test_runTool_unknown_tool(name):
    assert optimizer.runTool(name, {}, "")[1] is True

#An invalid submission is an error result, not a crash
def test_runTool_invalid_submission():
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, {"optimizedPrompt": "x"}, "Write x.")
    assert isError is True and submitted is None
    assert content.startswith("Invalid submission")

#Every tool call in one turn gets a result, all in one message
def test_callOptimizerLLM_answers_parallel_calls_together(fakeClient):
    original = "Please write a bio in under 300 words."
    broken = editsTo(original, "Write a bio.")
    messages = fakeClient([
        [toolUse(optimizer.SUBMIT_TOOL, broken, "toolu_1"), toolUse(optimizer.SUBMIT_TOOL, UNAPPLIABLE, "toolu_2")],
        submitTurn(editsTo(original, "Write a bio in under 300 words."), "toolu_3"),
    ])
    optimizer.callOptimizerLLM(original, [])
    assert [r["tool_use_id"] for r in toolResults(messages, 1)] == ["toolu_1", "toolu_2"]

#Type rules are listed after the issues and before the prompt, one bullet per type
def test_buildUserMessage_with_type_rules():
    message = optimizer.buildUserMessage("Please fix my code.", ["Filler words"],
                                         typeRules="Code prompt: never change code.\nSecurity prompt: keep every rule.")
    assert "Rules for this kind of prompt:\n- Code prompt: never change code.\n- Security prompt: keep every rule." in message
    assert message.index("- Filler words") < message.index("Rules for this kind") < message.index(HEADER)

#Without type rules, no section is added
def test_buildUserMessage_without_type_rules():
    assert "Rules for this kind" not in optimizer.buildUserMessage("Write a poem.", [])


#Records each rewrite it's asked to validate and plays back scripted verdicts, like the orchestrator's
#SubmissionValidator without the Validator call
class FakeValidate:
    def __init__(self, *verdicts):
        self.verdicts = list(verdicts)
        self.rewrites = []

    def __call__(self, rewrite):
        self.rewrites.append(rewrite.optimizedPrompt)
        passed = self.verdicts[min(len(self.rewrites), len(self.verdicts)) - 1]
        return optimizer.ValidationResult("original", rewrite.optimizedPrompt, 8 if passed else 3, passed,
                                          "Fine." if passed else "Dropped the dragon.")

POLITE = "Hi there! Please write me a short story about a brave dragon. Thank you so much, I really appreciate it!"
STORY = "Write a short story about a brave dragon."

#A submission that saves too little is refused with the measured saving, and an unchanged one then ends the run
def test_submission_saving_too_little_is_refused(fakeClient):
    messages = fakeClient([submitTurn({"edits": [{"sentence": 1, "op": "delete", "find": "", "replaceWith": ""}]}),
                           submitTurn(NO_EDITS, "toolu_2")])
    result = optimizer.optimizePrompt(POLITE, minTokensSaved=10, minPercentSaved=2.0)
    assert "must cut at least 10 of them" in messages.requests[0]["messages"][0]["content"]
    [refusal] = toolResults(messages, 1)
    assert refusal["is_error"] is True
    assert "saves 3 tokens" in refusal["content"] and "at least 10 tokens" in refusal["content"]
    assert result.optimizedPrompt == POLITE

#With a minimum saving, the message gives the prompt's size and the fewest tokens to cut, before the prompt
def test_buildUserMessage_with_saving_minimum():
    context = optimizer.ToolContext(minTokensSaved=5, minPercentSaved=2.0)
    message = optimizer.buildUserMessage(POLITE, [], context=context)
    assert f"This prompt is {optimizer.localTokenCount(POLITE)} tokens" in message
    assert "must cut at least 5 of them" in message
    assert message.index("must cut") < message.index(HEADER)

#No minimum, or a zero one (a prompt with answers), adds no saving line
@pytest.mark.parametrize("minimum", [None, 0])
def test_buildUserMessage_without_saving_minimum(minimum):
    context = optimizer.ToolContext(minTokensSaved=minimum)
    assert "must cut" not in optimizer.buildUserMessage(POLITE, [], context=context)

#The number the message asks for is the saving check's own bar: the larger of the token and percent minimums.
#A rewrite cutting exactly that many passes, one token less is refused
def test_tokensToSave_matches_the_saving_check(monkeypatch):
    counts = {"short": 30, "long": 400, "cut 8": 392, "cut 7": 393}
    monkeypatch.setattr(optimizer, "localTokenCount", counts.__getitem__)
    monkeypatch.setattr(optimizer_tokens, "localTokenCount", counts.__getitem__)
    monkeypatch.setattr(optimizer, "findRewriteProblems", lambda original, rewrite: [])
    context = optimizer.ToolContext(minTokensSaved=5, minPercentSaved=2.0)
    assert optimizer.tokensToSave("short", context) == 5
    assert optimizer.tokensToSave("long", context) == 8
    assert optimizer.findSubmissionProblems(makeRewrite("cut 8"), "long", context) is None
    assert optimizer.findSubmissionProblems(makeRewrite("cut 7"), "long", context).startswith("Refused")

#With a zero minimum (a prompt with answers), only a rewrite longer than the prompt is refused
def test_submission_longer_than_prompt_is_refused():
    context = optimizer.ToolContext(minTokensSaved=0)
    longer = editsTo(STORY, STORY + " Make it good.")
    assert optimizer.runTool(optimizer.SUBMIT_TOOL, longer, STORY, context)[1] is True
    shorter = {"edits": [{"sentence": 1, "op": "delete", "find": "brave", "replaceWith": ""}]}
    assert optimizer.runTool(optimizer.SUBMIT_TOOL, shorter, STORY, context)[1] is False

#A failed validation is refused with the reviewer's reasoning, and the fixed rewrite is accepted
def test_failed_validation_is_refused_then_fixed(fakeClient):
    validate = FakeValidate(False, True)
    messages = fakeClient([submitTurn(editsTo(POLITE, "Write a short story about a dragon.")),
                           submitTurn(editsTo(POLITE, STORY), "toolu_2")])
    result = optimizer.optimizePrompt(POLITE, minTokensSaved=5, validate=validate)
    [refusal] = toolResults(messages, 1)
    assert refusal["is_error"] is True
    assert "Dropped the dragon." in refusal["content"] and "1 review left" in refusal["content"]
    assert validate.rewrites == ["Write a short story about a dragon.", STORY]
    assert result.optimizedPrompt == STORY

#Validation only runs once the local checks pass, so a broken rewrite never costs a Validator call
def test_local_problems_are_refused_before_validating(fakeClient):
    validate = FakeValidate(True)
    original = "Could you please write a bio for our CEO in under 300 words? Thanks!"
    fakeClient([submitTurn(editsTo(original, "Write a bio for our CEO.")),
                submitTurn(editsTo(original, "Write a bio for our CEO in under 300 words."), "toolu_2")])
    optimizer.optimizePrompt(original, validate=validate)
    assert validate.rewrites == ["Write a bio for our CEO in under 300 words."]

#A dropped rule (REVIEWABLE_PROBLEMS) is left to the Validator when there is one, with the problem as a warning, and
#refused locally when there isn't. A changed number is refused either way, without a Validator call
def test_reviewable_problems_go_to_the_validator():
    prompt = "Write SQL for the user table. Always use parameterized queries to prevent SQL injection."
    validate = FakeValidate(True)
    dropped = Rewrite("Write SQL for the user table.")
    assert optimizer.findSubmissionProblems(dropped, prompt, optimizer.ToolContext(validate=validate)) is None
    assert validate.rewrites == ["Write SQL for the user table."]
    assert len(dropped.warnings) == 1 and dropped.warnings[0].startswith("constraint dropped")

    refusal = optimizer.findSubmissionProblems(Rewrite("Write SQL for the user table."), prompt, optimizer.ToolContext())
    assert refusal.startswith("Refused") and "constraint dropped" in refusal

    numbers = "Write a bio in under 300 words. Always use parameterized queries."
    validate = FakeValidate(True)
    changed = Rewrite("Write a bio in under 200 words. Always use parameterized queries.")
    refusal = optimizer.findSubmissionProblems(changed, numbers, optimizer.ToolContext(validate=validate))
    assert refusal.startswith("Refused") and '"300"' in refusal
    assert validate.rewrites == []

#Once every validation has failed, the run stops without spending the remaining turns
def test_loop_stops_when_validations_run_out(fakeClient):
    validate = FakeValidate(False)
    messages = fakeClient(editsTo(POLITE, STORY))
    result = optimizer.optimizePrompt(POLITE, validate=validate)
    assert len(validate.rewrites) == optimizer.MAX_VALIDATIONS
    assert len(messages.requests) == optimizer.MAX_VALIDATIONS
    assert result.optimizedPrompt == POLITE and result.tokensSaved == 0

#After an accepted submission, a second one in the same turn isn't run, so it can't spend a validation
def test_parallel_submission_after_accepted_one_is_skipped(fakeClient):
    validate = FakeValidate(True)
    fakeClient([[toolUse(optimizer.SUBMIT_TOOL, editsTo(POLITE, STORY), "toolu_1"),
                 toolUse(optimizer.SUBMIT_TOOL, editsTo(POLITE, "Write a dragon story."), "toolu_2")]])
    result = optimizer.optimizePrompt(POLITE, validate=validate)
    assert validate.rewrites == [STORY]
    assert result.optimizedPrompt == STORY

#Edits that leave the prompt as it was count as unchanged, so they're never validated
def test_copy_of_prompt_is_unchanged():
    validate = FakeValidate(True)
    context = optimizer.ToolContext(minTokensSaved=0, validate=validate)
    sameWords = {"edits": [{"sentence": 1, "op": "replace", "find": "brave", "replaceWith": "brave"}]}
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, sameWords, STORY, context)
    assert (content, isError) == ("Submitted.", False)
    assert submitted.unchanged is True and validate.rewrites == []

#rewriteResult keeps the prompt for a missing or unchanged rewrite and never reports a negative saving
def test_rewriteResult():
    assert optimizer.rewriteResult(STORY, None).optimizedPrompt == STORY
    kept = optimizer.rewriteResult(STORY, makeRewrite("Something else", unchanged=True))
    assert kept.optimizedPrompt == STORY and kept.tokensSaved == 0
    longer = optimizer.rewriteResult(STORY, makeRewrite(STORY + " Make it long and detailed."))
    assert longer.tokensSaved == 0 and longer.percentSaved == 0.0
    shorter = optimizer.rewriteResult(POLITE, makeRewrite(STORY))
    assert shorter.tokensSaved > 0 and shorter.changes == ["removed politeness phrasing"]

#Edits that can't be applied are refused with each problem, so the model can fix them
def test_runTool_refuses_edits_that_cannot_apply():
    bad = {"edits": [{"sentence": 4, "op": "delete", "find": "", "replaceWith": ""}]}
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, bad, STORY)
    assert isError is True and submitted is None
    assert content.startswith("Refused. These edits can't be applied") and "no sentence 4" in content

#An accepted submission reports the run's must-keep list as its preserved constraints, and whether its
#deletions are covered
def test_runTool_rewrite_carries_pipeline_fields():
    prompt = "Summarize the report. Keep it short. Make it short."
    context = optimizer.ToolContext(mustPreserve=['task: summarize "the report"'])
    covered = {"edits": [{"sentence": 3, "op": "delete", "find": "", "replaceWith": ""}]}
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, covered, prompt, context)
    assert isError is False, content
    assert submitted.optimizedPrompt == "Summarize the report. Keep it short."
    assert submitted.preservedConstraints == ['task: summarize "the report"']
    assert submitted.coveredDeletions is True
    reworded = {"edits": [{"sentence": 3, "op": "replace", "find": "Make it short", "replaceWith": "Be brief"}]}
    assert optimizer.runTool(optimizer.SUBMIT_TOOL, reworded, prompt, context)[2].coveredDeletions is False

#No edits is unchanged even when the prompt has blank lines the joined sentences would collapse
def test_runTool_no_edits_is_unchanged_with_blank_lines():
    context = optimizer.ToolContext(minTokensSaved=5, minPercentSaved=2.0)
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, NO_EDITS,
                                                    "Write a poem about the sea.\n\n\n\nMake it rhyme.", context)
    assert (content, isError) == ("Submitted.", False) and submitted.unchanged is True

#The saving bar is checked on the local count it was set on, for every target: a Claude count (~1.48x higher, from
#an API call) never decides whether a rewrite saves enough, and the system prompt names no fixed number
def test_saving_check_uses_the_local_count_for_claude(monkeypatch):
    def noTargetCount(*args, **kwargs):
        raise AssertionError("the saving check used the target's count")
    monkeypatch.setattr(optimizer, "countTokens", noTargetCount)
    monkeypatch.setattr(optimizer, "findRewriteProblems", lambda original, rewrite: [])
    context = optimizer.ToolContext(minTokensSaved=5, minPercentSaved=0.0, target="claude")
    assert "must cut at least 5" in optimizer.buildUserMessage(POLITE, [], context=context)
    assert optimizer.findSubmissionProblems(makeRewrite("Write me a short story about a brave dragon."), POLITE,
                                            context) is None
    assert "5 tokens" not in optimizer.OPTIMIZER_SYSTEM_PROMPT

#A person waits on every call, so the clients give up and retry sooner than the SDK's defaults (10 minutes, 2 retries)
def test_clients_are_set_for_a_waiting_person():
    assert optimizer.client.timeout == optimizer.OPTIMIZER_TIMEOUT_SECONDS
    assert optimizer.client.max_retries == optimizer.OPTIMIZER_MAX_RETRIES == 1
    assert optimizer_validator.client.timeout == optimizer_validator.VALIDATOR_TIMEOUT_SECONDS
    assert optimizer_validator.client.max_retries == optimizer_validator.VALIDATOR_MAX_RETRIES == 1

#The Auditor's findings are listed with the sentence numbers the prompt is shown with, in place of the plain issues
def test_buildUserMessage_lists_findings_with_sentence_numbers():
    from agents.audit.auditor import AuditFinding, FindingSpan, FINDING_FILLER, FINDING_WORDY_PHRASES, FINDING_ADVERBS
    findings = [
        AuditFinding(FINDING_FILLER, "About 6 of 20 tokens are filler: 'Hi!'", True, "About 6 of 20 tokens are filler",
                     (FindingSpan("Hi!", (1,)), FindingSpan("just", (2,)), FindingSpan("just", (2,)))),
        AuditFinding(FINDING_WORDY_PHRASES, "wordy", True, "About 5 tokens are wordy phrases",
                     (FindingSpan("in order to", (2,), "to"), FindingSpan("prior to", ()))),
        AuditFinding(FINDING_ADVERBS, "Lots of adverbs (4 of 20 words)", False, "Lots of adverbs (4 of 20 words)"),
    ]
    message = optimizer.buildUserMessage("Hi! Write it just in order to test.", ["plain issue"], findings=findings)
    assert message.startswith("Known issues found in prompt ([n] is the sentence number below):\n")
    assert "- About 6 of 20 tokens are filler: [1] 'Hi!'; [2] 'just'\n" in message
    assert "- About 5 tokens are wordy phrases: [2] 'in order to' -> 'to'; 'prior to'\n" in message
    assert "- Lots of adverbs (4 of 20 words)\n" in message
    assert "plain issue" not in message

#Past MAX_SPANS_PER_FINDING the rest of a finding's spans are counted, not listed
def test_renderFinding_caps_spans():
    from agents.audit.auditor import AuditFinding, FindingSpan, FINDING_FILLER
    spans = tuple(FindingSpan(f"word{n}", (n,)) for n in range(1, optimizer.MAX_SPANS_PER_FINDING + 3))
    line = optimizer.renderFinding(AuditFinding(FINDING_FILLER, "m", True, "Filler", spans))
    assert line.endswith("; and 2 more")
    assert f"word{optimizer.MAX_SPANS_PER_FINDING}'" in line and f"word{optimizer.MAX_SPANS_PER_FINDING + 1}'" not in line

#A real audit's findings reach the LLM request, numbered like the prompt below them
def test_optimizePrompt_sends_findings(monkeypatch):
    from agents.audit.auditor import auditPrompt
    prompt = "Hi there! Could you please write a short poem about the sea? Thanks so much!"
    captured = {}
    def fakeCall(*args, **kwargs):
        captured["findings"] = args[10] if len(args) > 10 else kwargs.get("findings")
        return None
    monkeypatch.setattr(optimizer, "callOptimizerLLM", fakeCall)
    audit = auditPrompt(prompt)
    optimizer.optimizePrompt(prompt, audit.issues, findings=audit.findings)
    assert captured["findings"] == audit.findings
    message = optimizer.buildUserMessage(prompt, audit.issues, findings=audit.findings)
    assert "[1] 'Hi there!'" in message and "[3] 'Thanks so much!'" in message

#Questions the person has replied to are the answered ones, never asked again; an unanswered one isn't
def test_answeredQuestions_from_conversation():
    conversation = [optimizer.ChatMessage("assistant", "", questions=["Who is it for?"]),
                    optimizer.ChatMessage("user", "My team"),
                    optimizer.ChatMessage("assistant", "", questions=["How long?"])]
    assert optimizer.answeredQuestions(conversation) == ["Who is it for?"]

#Answers from a form become question/answer turns, blank ones dropped
def test_conversationFromAnswers():
    conversation = optimizer.conversationFromAnswers([("How long?", "4 lines"), ("Who for?", "  ")])
    assert [(message.role, message.content) for message in conversation] == [("assistant", "How long?"),
                                                                               ("user", "4 lines")]

#Each tool's reply is carried on what it returns
def test_runTool_carries_reply():
    context = optimizer.ToolContext(maxQuestions=2, localRewrite="Write a poem.")
    _, _, asked = optimizer.runTool(optimizer.ASK_TOOL, {"questions": ["About what?"], "reason": "vague",
                                                         "reply": "One thing first."}, "Write a poem.", context)
    assert asked.reply == "One thing first."
    _, _, local = optimizer.runTool(optimizer.LOCAL_TOOL, {"reason": "enough", "reply": "Trimmed it."},
                                    "Please write a poem.", context)
    assert local.reply == "Trimmed it."
    _, _, kept = optimizer.runTool(optimizer.SUBMIT_TOOL, {"edits": [], "reply": "It's already direct."},
                                   "Write a poem.", context)
    assert kept.reply == "It's already direct." and kept.unchanged

#A rewrite that works in a detail the person gave may be longer than the prompt, but not longer than the prompt
#plus what they said
def test_saving_measured_against_guided_prompt():
    prompt = "Write a function that reverses a list."
    guided = prompt + "\n\nPython"
    context = optimizer.ToolContext(checkAgainst=guided, savingAgainst=guided, minTokensSaved=0)
    rewrite = optimizer.Rewrite("Write a Python function that reverses a list.")
    assert optimizer.findSubmissionProblems(rewrite, prompt, context) is None
    padded = optimizer.Rewrite("Write a Python function that reverses a list, written very carefully and clearly please.")
    assert "Refused" in optimizer.findSubmissionProblems(padded, prompt, context)

#Only the latest rewrite shown is repeated in the conversation: each earlier one was a full copy of the prompt
def test_renderConversation_shows_only_the_latest_rewrite():
    conversation = [optimizer.ChatMessage("assistant", "Trimmed it.", prompt="Write a poem."),
                    optimizer.ChatMessage("user", "about rain"),
                    optimizer.ChatMessage("assistant", "Added rain.", prompt="Write a poem about rain."),
                    optimizer.ChatMessage("user", "make it short"),
                    optimizer.ChatMessage("assistant", "Quick one:", questions=["How short?"])]
    rendered = optimizer.renderConversation(conversation)
    assert rendered.count("(rewrite shown:") == 1
    assert "You: Added rain.\n  (rewrite shown: Write a poem about rain.)" in rendered
    assert "You: Trimmed it.\nPerson: about rain" in rendered

#Each turn has room for a submission and no more; in a conversation the prompt is cached for an hour
def test_callOptimizerLLM_max_tokens_and_cache_ttl(fakeClient):
    messages = fakeClient({"edits": [{"sentence": 1, "op": "delete", "find": "Please", "replaceWith": ""}]})
    optimizer.callOptimizerLLM("Please write a poem.", [],
                               conversation=[optimizer.ChatMessage("user", "about rain")])
    assert messages.lastRequest["max_tokens"] == optimizer.OPTIMIZER_MAX_TOKENS == 2048
    assert messages.lastRequest["system"][0]["cache_control"]["ttl"] == optimizer.promptCacheTtl(True)

#A draft is counted with local estimates (no API call); a result that may be shown is counted with the target's own
#counts, and recount puts those on a local rewrite
def test_rewriteResult_counts_drafts_locally(monkeypatch):
    calls = []
    monkeypatch.setattr(optimizer, "savingCounts",
                        lambda original, rewritten, target, exact=True: calls.append(exact) or (10, 8, 2, 20.0))
    draft = optimizer.rewriteResult(POLITE, makeRewrite(STORY), "claude", exact=False)
    shown = optimizer.rewriteResult(POLITE, makeRewrite(STORY), "claude")
    recounted = optimizer.recount(replace(shown, tokensSaved=99), "claude")
    assert calls == [False, True, True]
    assert (draft.tokensSaved, shown.tokensSaved, recounted.tokensSaved) == (2, 2, 2)


#Words a replacement wrote are added only when the prompt doesn't have them and they're nouns, adjectives or numbers:
#none of the worked examples adds one ("Suggest", "Create" and "cozy-sounding" are all fine), "formal" does
def test_addedWords_finds_new_nouns_and_adjectives_only():
    for prompt, submission, result in optimizer.OPTIMIZER_EXAMPLES:
        assert optimizer.addedWords(prompt, submission.edits, result) == [], result
    prompt = "Could you please write an email to my landlord about the broken heater?"
    edits = [optimizer.Edit(sentence=1, op="replace", find="Could you please write an email",
                            replaceWith="Write a formal email")]
    assert optimizer.addedWords(prompt, edits, "Write a formal email to my landlord about the broken heater.") == ["formal"]

#With a Validator, an added word makes the rewrite a warning (so it's always reviewed) and is kept on it for the
#Validator's message; without one it's only recorded
def test_added_words_send_the_rewrite_to_the_validator():
    prompt = "Could you please write an email to my landlord about the broken heater?"
    edits = {"edits": [{"sentence": 1, "op": "replace", "find": "Could you please write an email",
                        "replaceWith": "Write a formal email"}]}
    validate = FakeValidate(True)
    _, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, edits, prompt,
                                              optimizer.ToolContext(minTokensSaved=0, validate=validate))
    assert isError is False and submitted.added == ["formal"]
    assert any(warning.startswith(optimizer.ADDED_WARNING) for warning in submitted.warnings)
    _, _, unchecked = optimizer.runTool(optimizer.SUBMIT_TOOL, edits, prompt, optimizer.ToolContext(minTokensSaved=0))
    assert unchecked.added == ["formal"] and unchecked.warnings == []

REPAIRABLE = ("Hi! I hope you're doing well. Could you please write a product description for our steel water bottle? "
              "It should be under 150 words. Make it friendly. Use 3 bullet points. No emojis please. Thanks so much!")
#Good cuts in sentences 1, 2, 3 and 8, and one in sentence 4 that drops the 150-word limit
REPAIRABLE_EDITS = {"edits": [
    {"sentence": 1, "op": "delete", "find": "", "replaceWith": ""},
    {"sentence": 2, "op": "delete", "find": "", "replaceWith": ""},
    {"sentence": 3, "op": "replace", "find": "Could you please write", "replaceWith": "Write"},
    {"sentence": 4, "op": "replace", "find": "It should be under 150 words.", "replaceWith": "Keep it short."},
    {"sentence": 8, "op": "delete", "find": "", "replaceWith": ""},
]}
REPAIRED = ("Write a product description for our steel water bottle. It should be under 150 words. Make it friendly. "
            "Use 3 bullet points. No emojis please.")

#A submission refused for a broken lock is accepted with only the edits that broke it dropped, reviewed like any
#other, with no refusal sent back and no extra turn
def test_runTool_repairs_a_refused_submission():
    validate = FakeValidate(True)
    context = optimizer.ToolContext(minTokensSaved=5, minPercentSaved=2.0, validate=validate)
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, REPAIRABLE_EDITS, REPAIRABLE, context)
    assert (content, isError) == ("Submitted.", False)
    assert submitted.optimizedPrompt == REPAIRED
    assert validate.rewrites == [REPAIRED]
    assert context.refusals == {}

#When the repaired version is reviewed and refused, the refusal sent back says it was tried, so the next turn
#doesn't submit it again
def test_runTool_says_when_a_repair_was_refused():
    validate = FakeValidate(False)
    context = optimizer.ToolContext(minTokensSaved=5, minPercentSaved=2.0, validate=validate)
    content, isError, submitted = optimizer.runTool(optimizer.SUBMIT_TOOL, REPAIRABLE_EDITS, REPAIRABLE, context)
    assert isError is True and submitted is None
    assert content.startswith("Refused.") and '"150"' in content
    assert "Dropping your edits to sentence(s) 4 fixed those" in content and "Dropped the dragon." in content
    assert validate.rewrites == [REPAIRED]

#A repair that would keep less than REPAIR_MIN_SHARE_OF_SAVING of what the model cut isn't made: the model's next
#turn ("Write a bio in under 300 words.") saves far more than deleting "Thanks!" alone
def test_runTool_leaves_a_poor_repair_to_the_model():
    validate = FakeValidate(True)
    prompt = "Could you please write a bio in under 300 words? Thanks!"
    content, isError, _ = optimizer.runTool(optimizer.SUBMIT_TOOL, editsTo(prompt, "Write a bio."), prompt,
                                            optimizer.ToolContext(minTokensSaved=0, validate=validate))
    assert isError is True and content.startswith("Refused.") and "Dropping" not in content
    assert validate.rewrites == []
