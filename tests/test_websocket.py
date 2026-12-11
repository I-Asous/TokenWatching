"""
Tests for the orchestrator websocket (/orchestrator/ws): only the extension can open it,
the token in the first message is verified before the pipeline runs, and the user
only sees stage names and the final result - never error details.
"""
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from agents.llm.redaction import Redactor

import routes.orchestrator
from conftest import EXTENSION_ORIGIN, make_token

# pylint: disable=redefined-outer-name,unused-argument  # pytest fixtures

URL = "/orchestrator/ws"
ORIGIN = {"origin": EXTENSION_ORIGIN}
PROMPT = {"prompt": "hi", "target": "chatgpt"}
API_KEY = "sk-ant-test-key"


class FakeRun:  # pylint: disable=too-few-public-methods
    """Stands in for RunOrchestrator: walks two stages (and a draft, when draft is set) without calling claude or
    the db, and records when its history is flushed."""
    runs = []
    fail = False
    draft = None

    def __init__(self, user_id, prompt, target, context, llm, on_stage, api_key=None, input_token_rate=None,  # pylint: disable=too-many-arguments
                 conversation=None, prompt_id=None, on_draft=None, defer_saves=False, model=None):
        self.user_id, self.llm, self.api_key, self.on_stage, self.model = user_id, llm, api_key, on_stage, model
        self.input_token_rate, self.conversation, self.prompt_id = input_token_rate, conversation, prompt_id
        self.on_draft, self.defer_saves, self.flushed = on_draft, defer_saves, 0
        self.redactor = Redactor([])
        FakeRun.runs.append(self)

    def execute(self):
        self.on_stage("auditing")
        if FakeRun.draft is not None:
            self.on_draft(FakeRun.draft)
        self.on_stage("optimizing")
        if FakeRun.fail:
            raise RuntimeError("Orchestration error: secret internal detail")
        return {"finalPrompt": "hi!"}

    def flush(self):
        self.flushed += 1


@pytest.fixture
def fake_run(monkeypatch):
    FakeRun.runs, FakeRun.fail, FakeRun.draft = [], False, None
    monkeypatch.setattr(routes.orchestrator, "RunOrchestrator", FakeRun)
    return FakeRun


def closed_with_policy_violation(client, first_message, headers=None):
    headers = ORIGIN if headers is None else headers
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(URL, headers=headers) as ws:
            ws.send_json(first_message)
            ws.receive_json()
    return closed.value.code == 1008


def test_streams_stages_then_result_then_closes(client, fake_run):
    with client.websocket_connect(URL, headers=ORIGIN) as ws:
        ws.send_json({"token": make_token(), **PROMPT})
        assert ws.receive_json() == {"stage": "auditing"}
        assert ws.receive_json() == {"stage": "optimizing"}
        assert ws.receive_json() == {"stage": "done", "result": {"finalPrompt": "hi!", "prompt_id": None, "redactions": {}}}
        # the history is written after the result is sent, and the server says so before it closes
        assert ws.receive_json() == {"stage": "saved"}
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    # the user comes from the token, and the run's history was kept for after the reply and then written once
    [run] = fake_run.runs
    assert run.user_id == "user_me"
    assert run.defer_saves is True and run.flushed == 1


# the free result is sent while the LLM pass is still running, before the final result
def test_draft_is_sent_before_the_result(client, fake_run):
    fake_run.draft = {"finalPrompt": "hi", "wasOptimized": True}
    with client.websocket_connect(URL, headers=ORIGIN) as ws:
        ws.send_json({"token": make_token(), **PROMPT})
        messages = [ws.receive_json()]
        while messages[-1]["stage"] != "saved":
            messages.append(ws.receive_json())
    assert [message["stage"] for message in messages] == ["auditing", "draft", "optimizing", "done", "saved"]
    assert messages[1]["result"] == {"finalPrompt": "hi", "wasOptimized": True}


@pytest.mark.parametrize("extra,llm,api_key", [
    ({}, False, None),
    ({"optimizeFurther": True, "apiKey": API_KEY}, True, API_KEY),
])
def test_paid_agents_only_run_when_asked(client, fake_run, extra, llm, api_key):
    with client.websocket_connect(URL, headers=ORIGIN) as ws:
        ws.send_json({"token": make_token(), **PROMPT, **extra})
        messages = [ws.receive_json()]
        while messages[-1]["stage"] != "done":
            messages.append(ws.receive_json())
    # the user's key reaches the run but is never sent back
    assert [(run.llm, run.api_key) for run in fake_run.runs] == [(llm, api_key)]
    assert API_KEY not in str(messages)


