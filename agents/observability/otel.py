"""
OpenTelemetry tracing with the GenAI semantic conventions (agents/docs/progress-log.md, "Tracing").

agents/observability/tracing.py dispatches here when OTEL_TRACING=true. Spans go to any OpenTelemetry backend over OTLP (Jaeger,
Grafana Tempo, Datadog, Honeycomb, LangSmith's OTLP endpoint, Azure Monitor through a collector or its distro),
configured by the standard OTEL_* variables, so moving between vendors needs no code change.

How the pipeline maps onto the conventions (https://opentelemetry.io/docs/specs/semconv/gen-ai/):
- runPipeline                    -> "invoke_workflow runPipeline"   (gen_ai.operation.name = invoke_workflow)
- Optimizer, Validator           -> "invoke_agent <name>"           (invoke_agent, gen_ai.agent.name)
- each Optimizer tool call       -> "execute_tool <tool>"           (execute_tool, gen_ai.tool.name)
- each Claude API call (llmSpan) -> "chat <model>", kind CLIENT     (chat, gen_ai.provider.name = anthropic,
                                    request model and max_tokens, response id, model and finish reasons, and
                                    gen_ai.usage.* tokens with cache reads and writes)
- a Validator verdict            -> a "gen_ai.evaluation.result" event on the Validator span
- every other traced step (Auditor, localRewrite, ...) is an internal span under its own name
Token Watching's own attributes (cost, metadata, tags) are under "tokenwatching.".

Unlike the other backends, it's safe to run in production: prompts, replies and function arguments are recorded only
with OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true (the variable the GenAI instrumentations use). Without
it, spans hold names, timings, models, token counts, cost and errors.

The attribute names are written out here instead of imported from opentelemetry-semantic-conventions, whose GenAI
attributes are deprecated there (they moved to the GenAI conventions repo).
"""
import contextlib
import functools
import inspect
import json
import logging
import os
import sys
import threading
from collections.abc import Callable
from contextvars import ContextVar

from opentelemetry import trace
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

from agents.observability import local as local_tracing

logger = logging.getLogger(__name__)

#The instrumentation scope spans are reported under, and the service name when OTEL_SERVICE_NAME isn't set
TRACER_NAME = "token-watching"
DEFAULT_SERVICE_NAME = "token-watching"

#GenAI semantic convention names
OPERATION = "gen_ai.operation.name"
PROVIDER = "gen_ai.provider.name"
AGENT_NAME = "gen_ai.agent.name"
WORKFLOW_NAME = "gen_ai.workflow.name"
TOOL_NAME = "gen_ai.tool.name"
TOOL_TYPE = "gen_ai.tool.type"
TOOL_ARGUMENTS = "gen_ai.tool.call.arguments"
TOOL_RESULT = "gen_ai.tool.call.result"
REQUEST_MODEL = "gen_ai.request.model"
REQUEST_MAX_TOKENS = "gen_ai.request.max_tokens"
REQUEST_TEMPERATURE = "gen_ai.request.temperature"
RESPONSE_ID = "gen_ai.response.id"
RESPONSE_MODEL = "gen_ai.response.model"
FINISH_REASONS = "gen_ai.response.finish_reasons"
INPUT_TOKENS = "gen_ai.usage.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
CACHE_READ_TOKENS = "gen_ai.usage.cache_read.input_tokens"
CACHE_WRITE_TOKENS = "gen_ai.usage.cache_creation.input_tokens"
INPUT_MESSAGES = "gen_ai.input.messages"
OUTPUT_MESSAGES = "gen_ai.output.messages"
SYSTEM_INSTRUCTIONS = "gen_ai.system_instructions"
EVALUATION_EVENT = "gen_ai.evaluation.result"
EVALUATION_NAME = "gen_ai.evaluation.name"
EVALUATION_SCORE = "gen_ai.evaluation.score.value"
EVALUATION_LABEL = "gen_ai.evaluation.score.label"
EVALUATION_EXPLANATION = "gen_ai.evaluation.explanation"
ERROR_TYPE = "error.type"

