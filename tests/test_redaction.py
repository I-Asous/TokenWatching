"""
Offline tests for private data redaction (agents/llm/redaction.py) and where it's applied: Claude requests
(llm_calls.createMessage), Claude token counts (tokens.py), the lock check (locks.py) and runPipeline
"""
import json
from types import SimpleNamespace

import pytest

from agents.analysis import locks

from agents.rewrite import optimizer

from agents.llm import redaction

from agents.llm import tokens

from agents.validate import validator
from agents.llm.calls import createMessage
from agents.pipeline.orchestrator import runPipeline

EMAIL = "ana.lopez@acme.io"
KEY = "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz012345"
PHONE = "1-800-799-7233"


@pytest.fixture(autouse=True)
def redactionOn(monkeypatch):
    monkeypatch.delenv("REDACT_PRIVATE_DATA", raising=False)
    monkeypatch.delenv("REDACT_ENTITIES", raising=False)


def values(text):
    return {(finding.label, finding.value) for finding in redaction.findPrivate(text)}


#Each kind of secret is found, and only the secret part of a match (a connection string keeps its host)
@pytest.mark.parametrize("text, expected", [
    (f"my key is {KEY} ok", ("API_KEY", KEY)),
    ("export OPENAI_API_KEY=sk-proj-AbCdEfGhIjKlMnOpQrStUv123", ("API_KEY", "sk-proj-AbCdEfGhIjKlMnOpQrStUv123")),
    ("aws AKIAIOSFODNN7EXAMPLE here", ("API_KEY", "AKIAIOSFODNN7EXAMPLE")),
    ("token ghp_" + "a1B2" * 9 + " here", ("API_KEY", "ghp_" + "a1B2" * 9)),
    ("slack xoxb-1234567890-abcdefghij", ("API_KEY", "xoxb-1234567890-abcdefghij")),
    ("stripe sk_live_4eC39HqLyjWDarjtT1zdp7dc", ("API_KEY", "sk_live_4eC39HqLyjWDarjtT1zdp7dc")),
    ("Authorization: Bearer abcdef0123456789abcdef0123", ("TOKEN", "abcdef0123456789abcdef0123")),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlMTIz", ("TOKEN",
     "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlMTIz")),
    ("db is postgres://admin:S3cretPass99@db.acme.io:5432/prod", ("PASSWORD", "S3cretPass99")),
    ('config: password = "hunter2longer9"', ("PASSWORD", "hunter2longer9")),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----", ("PRIVATE_KEY",
     "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----")),
])
def test_finds_secrets(text, expected):
    assert expected in values(text)


#Personal data from Presidio: emails, phone numbers, cards, IP addresses
def test_finds_personal_data():
    found = values(f"Mail {EMAIL} or call {PHONE}. Card 4111 1111 1111 1111, server 10.0.0.12.")
    assert {("EMAIL", EMAIL), ("PHONE", PHONE), ("CARD", "4111 1111 1111 1111"), ("IP", "10.0.0.12")} <= found


#Ordinary prompt text isn't flagged: rule words with plain values, product names, short words, and names (off by default)
@pytest.mark.parametrize("text", [
    "The password: required for every account. Keep the api key: optional.",
    "Convert this Java class to Python and Format the output for Django.",
    "Write a short note to Maria Gomez about the Kafka migration.",
    "Also, Al said the token budget is 400.",
])
def test_ordinary_text_is_not_flagged(text):
    assert values(text) == set()


#Names are opt-in through REDACT_ENTITIES
def test_names_are_opt_in(monkeypatch):
    monkeypatch.setenv("REDACT_ENTITIES", "PERSON")
    assert ("NAME", "Maria Gomez") in values("Write a short note to Maria Gomez about the migration.")


def test_off_finds_nothing(monkeypatch):
    monkeypatch.setenv("REDACT_PRIVATE_DATA", "false")
    assert redaction.privateValues(f"mail {EMAIL}") == []
    assert redaction.maskText(f"mail {EMAIL}") == f"mail {EMAIL}"
    with redaction.session(f"mail {EMAIL}") as current:
        assert current is None and redaction.current() is None


#Masking is lossless and stable: the same value gets the same placeholder in every text of the run
def test_mask_roundtrip_and_stable_placeholders():
    prompt = f"Email {EMAIL} the key {KEY}. Then email {EMAIL} again."
    redactor = redaction.Redactor([prompt])
    masked = redactor.mask(prompt)
    assert masked == "Email [EMAIL_1] the key [API_KEY_1]. Then email [EMAIL_1] again."
    assert redactor.unmask(masked) == prompt
    assert redactor.mask(f"rewrite: send to {EMAIL}") == "rewrite: send to [EMAIL_1]"


