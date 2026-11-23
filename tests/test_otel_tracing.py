"""
Offline tests for OpenTelemetry tracing (agents/observability/otel.py, dispatched from agents/observability/tracing.py). Spans go to an
in-memory exporter; nothing is sent anywhere
"""
import json
from types import SimpleNamespace

import anyio
import pytest
from mcp import Client
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from agents.rewrite import optimizer

from agents.observability import otel as otel_tracing

from agents.observability import tracing

from agents.validate import validator
from agents.llm.calls import createMessage
from agents.pipeline.orchestrator import runPipeline

PADDED = "Please, could you kindly write a short story about a dragon? Thank you so much!"
MODEL = "claude-haiku-5-5"
CAPTURE = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"

EXPORTER = InMemorySpanExporter()
PROVIDER = TracerProvider()
PROVIDER.add_span_processor(SimpleSpanProcessor(EXPORTER))


@pytest.fixture
def otelSpans(monkeypatch):
    monkeypatch.setenv("OTEL_TRACING", "true")
    monkeypatch.delenv("LOCAL_TRACING", raising=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.delenv(CAPTURE, raising=False)
    otel_tracing.useProvider(PROVIDER)
    EXPORTER.clear()
    yield EXPORTER
    otel_tracing.useProvider(None)


def spans(exporter) -> dict:
    return {span.name: span for span in exporter.get_finished_spans()}


def isChild(child, parent) -> bool:
    return child.parent is not None and child.parent.span_id == parent.context.span_id


def reply(**overrides):
    fields = {
        "id": "msg_1", "model": MODEL, "stop_reason": "tool_use",
        "content": [SimpleNamespace(type="tool_use", id="toolu_1", name=optimizer.SUBMIT_TOOL, input={"edits": []})],
        "usage": SimpleNamespace(input_tokens=120, output_tokens=30, cache_read_input_tokens=5000,
                                 cache_creation_input_tokens=0),
    }
    return SimpleNamespace(**{**fields, **overrides})


def fakeClient(response):
    return SimpleNamespace(messages=SimpleNamespace(create=lambda **request: response))


REQUEST = {"model": MODEL, "max_tokens": 100, "system": "Be brief.",
           "messages": [{"role": "user", "content": "Write a poem"}]}


@tracing.traceable(process_inputs=tracing.withoutInputs("hook"))
def outer(value, hook=None):
    tracing.addMetadata(seen=value, skipped=None)
    return inner(value + 1)


@tracing.traceable(name="inner")
def inner(value):
    return value * 2


#A Claude call is a "chat <model>" CLIENT span with the GenAI request, response and usage attributes, and cost
def test_createMessage_is_a_chat_span(otelSpans):
    createMessage(fakeClient(reply()), "optimizer", None, **REQUEST)
    [span] = otelSpans.get_finished_spans()
    assert span.name == f"chat {MODEL}"
    assert span.kind == SpanKind.CLIENT
    attributes = dict(span.attributes)
    assert attributes["gen_ai.operation.name"] == "chat"
    assert attributes["gen_ai.provider.name"] == "anthropic"
    assert attributes["gen_ai.request.model"] == MODEL
    assert attributes["gen_ai.request.max_tokens"] == 100
    assert attributes["gen_ai.response.id"] == "msg_1"
    assert attributes["gen_ai.response.finish_reasons"] == ("tool_use",)
    #input_tokens is the total, cache reads included; the cache counts are also given apart
    assert attributes["gen_ai.usage.input_tokens"] == 5120
    assert attributes["gen_ai.usage.output_tokens"] == 30
    assert attributes["gen_ai.usage.cache_read.input_tokens"] == 5000
    assert attributes["gen_ai.usage.cache_creation.input_tokens"] == 0
    assert attributes["tokenwatching.agent"] == "optimizer"
    assert attributes["tokenwatching.cost_usd"] > 0


#Without content capture, no prompt, system prompt or reply is on any span
def test_content_is_not_recorded_by_default(otelSpans):
    createMessage(fakeClient(reply()), "optimizer", None, **REQUEST)
    runPipeline(PADDED, llm=False)
    for span in otelSpans.get_finished_spans():
        keys = set(span.attributes)
        assert not keys & {"gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions",
                           "tokenwatching.inputs", "tokenwatching.outputs"}
        assert not any("dragon" in str(value) or "poem" in str(value) for value in span.attributes.values())


#With capture on, messages follow the conventions' message schema
def test_content_capture(otelSpans, monkeypatch):
    monkeypatch.setenv(CAPTURE, "true")
    createMessage(fakeClient(reply()), "optimizer", None, **REQUEST)
    [span] = otelSpans.get_finished_spans()
    assert json.loads(span.attributes["gen_ai.input.messages"]) == [
        {"role": "user", "parts": [{"type": "text", "content": "Write a poem"}]}]
    assert json.loads(span.attributes["gen_ai.system_instructions"]) == [{"type": "text", "content": "Be brief."}]
    [output] = json.loads(span.attributes["gen_ai.output.messages"])
    assert output["finish_reason"] == "tool_call"
    assert output["parts"] == [{"type": "tool_call", "id": "toolu_1", "name": optimizer.SUBMIT_TOOL,
                                "arguments": {"edits": []}}]
    #The reply isn't recorded a second time as tokenwatching.outputs
    assert "tokenwatching.outputs" not in span.attributes


#A failed call is an error span named by the exception class
def test_failed_call_is_an_error_span(otelSpans):
    def fail(**request):
        raise RuntimeError("network down")
    with pytest.raises(RuntimeError):
        createMessage(SimpleNamespace(messages=SimpleNamespace(create=fail)), "validator", None, **REQUEST)
    [span] = otelSpans.get_finished_spans()
    assert span.status.status_code == StatusCode.ERROR
    assert span.attributes["error.type"] == "RuntimeError"
    assert span.events[0].name == "exception"


#The free pass is one trace: an invoke_workflow root with the Auditor and the local rewrite under it
def test_runPipeline_is_an_invoke_workflow_trace(otelSpans):
    with tracing.traceContext(tags=["test"], metadata={"caseId": "c1"}):
        runPipeline(PADDED, llm=False)
    named = spans(otelSpans)
    root = named["invoke_workflow runPipeline"]
    assert root.parent is None
    assert root.attributes["gen_ai.operation.name"] == "invoke_workflow"
    assert root.attributes["gen_ai.workflow.name"] == "runPipeline"
    assert root.attributes["tokenwatching.tags"] == ("test",)
    assert root.attributes["tokenwatching.caseId"] == "c1"
    assert root.attributes["tokenwatching.target"] == "chatgpt"
    assert isChild(named["Auditor"], root) and isChild(named["localRewrite"], root)
    #traceContext applies to the outermost span only
    assert "tokenwatching.tags" not in named["Auditor"].attributes


#An Optimizer run: invoke_agent, with each turn a chat span and each tool call an execute_tool span under it
def test_optimizer_is_an_agent_with_chat_and_tool_spans(otelSpans, monkeypatch):
    monkeypatch.setattr(optimizer, "client", fakeClient(reply(usage=SimpleNamespace(
        input_tokens=900, output_tokens=12, cache_read_input_tokens=0, cache_creation_input_tokens=0))))
    optimizer.optimizePrompt("Write a poem about the sea.")
    named = spans(otelSpans)
    agent = named["invoke_agent Optimizer"]
    assert agent.attributes["gen_ai.operation.name"] == "invoke_agent"
    assert agent.attributes["gen_ai.agent.name"] == "Optimizer"
    assert isChild(named[f"chat {MODEL}"], agent)
    tool = named[f"execute_tool {optimizer.SUBMIT_TOOL}"]
    assert isChild(tool, agent)
    assert tool.attributes["gen_ai.tool.name"] == optimizer.SUBMIT_TOOL
    assert tool.attributes["gen_ai.tool.type"] == "function"
    assert "gen_ai.tool.call.arguments" not in tool.attributes


#The Validator's verdict is a gen_ai.evaluation.result event (an unchanged rewrite passes without an API call)
def test_validator_verdict_is_an_evaluation_event(otelSpans):
    result = validator.validatePrompt("Write a poem.", "Write a poem.")
    span = spans(otelSpans)["invoke_agent Validator"]
    [event] = [event for event in span.events if event.name == "gen_ai.evaluation.result"]
    assert event.attributes["gen_ai.evaluation.name"] == "intent_preserved"
    assert event.attributes["gen_ai.evaluation.score.label"] == ("pass" if result.passed else "fail")
    assert event.attributes["gen_ai.evaluation.score.value"] == result.qualityScore
    assert "gen_ai.evaluation.explanation" not in event.attributes


#Metadata goes on the running span as tokenwatching.* (minus None), and the trace id is the span's
def test_metadata_and_trace_id(otelSpans):
    seen = {}

    @tracing.traceable(name="probe")
    def probe():
        seen["traceId"] = tracing.currentTraceId()

    assert outer(1) == 4
    probe()
    named = spans(otelSpans)
    assert named["outer"].attributes["tokenwatching.seen"] == 1
    assert "tokenwatching.skipped" not in named["outer"].attributes
    assert isChild(named["inner"], named["outer"])
    assert seen["traceId"] == trace.format_trace_id(named["probe"].context.trace_id)
    assert tracing.currentTraceId() is None


#Local tracing wins over OpenTelemetry, and OpenTelemetry over LangSmith
def test_backend_priority(otelSpans, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert tracing.activeBackend() == tracing.OTEL
    monkeypatch.setenv("LOCAL_TRACING", "true")
    assert tracing.activeBackend() == tracing.LOCAL


#With OTEL_TRACING off, nothing is recorded
def test_off_records_nothing(otelSpans, monkeypatch):
    monkeypatch.setenv("OTEL_TRACING", "false")
    assert outer(1) == 4
    with tracing.llmSpan("optimizer", REQUEST) as span:
        span.outputs = reply()
    assert not otelSpans.get_finished_spans()


#A provider the app registered (an Azure Monitor or other distro) is used as is
def test_setup_reuses_a_registered_provider(monkeypatch):
    registered = TracerProvider()
    otel_tracing.useProvider(None)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: registered)
    try:
        assert otel_tracing.setup() is registered
    finally:
        otel_tracing.useProvider(None)


#OTEL_TRACES_EXPORTER picks the exporters; console writes to stderr, unknown names are skipped
def test_exporters_from_env(monkeypatch):
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "console,none,bogus")
    [console] = otel_tracing._processors()  # pylint: disable=protected-access
    assert isinstance(console, SimpleSpanProcessor)
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    [otlp] = otel_tracing._processors()  # pylint: disable=protected-access
    assert isinstance(otlp, BatchSpanProcessor)
    otlp.shutdown()


def test_attributeValue():
    assert otel_tracing.attributeValue(["a", "b"]) == ["a", "b"]
    assert otel_tracing.attributeValue(3) == 3
    assert json.loads(otel_tracing.attributeValue({"k": [1, 2]})) == {"k": [1, 2]}


#Through the MCP server, the pipeline's spans are children of the MCP SDK's "tools/call" span: one trace from the
#client's request down to each step. Needs a global provider, since the SDK uses the global tracer
def test_mcp_tool_call_is_the_parent(otelSpans):
    trace.set_tracer_provider(PROVIDER)
    if trace.get_tracer_provider() is not PROVIDER:
        pytest.skip("another global tracer provider is registered in this process")
    from mcp_server import server  # pylint: disable=import-outside-toplevel

    async def call():
        async with Client(server.mcp) as client:
            return await client.call_tool("clean_prompt", {"prompt": PADDED})

    assert not anyio.run(call).is_error
    named = spans(otelSpans)
    toolCall = named["tools/call clean_prompt"]
    assert toolCall.attributes["gen_ai.operation.name"] == "execute_tool"
    workflow = named["invoke_workflow runPipeline"]
    assert isChild(workflow, toolCall)
    assert workflow.attributes["tokenwatching.tags"] == ("mcp",)