CHAT = "chat"
INVOKE_AGENT = "invoke_agent"
INVOKE_WORKFLOW = "invoke_workflow"
EXECUTE_TOOL = "execute_tool"
ANTHROPIC = "anthropic"

#Traced steps that are a GenAI operation, by their traced name. A run_type="tool" step is an execute_tool span
OPERATIONS = {"runPipeline": INVOKE_WORKFLOW, "Optimizer": INVOKE_AGENT, "Validator": INVOKE_AGENT}
#What the Validator's verdict is reported as (gen_ai.evaluation.name)
VALIDATOR_EVALUATION = "intent_preserved"

#Prefix for Token Watching's own attributes: addMetadata, traceContext, cost, captured function inputs and outputs
PREFIX = "tokenwatching."

#Anthropic stop reasons as the finish reasons the output-message schema allows
FINISH_REASON_MAP = {"end_turn": "stop", "stop_sequence": "stop", "pause_turn": "stop", "max_tokens": "length",
                     "model_context_window_exceeded": "length", "tool_use": "tool_call", "refusal": "content_filter"}

TRUE_VALUES = ("1", "true", "yes", "on")
#Values of OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT that turn capture on: true, and the newer
#instrumentations' SPAN_ONLY / SPAN_AND_EVENT (this backend only writes span attributes)
CAPTURE_VALUES = TRUE_VALUES + ("span_only", "span_and_event")


def enabled() -> bool:
    return os.getenv("OTEL_TRACING", "").strip().lower() in TRUE_VALUES


#Whether prompts, replies and function arguments go on spans. Off by default: they're what people type
def captureContent() -> bool:
    return os.getenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "").strip().lower() in CAPTURE_VALUES


_lock = threading.Lock()
_provider: TracerProvider | None = None


#The exporters OTEL_TRACES_EXPORTER names (comma-separated): otlp (default), console, none
def _processors() -> list:
    processors = []
    for name in (part.strip().lower() for part in os.getenv("OTEL_TRACES_EXPORTER", "otlp").split(",")):
        if name == "otlp":
            #Imported here: only the OTLP route needs the exporter package
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import \
                OTLPSpanExporter  # pylint: disable=import-outside-toplevel
            #Endpoint, headers and timeout come from OTEL_EXPORTER_OTLP_* (default http://localhost:4318)
            processors.append(BatchSpanProcessor(OTLPSpanExporter()))
        elif name == "console":
            #stderr, since stdout carries the MCP server's protocol
            processors.append(SimpleSpanProcessor(ConsoleSpanExporter(out=sys.stderr)))
        elif name not in ("none", ""):
            logger.warning("Unknown OTEL_TRACES_EXPORTER %r, ignored (expected otlp, console or none)", name)
    return processors


"""
* @brief The TracerProvider spans go to, set up on first use.
* @post
* 1. A provider the app already registered (the Azure Monitor distro's configure_azure_monitor(), opentelemetry-
*    instrument, a test) is used as is, so its exporters and resource apply.
* 2. Otherwise one is built from the standard variables (OTEL_SERVICE_NAME, OTEL_RESOURCE_ATTRIBUTES,
*    OTEL_TRACES_EXPORTER, OTEL_EXPORTER_OTLP_*) and registered globally, so other OpenTelemetry spans in the process
*    (the MCP SDK's "tools/call" spans) are in the same traces.
* 3. Its batch processor flushes at exit (TracerProvider's shutdown_on_exit), so a short script loses no spans.
"""
def setup() -> TracerProvider:
    global _provider  # pylint: disable=global-statement
    with _lock:
        if _provider is None:
            current = trace.get_tracer_provider()
            if isinstance(current, TracerProvider):
                _provider = current
            else:
                attributes = {} if os.getenv("OTEL_SERVICE_NAME") else {SERVICE_NAME: DEFAULT_SERVICE_NAME}
                provider = TracerProvider(resource=Resource.create(attributes))
                for processor in _processors():
                    provider.add_span_processor(processor)
                trace.set_tracer_provider(provider)
                _provider = provider
        return _provider