#A placeholder the prompt already uses as its own template slot is skipped
def test_placeholder_never_collides_with_prompt_text():
    prompt = f"Fill [EMAIL_1] in the template, and cc {EMAIL}."
    redactor = redaction.Redactor([prompt])
    assert redactor.mask(prompt) == "Fill [EMAIL_1] in the template, and cc [EMAIL_2]."
    assert redactor.unmask(redactor.mask(prompt)) == prompt


#A value is replaced as a whole token, never inside another word
#The key of a query string isn't part of the email
def test_email_without_query_key():
    assert ("EMAIL", "ana@gmail.com") in values("GET /api?user=ana@gmail.com&x=1")


def test_values_match_whole_tokens():
    redactor = redaction.Redactor(["ip 10.0.0.1"])
    assert redactor.mask("ip 10.0.0.1 and 10.0.0.12") == "ip [IP_1] and 10.0.0.12"


def request(system):
    return {
        "model": "claude-haiku-5-5", "max_tokens": 100, "system": system,
        "messages": [
            {"role": "user", "content": f"Rewrite: email {EMAIL}"},
            {"role": "assistant", "content": [
                SimpleNamespace(type="thinking", thinking=f"they wrote {EMAIL}?", signature="sig"),
                SimpleNamespace(type="text", text=f"Sending to {EMAIL}"),
                SimpleNamespace(type="tool_use", id="t1", name="submit_rewrite",
                                input={"edits": [{"find": f"email {EMAIL}", "replaceWith": EMAIL}]}),
            ]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                          "content": f'dropped: "{EMAIL}"', "is_error": True}]},
        ],
    }


#What's sent has every message masked, the system prompt kept (cache intact) with the note after it, thinking
#untouched, and the caller's request unchanged
def test_maskRequest():
    redactor = redaction.Redactor([f"email {EMAIL}"])
    cached = [{"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}]
    original = request(cached)
    sent = redactor.maskRequest(original)
    wire = json.dumps(sent, default=vars)
    assert EMAIL not in wire.replace(json.dumps(f"they wrote {EMAIL}?"), "")
    assert sent["messages"][0]["content"] == "Rewrite: email [EMAIL_1]"
    thinking, text, toolUse = sent["messages"][1]["content"]
    assert thinking is original["messages"][1]["content"][0]
    assert text == {"type": "text", "text": "Sending to [EMAIL_1]"}
    assert toolUse["input"] == {"edits": [{"find": "email [EMAIL_1]", "replaceWith": "[EMAIL_1]"}]}
    assert sent["messages"][2]["content"][0]["content"] == 'dropped: "[EMAIL_1]"'
    assert sent["system"] == [*cached, {"type": "text", "text": redaction.NOTE}]
    assert original["system"] == cached and original["messages"][0]["content"] == f"Rewrite: email {EMAIL}"
    #Deterministic, so a cached conversation is sent the same way each turn
    assert json.dumps(redactor.maskRequest(original), default=vars) == wire


def test_maskRequest_system_string_and_nothing_private():
    redactor = redaction.Redactor([f"email {EMAIL}"])
    assert redactor.maskRequest(request("SYSTEM"))["system"] == [{"type": "text", "text": "SYSTEM"},
                                                                 {"type": "text", "text": redaction.NOTE}]
    plain = request("SYSTEM")
    assert redaction.Redactor(["nothing private here"]).maskRequest(plain) is plain


#A reply gets its values back in text and tool calls; thinking stays as the model wrote it
def test_unmaskResponse():
    redactor = redaction.Redactor([f"email {EMAIL}"])
    response = SimpleNamespace(content=[
        SimpleNamespace(type="thinking", thinking="keep [EMAIL_1]"),
        SimpleNamespace(type="text", text="Send to [EMAIL_1]"),
        SimpleNamespace(type="tool_use", input={"edits": [{"find": "x", "replaceWith": "to [EMAIL_1]"}]}),
    ])
    redactor.unmaskResponse(response)
    assert response.content[0].thinking == "keep [EMAIL_1]"
    assert response.content[1].text == f"Send to {EMAIL}"
    assert response.content[2].input == {"edits": [{"find": "x", "replaceWith": f"to {EMAIL}"}]}


#A client that records what it was sent and replies with the given content
class RecordingClient:
    def __init__(self, reply):
        self.sent = []
        self.reply = reply
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **request):
        self.sent.append(json.dumps(request, default=vars))
        return self.reply(request) if callable(self.reply) else self.reply


def usage():
    return SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def textReply(text):
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)], usage=usage())


