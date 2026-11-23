"""
Optional tracing (agents/docs/progress-log.md, "Tracing"): a local SQLite trace store, OpenTelemetry, or LangSmith.

Every traced call site uses the helpers here, which send spans to one backend, picked on each call (activeBackend):
- local (agents/observability/local.py) when LOCAL_TRACING=true. Spans go to a SQLite file on this machine (LOCAL_TRACES_DB,
  default evals/traces.sqlite), browsed with scripts/traces.py. Stdlib only, no quota. It wins over LangSmith when
  both are on, since turning it on is an explicit choice and .env may turn LangSmith on for every run.
- OpenTelemetry (agents/observability/otel.py) when OTEL_TRACING=true: spans by the GenAI semantic conventions, sent over
  OTLP to any OpenTelemetry backend (OTEL_EXPORTER_OTLP_ENDPOINT, ...). It wins over LangSmith for the same reason.
- LangSmith when the langsmith package is installed and LANGSMITH_TRACING=true (plus LANGSMITH_API_KEY, and
  LANGSMITH_PROJECT to pick the project). langsmith is a dev dependency only (requirements-dev.txt), so the
  production image can't send traces to it.
- Otherwise none, and every helper is a no-op.

Local and LangSmith tracing record the prompts people type, in plain text, so keep them off in production.
OpenTelemetry records prompts and replies only with OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true, so it can
run in production with that left off.
"""
import contextlib
import functools
import os
from collections.abc import Callable
from types import SimpleNamespace

from agents.observability import local as local_tracing

from agents.observability import otel as otel_tracing

try:
    from langsmith import traceable as langsmithTraceable, tracing_context
    from langsmith.run_helpers import get_current_run_tree
    from langsmith.wrappers import wrap_anthropic
    AVAILABLE = True
except ImportError:
    AVAILABLE = False

LOCAL = "local"
OTEL = "otel"
LANGSMITH = "langsmith"


def langsmithEnabled() -> bool:
    if not AVAILABLE:
        return False
    try:
        from langsmith.utils import tracing_is_enabled  # pylint: disable=import-outside-toplevel
        return bool(tracing_is_enabled())
    except Exception:  # pylint: disable=broad-except
        return os.getenv("LANGSMITH_TRACING", "").strip().lower() == "true"


def activeBackend() -> str | None:
    """LOCAL when LOCAL_TRACING is on, else OTEL when OTEL_TRACING is on, else LANGSMITH when LangSmith tracing is
    on, else None."""
    if local_tracing.enabled():
        return LOCAL
    if otel_tracing.enabled():
        return OTEL
    if langsmithEnabled():
        return LANGSMITH
    return None


def traceable(*args, **kwargs):
    """
    * @brief A decorator that makes each call of the function a span in the active backend.
    * @post
    * 1. Works bare (@traceable) and with arguments (@traceable(run_type="tool", ...)), with LangSmith's names.
    * 2. Each decorated call is a span nested under the traced call that's running, so one
    *    runPipeline call is one tree: audit, local rewrite, Optimizer turns, tools, Validator.
    * 3. The backend is picked on each call, so tracing can be turned on after import (tests, scripts that load .env).
    *    With none active, the function runs as is.
    """
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return _wrap(args[0], {})
    return lambda function: _wrap(function, kwargs)


def _wrap(function, options: dict):
    localTraced = local_tracing.traceable(**options)(function)
    otelTraced = otel_tracing.traceable(**options)(function)
    langsmithTraced = langsmithTraceable(**options)(function) if AVAILABLE else function

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        backend = activeBackend()
        if backend == LOCAL:
            return localTraced(*args, **kwargs)
        if backend == OTEL:
            return otelTraced(*args, **kwargs)
        if backend == LANGSMITH:
            return langsmithTraced(*args, **kwargs)
        return function(*args, **kwargs)
    return wrapper


def traceClient(client):
    """
    Wraps an Anthropic client for LangSmith, so each messages.create is an "llm" span with request and reply. Local
    tracing records calls in llm_calls.createMessage instead (llmSpan), since the backend sends each person's calls
    on a copy of the client (with_options) that a wrapper wouldn't be on.
    """
    return wrap_anthropic(client) if AVAILABLE else client


def llmSpan(agent: str, request: dict):
    """
    A span for one Claude API call with local or OpenTelemetry tracing on: set the reply on the span's outputs.
    With LangSmith it records nothing (LangSmith gets the call from traceClient's wrapper).
    """
    backend = activeBackend()
    if backend == LOCAL:
        return local_tracing.llmSpan(agent, request)
    if backend == OTEL:
        return otel_tracing.llmSpan(agent, request)
    return contextlib.nullcontext(SimpleNamespace(outputs=None))


def withoutInputs(*names: str) -> Callable[[dict], dict]:
    """A process_inputs for @traceable that drops arguments that aren't data (hooks, callbacks)."""
    def process(inputs: dict) -> dict:
        return {key: value for key, value in inputs.items() if key not in names}
    return process


def addMetadata(**metadata):
    """Adds metadata to the running span, minus None values. A no-op when nothing is traced."""
    backend = activeBackend()
    if backend == LOCAL:
        local_tracing.addMetadata(**metadata)
    elif backend == OTEL:
        otel_tracing.addMetadata(**metadata)
    elif backend == LANGSMITH:
        run = get_current_run_tree()
        if run is not None:
            run.metadata.update({key: value for key, value in metadata.items() if value is not None})


def traceContext(tags: list[str] | None = None, metadata: dict | None = None):
    """Tags and metadata for the spans started inside it, e.g. an eval's label and case id."""
    backend = activeBackend()
    if backend == LOCAL:
        return local_tracing.traceContext(tags=tags, metadata=metadata)
    if backend == OTEL:
        return otel_tracing.traceContext(tags=tags, metadata=metadata)
    if backend == LANGSMITH:
        return tracing_context(tags=tags, metadata=metadata)
    return contextlib.nullcontext()


def currentTraceId() -> str | None:
    """The id of the trace the running span belongs to, or None when nothing is traced or outside a span."""
    backend = activeBackend()
    if backend == LOCAL:
        return local_tracing.currentTraceId()
    if backend == OTEL:
        return otel_tracing.currentTraceId()
    if backend == LANGSMITH:
        run = get_current_run_tree()
        return str(run.trace_id) if run is not None else None
    return None