def test_failure_does_not_leak_details(client, fake_run):
    fake_run.fail = True
    with client.websocket_connect(URL, headers=ORIGIN) as ws:
        ws.send_json({"token": make_token(), **PROMPT})
        messages = [ws.receive_json() for _ in range(3)]
    assert messages[-1] == {"stage": "failed"}
    assert "secret" not in str(messages)


@pytest.mark.parametrize("headers", [{}, {"origin": "https://evil.example.com"}])
def test_other_origins_rejected(client, fake_run, headers):
    assert closed_with_policy_violation(client, {"token": make_token(), **PROMPT}, headers)
    assert not fake_run.runs


@pytest.mark.parametrize("message", [
    pytest.param(PROMPT, id="no-token"),
    pytest.param({"token": "not-a-jwt", **PROMPT}, id="garbage-token"),
    pytest.param({"token": make_token(exp=int(time.time()) - 10), **PROMPT}, id="expired"),
    pytest.param({"token": make_token(drop=("exp",)), **PROMPT}, id="no-expiry"),
    pytest.param({"token": make_token(azp="https://evil.example.com"), **PROMPT}, id="other-azp"),
    pytest.param({"token": 123, **PROMPT}, id="token-not-a-string"),
    pytest.param({"token": make_token(), "prompt": "", "target": "chatgpt"}, id="empty-prompt"),
    pytest.param({"token": make_token()}, id="no-prompt"),
    pytest.param({"token": make_token(), "prompt": "a" * 20001, "target": "chatgpt"}, id="prompt-too-long"),
    pytest.param(["not", "an", "object"], id="not-an-object"),
    pytest.param({"token": make_token(), **PROMPT, "optimizeFurther": True}, id="paid-pass-without-api-key"),
])
def test_bad_first_message_rejected_before_pipeline_runs(client, fake_run, message):
    assert closed_with_policy_violation(client, message)
    assert not fake_run.runs


def test_silent_connection_times_out(client, fake_run, monkeypatch):
    monkeypatch.setattr(routes.orchestrator, "FIRST_MESSAGE_TIMEOUT", 0.1)
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(URL, headers=ORIGIN) as ws:
            ws.receive_json()
    assert closed.value.code == 1008
    assert not fake_run.runs


# # the person's rate from the extension's Settings reaches the run, so the cost it saves is the one they were shown
# @pytest.mark.parametrize("extra,rate", [({}, None), ({"inputTokenRate": 0.002}, 0.002)])
# def test_input_token_rate_is_forwarded(client, fake_run, extra, rate):
#     with client.websocket_connect(URL, headers=ORIGIN) as ws:
#         ws.send_json({"token": make_token(), **PROMPT, **extra})
#         while ws.receive_json()["stage"] != "done":
#             pass
#     assert [run.input_token_rate for run in fake_run.runs] == [rate]


# the chat about the prompt reaches the run, so the Optimizer can be guided by it
def test_conversation_is_forwarded(client, fake_run):
    conversation = [{"role": "assistant", "content": "Quick question.", "questions": ["Who is it for?"]},
                    {"role": "user", "content": "My team"}]
    with client.websocket_connect(URL, headers=ORIGIN) as ws:
        ws.send_json({"token": make_token(), **PROMPT, "conversation": conversation})
        while ws.receive_json()["stage"] != "done":
            pass
    [run] = fake_run.runs
    assert [(message.role, message.content) for message in run.conversation] == [
        ("assistant", "Quick question."), ("user", "My team")]


# the model picked on the site reaches the run; one from the other site (a stale page) is dropped, not an error
@pytest.mark.parametrize("prompt,model", [
    ({"prompt": "hi", "target": "claude", "model": "claude-opus-5-5"}, "claude-opus-5-5"),
    ({"prompt": "hi", "target": "chatgpt", "model": "gpt-5"}, "gpt-5"),
    ({"prompt": "hi", "target": "chatgpt", "model": "claude-opus-5-5"}, None),
    ({"prompt": "hi", "target": "claude", "model": None}, None),
    ({"prompt": "hi", "target": "claude"}, None),
])
def test_model_is_forwarded(client, fake_run, prompt, model):
    with client.websocket_connect(URL, headers=ORIGIN) as ws:
        ws.send_json({"token": make_token(), **prompt})
        while ws.receive_json()["stage"] != "done":
            pass
    assert [run.model for run in fake_run.runs] == [model]
