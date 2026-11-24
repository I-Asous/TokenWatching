"""
Offline tests for local tracing (agents/observability/local.py, dispatched from agents/observability/tracing.py) and its viewer
(scripts/traces.py). Every test writes to its own temporary trace file.
"""
import json
import sqlite3
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from agents.observability import local as local_tracing

from agents.rewrite import optimizer

from agents.observability import tracing
from agents.llm.calls import createMessage
from agents.pipeline.orchestrator import runPipeline
from scripts import eval_baseline, traces


@pytest.fixture
def localTraces(monkeypatch, tmp_path):
    path = tmp_path / "traces.sqlite"
    monkeypatch.setenv("LOCAL_TRACING", "true")
    monkeypatch.setenv("LOCAL_TRACES_DB", str(path))
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    yield path
    local_tracing.closeAll()


def rows(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute("SELECT * FROM spans ORDER BY start_ms")]
    finally:
        connection.close()


def byName(path):
    return {row["name"]: row for row in rows(path)}


@tracing.traceable(name="inner", run_type="tool")
def inner(value, hook=None):
    return value * 2


@tracing.traceable(process_inputs=tracing.withoutInputs("hook"))
def outer(value, hook=None):
    tracing.addMetadata(seen=value, skipped=None)
    return inner(value + 1, hook=hook)


class Agent:
    @tracing.traceable(name="agentStep")
    def step(self, text):
        return text.upper()


#A traced call inside another is its child, in the same trace; the outer one is the root
def test_spans_nest(localTraces):
    assert outer(1, hook=object()) == 4
    spans = byName(localTraces)
    assert spans["outer"]["parent_id"] is None
    assert spans["outer"]["trace_id"] == spans["outer"]["id"]
    assert spans["inner"]["parent_id"] == spans["outer"]["id"]
    assert spans["inner"]["trace_id"] == spans["outer"]["trace_id"]
    assert spans["inner"]["run_type"] == "tool"
    assert json.loads(spans["inner"]["outputs"]) == 4

#Arguments are recorded by name, minus what process_inputs drops and the object a method was called on
def test_inputs_by_name_without_dropped_ones(localTraces):
    outer(1, hook=object())
    Agent().step("hi")
    spans = byName(localTraces)
    assert json.loads(spans["outer"]["inputs"]) == {"value": 1}
    assert "hook" in json.loads(spans["inner"]["inputs"]) #not dropped there
    assert json.loads(spans["agentStep"]["inputs"]) == {"text": "hi"}

#An exception is recorded on the span and still raised
def test_errors_are_recorded_and_raised(localTraces):
    @tracing.traceable
    def broken():
        raise ValueError("boom")
    with pytest.raises(ValueError):
        broken()
    assert byName(localTraces)["broken"]["error"] == "ValueError: boom"

#traceContext tags and metadata go on root spans, nested contexts add up, and addMetadata drops None values
def test_trace_context_and_metadata(localTraces):
    with tracing.traceContext(tags=["eval"], metadata={"evalLabel": "x", "caseId": "a"}):
        with tracing.traceContext(tags=["phase10"], metadata={"caseId": "b"}):
            outer(1)
    spans = byName(localTraces)
    assert json.loads(spans["outer"]["tags"]) == ["eval", "phase10"]
    assert json.loads(spans["outer"]["metadata"]) == {"evalLabel": "x", "caseId": "b", "seen": 1}
    assert json.loads(spans["inner"]["tags"]) == []

#createMessage records each Claude call as an llm span: the request, the reply, and its usage in the metadata
def test_createMessage_records_llm_span(localTraces):
    reply = SimpleNamespace(
        stop_reason="tool_use",
        content=[SimpleNamespace(type="tool_use", id="toolu_1", name="submit_rewrite", input={"edits": []})],
        usage=SimpleNamespace(input_tokens=120, output_tokens=30, cache_read_input_tokens=5000,
                              cache_creation_input_tokens=0))
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **request: reply))
    request = {"model": "claude-haiku-5-5", "max_tokens": 100, "messages": [{"role": "user", "content": "Hi"}]}
    assert createMessage(client, "optimizer", None, **request) is reply

    [span] = rows(localTraces)
    assert (span["name"], span["run_type"]) == ("optimizer", "llm")
    assert json.loads(span["inputs"]) == request
    assert json.loads(span["outputs"])["content"][0]["name"] == "submit_rewrite"
    metadata = json.loads(span["metadata"])
    assert metadata == {"model": "claude-haiku-5-5", "stopReason": "tool_use", "inputTokens": 120,
                        "outputTokens": 30, "cacheReadTokens": 5000, "cacheWriteTokens": 0,
                        "toolCalls": ["submit_rewrite"]}