#Sends spans to this provider instead of the global one (tests)
def useProvider(provider: TracerProvider | None):
    global _provider  # pylint: disable=global-statement
    with _lock:
        _provider = provider


def tracer() -> trace.Tracer:
    return setup().get_tracer(TRACER_NAME)


#A value as an attribute: str, bool, int and float as is, a list of str as a list, anything else as JSON text
def attributeValue(value):
    if isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return list(value)
    return local_tracing.toJson(value)


def setAttributes(otelSpan, attributes: dict, prefix: str = ""):
    for key, value in attributes.items():
        if value is not None:
            otelSpan.set_attribute(prefix + key, attributeValue(value))


#Tags and metadata from traceContext, applied to the first Token Watching span started inside it
_context: ContextVar[tuple[tuple[str, ...], dict]] = ContextVar("otelTraceContext", default=((), {}))
#Whether a Token Watching span is running, so traceContext applies to the outermost one only (like local tracing)
_inside: ContextVar[bool] = ContextVar("otelInsideSpan", default=False)


class SpanHandle:
    """The running span as call sites see it: set .outputs to record the result when the span ends."""

    def __init__(self, otelSpan):
        self.span = otelSpan
        self.outputs = None


"""
* @brief Runs the code inside it as one span, a child of the span that's running (ours, or another library's).
* @post
* 1. The outermost Token Watching span gets the tags and metadata of every traceContext it runs in.
* 2. With content capture on, inputs and the outputs set on the handle are recorded (as JSON, via local_tracing's
*    encoder) under tokenwatching.inputs / tokenwatching.outputs. Off, they aren't.
* 3. An exception is recorded on the span (error.type, ERROR status, an exception event) and re-raised.
* 4. onEnd(handle) runs before the span ends, for attributes taken from the outputs.
* 5. Recording never breaks a run: a failure setting attributes is logged and the code's result is kept.
"""
@contextlib.contextmanager
def span(name: str, kind: SpanKind = SpanKind.INTERNAL, attributes: dict | None = None, inputs=None,
         onEnd: Callable[[SpanHandle], None] | None = None):
    with tracer().start_as_current_span(name, kind=kind, record_exception=False,
                                        set_status_on_exception=False) as otelSpan:
        handle = SpanHandle(otelSpan)
        try:
            setAttributes(otelSpan, attributes or {})
            if not _inside.get():
                tags, metadata = _context.get()
                if tags:
                    otelSpan.set_attribute(PREFIX + "tags", list(tags))
                setAttributes(otelSpan, metadata, PREFIX)
            if inputs is not None and captureContent():
                otelSpan.set_attribute(PREFIX + "inputs", local_tracing.toJson(inputs))
        except Exception:  # pylint: disable=broad-except
            logger.debug("Couldn't set span attributes on %s", name, exc_info=True)
        token = _inside.set(True)
        try:
            yield handle
        except BaseException as error:
            otelSpan.set_attribute(ERROR_TYPE, type(error).__qualname__)
            otelSpan.record_exception(error)
            otelSpan.set_status(Status(StatusCode.ERROR, f"{type(error).__name__}: {error}"))
            raise
        finally:
            _inside.reset(token)
            try:
                if onEnd:
                    onEnd(handle)
                if handle.outputs is not None and captureContent():
                    otelSpan.set_attribute(PREFIX + "outputs", local_tracing.toJson(handle.outputs))
            except Exception:  # pylint: disable=broad-except
                logger.debug("Couldn't record the outputs of %s", name, exc_info=True)


#The Validator's verdict as a gen_ai.evaluation.result event (its reasoning only with content capture on)
def _recordEvaluation(handle: SpanHandle):
    result = handle.outputs
    if result is None or not hasattr(result, "passed"):
        return
    event = {EVALUATION_NAME: VALIDATOR_EVALUATION, EVALUATION_LABEL: "pass" if result.passed else "fail"}
    if isinstance(getattr(result, "qualityScore", None), (int, float)):
        event[EVALUATION_SCORE] = result.qualityScore
    if captureContent() and getattr(result, "reasoning", None):
        event[EVALUATION_EXPLANATION] = result.reasoning
    handle.span.add_event(EVALUATION_EVENT, event)