#Inside a session, createMessage sends the masked request and returns the reply with the values back
def test_createMessage_masks_inside_a_session():
    client = RecordingClient(textReply("Reply to [EMAIL_1]"))
    with redaction.session(f"Email {EMAIL}"):
        response = createMessage(client, "validator", None, model="claude-haiku-5-5", max_tokens=10,
                                 messages=[{"role": "user", "content": f"Compare: Email {EMAIL}"}])
    assert EMAIL not in client.sent[0] and "[EMAIL_1]" in client.sent[0]
    assert response.content[0].text == f"Reply to {EMAIL}"


def test_createMessage_outside_a_session_sends_as_is():
    client = RecordingClient(textReply("ok"))
    createMessage(client, "validator", None, model="claude-haiku-5-5", max_tokens=10,
                  messages=[{"role": "user", "content": f"Compare: Email {EMAIL}"}])
    assert EMAIL in client.sent[0]


#Claude token counts send the masked text and adjust for the placeholders, so the count is marked as an estimate
def test_claude_count_sends_masked_text(monkeypatch):
    sent = []

    def countTokens(**request):
        sent.append(request["messages"][0]["content"])
        return SimpleNamespace(input_tokens=len(request["messages"][0]["content"].split()) + 7)

    monkeypatch.setattr(tokens, "client", SimpleNamespace(api_key="k", messages=SimpleNamespace(count_tokens=countTokens)))
    tokens.countClaudeTokens.cache_clear()
    tokens.claudeMessageOverhead.cache_clear()
    text = f"Send the report to {EMAIL} today"
    count, exact = tokens.countTokensWithSource(text, tokens.CLAUDE)
    assert all(EMAIL not in content for content in sent)
    assert exact is False and count > 0
    tokens.countClaudeTokens.cache_clear()
    tokens.claudeMessageOverhead.cache_clear()


#The lock check refuses a rewrite that drops or changes a private value, or leaves a placeholder in
def test_locks_keep_private_values():
    prompt = f"Please send the Q3 report to {EMAIL} by Friday."
    assert locks.findBrokenLocks(prompt, f"Send the Q3 report to {EMAIL} by Friday.") == []
    [dropped] = locks.findBrokenLocks(prompt, "Send the Q3 report by Friday.")
    assert "private value dropped" in dropped and EMAIL in dropped
    reasons = locks.findBrokenLocks(prompt, "Send the Q3 report to [EMAIL_3] by Friday.")
    assert any("placeholder left in" in reason for reason in reasons)


"""
End to end through runPipeline: the Optimizer and the Validator (fake clients) only ever see placeholders, the
Optimizer's edits name the placeholder, and the final prompt has the real values
"""
def test_runPipeline_never_sends_private_values(monkeypatch):
    prompt = (f"Hi there! I was wondering if you could please help me write a short, friendly email to {EMAIL} "
              f"asking for the Q3 report, and mention they can call {PHONE} or use the key {KEY} to log in. "
              "Thanks so much, I really appreciate it!")

    def optimizerReply(request):
        message = request["messages"][0]["content"]
        line = next(line for line in message.splitlines() if "[EMAIL_1]" in line and line.startswith("["))
        number = int(line[1:line.index("]")].split()[0])
        edit = {"sentence": number, "op": "replace",
                "find": "I was wondering if you could please help me write a short, friendly email to [EMAIL_1]",
                "replaceWith": "Write a short, friendly email to [EMAIL_1]"}
        return SimpleNamespace(stop_reason="tool_use", usage=usage(),
                               content=[SimpleNamespace(type="tool_use", id="t1", name=optimizer.SUBMIT_TOOL,
                                                        input={"edits": [edit]})])

    optimizerClient = RecordingClient(optimizerReply)
    validatorClient = RecordingClient(textReply(json.dumps({"lost": [], "reason": "Same request."})))
    monkeypatch.setattr(optimizer, "client", optimizerClient)
    monkeypatch.setattr(validator, "client", validatorClient)

    result = runPipeline(prompt, llm=True, forceOptimizer=True)
    for wire in optimizerClient.sent + validatorClient.sent:
        assert EMAIL not in wire and KEY not in wire and PHONE not in wire
        assert "[EMAIL_1]" in wire and redaction.NOTE in wire
    assert optimizerClient.sent, "the Optimizer wasn't called"
    assert result.wasOptimized, result
    assert f"Write a short, friendly email to {EMAIL}" in result.finalPrompt
    assert KEY in result.finalPrompt and PHONE in result.finalPrompt
    assert "[" not in result.finalPrompt