#A failed API call is an llm span with its error
def test_createMessage_records_failed_call(localTraces):
    def fail(**request):
        raise RuntimeError("network down")
    client = SimpleNamespace(messages=SimpleNamespace(create=fail))
    with pytest.raises(RuntimeError):
        createMessage(client, "validator", None, model="claude-haiku-5-5", messages=[])
    assert rows(localTraces)[0]["error"] == "RuntimeError: network down"

#With tracing off, functions run as is and no trace file is created
def test_off_writes_nothing(monkeypatch, tmp_path):
    path = tmp_path / "traces.sqlite"
    monkeypatch.delenv("LOCAL_TRACING", raising=False)
    monkeypatch.setenv("LOCAL_TRACES_DB", str(path))
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    assert outer(1) == 4
    with tracing.llmSpan("optimizer", {"model": "m"}) as span:
        span.outputs = "reply"
    assert tracing.currentTraceId() is None
    assert not path.exists()

#Local tracing wins over LangSmith when both are on
def test_local_wins_over_langsmith(localTraces, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert tracing.activeBackend() == tracing.LOCAL

#Values JSON can't encode are recorded as their fields or repr, and huge ones are cut to a preview
def test_toJson_never_raises(monkeypatch):
    assert json.loads(local_tracing.toJson({"s": {3, 1}, "f": frozenset({"a"})})) == {"s": [1, 3], "f": ["a"]}
    assert json.loads(local_tracing.toJson(object())).startswith("<object object")
    monkeypatch.setattr(local_tracing, "MAX_FIELD_CHARS", 50)
    cut = json.loads(local_tracing.toJson("x" * 200))
    assert cut["truncated"] is True and cut["chars"] == 202

#A free pass is one trace: runPipeline with the Auditor and the local rewrite under it, tagged by its context
def test_runPipeline_is_one_trace(localTraces):
    with tracing.traceContext(tags=["test"]):
        runPipeline("Please, could you kindly write a short story about a dragon? Thank you so much!", llm=False)
    spans = byName(localTraces)
    root = spans["runPipeline"]
    assert root["parent_id"] is None
    assert json.loads(root["tags"]) == ["test"]
    assert json.loads(root["metadata"])["target"] == "chatgpt"
    assert spans["Auditor"]["parent_id"] == root["id"]
    assert spans["localRewrite"]["trace_id"] == root["trace_id"]
    assert "hook" not in json.loads(root["inputs"])

#An Optimizer run records each turn as an llm span and each tool call under the Optimizer
def test_optimizer_turn_and_tool_are_traced(localTraces, monkeypatch):
    reply = SimpleNamespace(
        stop_reason="tool_use",
        content=[SimpleNamespace(type="tool_use", id="toolu_1", name=optimizer.SUBMIT_TOOL, input={"edits": []})],
        usage=SimpleNamespace(input_tokens=900, output_tokens=12, cache_read_input_tokens=0,
                              cache_creation_input_tokens=0))
    monkeypatch.setattr(optimizer, "client", SimpleNamespace(messages=SimpleNamespace(create=lambda **request: reply)))
    optimizer.optimizePrompt("Write a poem about the sea.")

    spans = byName(localTraces)
    assert spans["optimizer"]["parent_id"] == spans["Optimizer"]["id"]
    assert spans["runTool"]["parent_id"] == spans["Optimizer"]["id"]
    assert "context" not in json.loads(spans["runTool"]["inputs"])
    assert traces.summarize(traces.traceSpans(traces.openDb(localTraces), spans["Optimizer"]["trace_id"])[2]) \
        == "submit_rewrite: ok"

#An eval case is one trace, and its record gets the trace's id
def test_eval_case_records_its_trace_id(localTraces, monkeypatch):
    monkeypatch.setattr(eval_baseline, "runPipeline", lambda prompt, target, hook=None, llm=True: outer(1))
    record = {}
    eval_baseline.runTracedCase("Write a poem.", "chatgpt", None, record, optInFlow=False)
    spans = byName(localTraces)
    assert record["traceId"] == spans["evalCase"]["trace_id"] == spans["outer"]["trace_id"]
    assert set(json.loads(spans["evalCase"]["inputs"])) == {"prompt", "target", "optInFlow"}

#With tracing off the record gets no traceId
def test_eval_case_without_tracing(monkeypatch):
    monkeypatch.delenv("LOCAL_TRACING", raising=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setattr(eval_baseline, "runPipeline", lambda prompt, target, hook=None, llm=True: "done")
    record = {}
    assert eval_baseline.runTracedCase("Write a poem.", "chatgpt", None, record, optInFlow=False) == "done"
    assert record == {}


#Two traces, one tagged and failed, for the viewer tests
@pytest.fixture
def seeded(localTraces):
    @tracing.traceable
    def failing():
        raise ValueError("bad")
    with tracing.traceContext(tags=["phase10"], metadata={"caseId": "case-1"}):
        outer(1)
    with tracing.traceContext(tags=["other"]):
        with pytest.raises(ValueError):
            failing()
    return localTraces

#list shows the newest roots first, with filters on tag, case and errors
def test_list_filters(seeded):
    connection = traces.openDb(seeded)
    assert [t["name"] for t in traces.listTraces(connection)] == ["failing", "outer"]
    assert [t["name"] for t in traces.listTraces(connection, tag="phase10")] == ["outer"]
    assert [t["name"] for t in traces.listTraces(connection, case="case-1")] == ["outer"]
    assert [t["name"] for t in traces.listTraces(connection, errors=True)] == ["failing"]
    assert traces.listTraces(connection, tag="phase10")[0]["llmCalls"] == 0

#show finds a trace by id prefix and prints it as an indented tree
def test_show_prints_tree(seeded, capsys):
    connection = traces.openDb(seeded)
    [trace] = traces.listTraces(connection, tag="phase10")
    traceId = traces.resolveTraceId(connection, trace["traceId"][:6])
    traces.printTrace(traces.traceSpans(connection, traceId), full=True)
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("outer  ")
    assert "\n  inner [tool]" in out
    assert '"caseId": "case-1"' in out
    with pytest.raises(LookupError):
        traces.resolveTraceId(connection, "zzzz")

#runTool and Validator spans get a one-line summary
def test_summarize_tool_and_validator():
    refused = {"name": "runTool", "runType": "tool", "metadata": {}, "inputs": {"name": "submit_rewrite"},
               "outputs": ["Refused. Fix these:\n- number changed", True, None]}
    assert traces.summarize(refused) == "submit_rewrite: refused: Refused. Fix these:"
    verdict = {"name": "Validator", "runType": "chain", "metadata": {}, "inputs": {},
               "outputs": {"passed": False, "qualityScore": 4, "reasoning": "Dropped the limit."}}
    assert traces.summarize(verdict) == "FAILED (4/10) Dropped the limit."

#prune deletes traces older than the cutoff; parseAge reads d, h and m
def test_prune(seeded):
    assert traces.parseAge("2h") == 7_200_000
    with pytest.raises(ValueError):
        traces.parseAge("soon")
    assert traces.prune(seeded, olderThanMs=86_400_000) == 0
    local_tracing.closeAll()
    assert traces.prune(seeded, olderThanMs=-1000) == 2
    assert rows(seeded) == []

#serve answers the page and the JSON endpoints
def test_serve_endpoints(seeded):
    server = ThreadingHTTPServer(("127.0.0.1", 0), traces.makeHandler(seeded))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert b"Local traces" in urllib.request.urlopen(base + "/").read()
        listed = json.loads(urllib.request.urlopen(base + "/api/traces?tag=phase10").read())
        assert [t["name"] for t in listed] == ["outer"]
        trace = json.loads(urllib.request.urlopen(base + "/api/trace/" + listed[0]["traceId"][:8]).read())
        assert [(span["name"], span["depth"]) for span in trace["spans"]] == [("outer", 0), ("inner", 1)]
    finally:
        server.shutdown()
        server.server_close()