"""
* @brief A decorator like LangSmith's @traceable: each call of the function is a span.
* @post
* 1. Works bare and with arguments: name (default: the function's name), run_type and process_inputs, as in
*    local_tracing.traceable. Other LangSmith arguments are accepted and ignored.
* 2. The span is named and tagged by the GenAI conventions where the step is one (OPERATIONS, run_type="tool"),
*    and keeps its own name otherwise.
"""
def traceable(*args, **kwargs):
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return _decorate(args[0])
    return lambda function: _decorate(function, **kwargs)


def _decorate(function, name: str | None = None, run_type: str = "chain",
              process_inputs: Callable[[dict], dict] | None = None, **_ignored):
    signature = inspect.signature(function)
    stepName = name or function.__name__

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        inputs = local_tracing.boundInputs(signature, args, kwargs, process_inputs)
        spanName, attributes = _operation(stepName, run_type, inputs)
        onEnd = _recordEvaluation if stepName == "Validator" else None
        with span(spanName, attributes=attributes, inputs=inputs, onEnd=onEnd) as handle:
            result = function(*args, **kwargs)
            handle.outputs = result
            return result
    return wrapper


#A traced step's span name and GenAI attributes
def _operation(stepName: str, runType: str, inputs: dict) -> tuple[str, dict]:
    if runType == "tool":
        toolName = inputs.get("name") if isinstance(inputs.get("name"), str) else stepName
        attributes = {OPERATION: EXECUTE_TOOL, TOOL_NAME: toolName, TOOL_TYPE: "function"}
        if captureContent() and "toolInput" in inputs:
            attributes[TOOL_ARGUMENTS] = local_tracing.toJson(inputs["toolInput"])
        return f"{EXECUTE_TOOL} {toolName}", attributes
    operation = OPERATIONS.get(stepName)
    if operation == INVOKE_AGENT:
        return f"{INVOKE_AGENT} {stepName}", {OPERATION: INVOKE_AGENT, AGENT_NAME: stepName, PROVIDER: ANTHROPIC}
    if operation == INVOKE_WORKFLOW:
        return f"{INVOKE_WORKFLOW} {stepName}", {OPERATION: INVOKE_WORKFLOW, WORKFLOW_NAME: stepName}
    return stepName, {}


#An Anthropic content block as a message part of the GenAI conventions' message schema
def _part(block) -> dict:
    get = block.get if isinstance(block, dict) else lambda key, default=None: getattr(block, key, default)
    kind = get("type")
    if kind == "text":
        return {"type": "text", "content": get("text")}
    if kind == "tool_use":
        return {"type": "tool_call", "id": get("id"), "name": get("name"), "arguments": get("input")}
    if kind == "tool_result":
        return {"type": "tool_call_response", "id": get("tool_use_id"), "response": get("content")}
    if kind == "thinking":
        return {"type": "reasoning", "content": get("thinking")}
    return {"type": kind or "unknown"}


def _parts(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "content": content}]
    return [_part(block) for block in content or []]


#The request's messages and system prompt as gen_ai.input.messages / gen_ai.system_instructions (JSON text)
def _requestContent(request: dict) -> dict:
    content = {INPUT_MESSAGES: json.dumps([{"role": message.get("role"), "parts": _parts(message.get("content"))}
                                           for message in request.get("messages") or []], default=str)}
    if request.get("system"):
        content[SYSTEM_INSTRUCTIONS] = json.dumps(_parts(request["system"]), default=str)
    return content


