"""
Optional LangSmith tracing for dev and eval runs (agents/readme.md, "Tracing with LangSmith").

langsmith is a dev dependency only (requirements-dev.txt). The production image installs
requirements.txt alone (Dockerfile), so it can't send traces, and the prompts people type never
go to a third party from it. Keep it out of requirements.txt unless traces hide their inputs.

Without the package every helper here is a no-op. With it, nothing is sent unless
LANGSMITH_TRACING=true (plus LANGSMITH_API_KEY, and LANGSMITH_PROJECT to pick the project).
"""
import contextlib
from collections.abc import Callable

try:
    from langsmith import traceable as langsmithTraceable, tracing_context
    from langsmith.run_helpers import get_current_run_tree
    from langsmith.wrappers import wrap_anthropic
    AVAILABLE = True
except ImportError:
    AVAILABLE = False


def traceable(*args, **kwargs):
    """
    * @brief LangSmith's @traceable, or a decorator that returns the function as is without it.
    * @post
    * 1. Works bare (@traceable) and with arguments (@traceable(run_type="tool", ...)).
    * 2. Each decorated call is a span nested under the traced call that's running, so one
    *    runPipeline call is one tree: audit, local rewrite, Optimizer turns, tools, Validator.
    """
    if AVAILABLE:
        return langsmithTraceable(*args, **kwargs)
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return args[0]
    return lambda function: function


def traceClient(client):
    """Wraps an Anthropic client so each messages.create is an "llm" span with request and reply."""
    return wrap_anthropic(client) if AVAILABLE else client


def withoutInputs(*names: str) -> Callable[[dict], dict]:
    """A process_inputs for @traceable that drops arguments that aren't data (hooks, callbacks)."""
    def process(inputs: dict) -> dict:
        return {key: value for key, value in inputs.items() if key not in names}
    return process


def addMetadata(**metadata):
    """Adds metadata to the running span, minus None values. A no-op when nothing is traced."""
    if not AVAILABLE:
        return
    run = get_current_run_tree()
    if run is not None:
        run.metadata.update({key: value for key, value in metadata.items() if value is not None})


def traceContext(tags: list[str] | None = None, metadata: dict | None = None):
    """Tags and metadata for every span started inside it, e.g. an eval's label and case id."""
    if not AVAILABLE:
        return contextlib.nullcontext()
    return tracing_context(tags=tags, metadata=metadata)