"""
* @brief The attributes of a Claude reply: response id and model, finish reasons, token usage, cost, and with
*        content capture on, the reply as gen_ai.output.messages.
* @post
* 1. gen_ai.usage.input_tokens counts every input token, cache reads and writes included (the conventions ask for
*    the total; Anthropic's input_tokens leaves cached tokens out), and the cache counts are also given apart.
* 2. tokenwatching.cost_usd prices the call with config/prices.yaml, the same way the DB's llm_call rows are priced,
*    so dashboards and the DB agree. It's left out for a model with no price.
"""
def _responseAttributes(response, requestModel: str | None) -> dict:
    #Imported here: llm_calls imports agents.observability.tracing, which imports this module
    from agents.llm.calls import loadPrices, usageCounts  # pylint: disable=import-outside-toplevel
    attributes = {RESPONSE_ID: getattr(response, "id", None), RESPONSE_MODEL: getattr(response, "model", None)}
    stopReason = getattr(response, "stop_reason", None)
    if stopReason:
        attributes[FINISH_REASONS] = [stopReason]
    usage = getattr(response, "usage", None)
    if usage is not None:
        counts = usageCounts(usage)
        written = counts["cache_creation_input_tokens"] + counts["cache_creation_1h_input_tokens"]
        attributes.update({
            INPUT_TOKENS: counts["input_tokens"] + counts["cache_read_input_tokens"] + written,
            OUTPUT_TOKENS: counts["output_tokens"],
            CACHE_READ_TOKENS: counts["cache_read_input_tokens"],
            CACHE_WRITE_TOKENS: written,
        })
        price = loadPrices().get(requestModel)
        if price:
            attributes[PREFIX + "cost_usd"] = sum(price[key] * count for key, count in counts.items())
    if captureContent():
        attributes[OUTPUT_MESSAGES] = json.dumps([{
            "role": "assistant",
            "parts": _parts(getattr(response, "content", None)),
            "finish_reason": FINISH_REASON_MAP.get(stopReason, stopReason or "stop"),
        }], default=str)
    return attributes


"""
* @brief One Claude API call as a "chat <model>" CLIENT span, by the GenAI conventions. The caller sets the reply
*        on the handle's outputs.
* @post
* 1. Request attributes: operation, provider, model, max_tokens, temperature, and tokenwatching.agent (which agent
*    made the call). With content capture on, the messages and system prompt too. Never the API key.
* 2. When the reply is set, its attributes (_responseAttributes) are added before the span ends.
* 3. A failed call is an error span (error.type is the exception class, e.g. APIConnectionError).
"""
def llmSpan(agent: str, request: dict):
    model = request.get("model")
    attributes = {OPERATION: CHAT, PROVIDER: ANTHROPIC, REQUEST_MODEL: model,
                  REQUEST_MAX_TOKENS: request.get("max_tokens"), REQUEST_TEMPERATURE: request.get("temperature"),
                  PREFIX + "agent": agent}
    if captureContent():
        attributes.update(_requestContent(request))

    def onEnd(handle: SpanHandle):
        if handle.outputs is not None:
            setAttributes(handle.span, _responseAttributes(handle.outputs, model))
            #The reply is on the span as gen_ai.output.messages already; don't record it twice
            handle.outputs = None

    return span(f"{CHAT} {model}" if model else CHAT, SpanKind.CLIENT, attributes, onEnd=onEnd)


#Adds metadata to the running span as tokenwatching.* attributes, minus None values
def addMetadata(**metadata):
    current = trace.get_current_span()
    if current.is_recording():
        setAttributes(current, metadata, PREFIX)


"""
* @brief Tags and metadata for the outermost span started inside it (an eval's label and case id, the MCP tag).
* @post
* 1. Nested contexts add up: tags are appended, and an inner context's metadata wins on the same key.
"""
@contextlib.contextmanager
def traceContext(tags: list[str] | None = None, metadata: dict | None = None):
    outerTags, outerMetadata = _context.get()
    token = _context.set((outerTags + tuple(tags or ()), {**outerMetadata, **(metadata or {})}))
    try:
        yield
    finally:
        _context.reset(token)


#The running trace's id as 32 hex characters (what Jaeger, Tempo and the rest search by), or None outside a span
def currentTraceId() -> str | None:
    context = trace.get_current_span().get_span_context()
    return trace.format_trace_id(context.trace_id) if context.is_valid else None
