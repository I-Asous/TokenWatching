"""
Local tracing: LangSmith-style traces kept in a SQLite file on this machine (agents/docs/progress-log.md, "Tracing").

agents/observability/tracing.py dispatches here when LOCAL_TRACING=true. Every traced call becomes a span nested under the one
running when it started, so one runPipeline call is one tree: audit, local rewrite, Optimizer turns, tools,
Validator. Each Claude API call is an "llm" span holding the full request and reply (llmSpan, used by
llm_calls.createMessage). Browse them with scripts/traces.py (list, show, serve).

Stdlib only. Spans hold the prompts people type, in plain text, so leave this off in production: like LangSmith
tracing, it's for dev and eval runs. The file is LOCAL_TRACES_DB, or evals/traces.sqlite (gitignored).
"""
import contextlib
import dataclasses
import functools
import inspect
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

from agents.paths import EVALS_DIR

logger = logging.getLogger(__name__)

DEFAULT_DB = EVALS_DIR / "traces.sqlite"
#Longest JSON kept for one span's inputs or outputs. Past it, a preview is kept instead, so one huge pasted document
#can't bloat the file. A whole Optimizer turn (system prompt, tools and conversation) is ~40,000 characters
MAX_FIELD_CHARS = 1_000_000
#Arguments never recorded as inputs: the object a method was called on
ALWAYS_DROPPED = ("self",)

SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    parent_id TEXT,
    name TEXT NOT NULL,
    run_type TEXT NOT NULL,
    start_ms REAL NOT NULL,
    end_ms REAL,
    inputs TEXT,
    outputs TEXT,
    error TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    tags TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS spans_trace ON spans (trace_id);
CREATE INDEX IF NOT EXISTS spans_roots ON spans (start_ms) WHERE parent_id IS NULL;
"""


def enabled() -> bool:
    return os.getenv("LOCAL_TRACING", "").strip().lower() in ("1", "true", "yes")


def dbPath() -> Path:
    return Path(os.getenv("LOCAL_TRACES_DB") or DEFAULT_DB)


_lock = threading.Lock()
#One connection per file, shared by every thread (each write holds _lock). Keyed by path so tests can point
#LOCAL_TRACES_DB at a temporary file
_connections: dict[str, sqlite3.Connection] = {}
_warned = False


"""
* @brief Opens (once per file) the database at dbPath(), creating the file and its table on first use.
* @post
* 1. Nothing is created until a span is written, so with tracing off no file appears.
* 2. WAL mode, so the viewer can read while a run writes, and synchronous=NORMAL, since a lost span on a crash
*    costs nothing.
"""
def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or dbPath()
    key = str(path)
    with _lock:
        connection = _connections.get(key)
        if connection is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(key, check_same_thread=False)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.executescript(SCHEMA)
            _connections[key] = connection
        return connection


#Closes every open connection (tests switch files between cases)
def closeAll():
    with _lock:
        for connection in _connections.values():
            connection.close()
        _connections.clear()


#What json.dumps can't encode on its own: dataclasses and pydantic models as their fields, sets as sorted lists,
#a SimpleNamespace as its attributes, anything else as its repr
def _encode(value):
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {field.name: getattr(value, field.name) for field in dataclasses.fields(value)}
    if hasattr(value, "model_dump") and callable(value.model_dump):
        try:
            return value.model_dump(mode="json")
        except Exception:  # pylint: disable=broad-except
            return repr(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    if isinstance(value, SimpleNamespace):
        return vars(value)
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {value}"
    return repr(value)


"""
* @brief Encodes a span's inputs or outputs as JSON text.
* @post
* 1. Anything json.dumps can't encode goes through _encode, so recording never raises.
* 2. Text over MAX_FIELD_CHARS is replaced by {"truncated": true, "chars": n, "preview": ...}.
"""
def toJson(value) -> str:
    try:
        text = json.dumps(value, default=_encode, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        text = json.dumps(repr(value), ensure_ascii=False)
    if len(text) > MAX_FIELD_CHARS:
        text = json.dumps({"truncated": True, "chars": len(text), "preview": text[:MAX_FIELD_CHARS // 10]})
    return text


@dataclasses.dataclass
class Span:
    id: str
    traceId: str
    parentId: str | None
    name: str
    runType: str
    startMs: float
    metadata: dict = dataclasses.field(default_factory=dict)
    tags: list[str] = dataclasses.field(default_factory=list)
    inputs: str | None = None #JSON text, encoded when the span starts so later changes to the objects don't show
    outputs: object = None #encoded when the span ends
    error: str | None = None


_current: ContextVar[Span | None] = ContextVar("localTraceSpan", default=None)
#Tags and metadata from traceContext, applied to each root span started inside it
_context: ContextVar[tuple[tuple[str, ...], dict]] = ContextVar("localTraceContext", default=((), {}))


def _write(finished: Span, endMs: float):
    global _warned  # pylint: disable=global-statement
    try:
        connection = connect()
        with _lock:
            connection.execute(
                "INSERT INTO spans (id, trace_id, parent_id, name, run_type, start_ms, end_ms, inputs, outputs, error,"
                " metadata, tags) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (finished.id, finished.traceId, finished.parentId, finished.name, finished.runType, finished.startMs,
                 endMs, finished.inputs, toJson(finished.outputs), finished.error, toJson(finished.metadata),
                 toJson(finished.tags)))
            connection.commit()
    except (sqlite3.Error, OSError) as error:
        #Tracing must never break a run
        if not _warned:
            logger.warning("Couldn't write a local trace span to %s: %s", dbPath(), error)
            _warned = True


#A Claude reply's usage and stop reason, copied to its span's metadata so scripts/traces.py can total them
def _llmSummary(response) -> dict:
    usage = getattr(response, "usage", None)
    summary = {
        "stopReason": getattr(response, "stop_reason", None),
        "inputTokens": getattr(usage, "input_tokens", None),
        "outputTokens": getattr(usage, "output_tokens", None),
        "cacheReadTokens": getattr(usage, "cache_read_input_tokens", None),
        "cacheWriteTokens": getattr(usage, "cache_creation_input_tokens", None),
        "toolCalls": [block.name for block in getattr(response, "content", None) or []
                      if getattr(block, "type", None) == "tool_use"] or None,
    }
    return {key: value for key, value in summary.items() if value is not None}


"""
* @brief Runs the code inside it as one span, nested under the span that's running.
* @post
* 1. The span's trace is its parent's, or a new one when there's no parent (a root). A root gets the tags and
*    metadata of every traceContext it runs in.
* 2. inputs is encoded at once (toJson). Whatever the code sets as span.outputs is encoded when it ends.
* 3. An exception is recorded as the span's error and re-raised.
* 4. The span is written when it ends, so children are written before their parent. An "llm" span's metadata gets
*    its reply's usage and stop reason (_llmSummary).
"""
@contextlib.contextmanager
def span(name: str, runType: str = "chain", inputs=None, metadata: dict | None = None):
    parent = _current.get()
    spanId = uuid.uuid4().hex
    current = Span(id=spanId, traceId=parent.traceId if parent else spanId, parentId=parent.id if parent else None,
                   name=name, runType=runType, startMs=time.time() * 1000, metadata=dict(metadata or {}))
    if parent is None:
        tags, contextMetadata = _context.get()
        current.tags = list(tags)
        current.metadata = {**contextMetadata, **current.metadata}
    current.inputs = toJson(inputs)
    token = _current.set(current)
    try:
        yield current
    except BaseException as error:
        current.error = f"{type(error).__name__}: {error}"
        raise
    finally:
        _current.reset(token)
        if runType == "llm" and current.outputs is not None:
            current.metadata.update(_llmSummary(current.outputs))
        _write(current, time.time() * 1000)


#A call's arguments by parameter name, minus self and whatever processInputs drops
def boundInputs(signature: inspect.Signature, args: tuple, kwargs: dict,
                 processInputs: Callable[[dict], dict] | None) -> dict:
    try:
        inputs = dict(signature.bind(*args, **kwargs).arguments)
    except TypeError:
        inputs = {"args": list(args), "kwargs": kwargs}
    inputs = {key: value for key, value in inputs.items() if key not in ALWAYS_DROPPED}
    return processInputs(inputs) if processInputs else inputs


"""
* @brief A decorator like LangSmith's @traceable: each call of the function is a span.
* @post
* 1. Works bare (@traceable) and with arguments: name (default: the function's name), run_type (default "chain")
*    and process_inputs (applied to the arguments by name). Other LangSmith arguments are accepted and ignored.
* 2. The span's inputs are the arguments, its outputs the return value.
"""
def traceable(*args, **kwargs):
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return _decorate(args[0])
    return lambda function: _decorate(function, **kwargs)


def _decorate(function, name: str | None = None, run_type: str = "chain",
              process_inputs: Callable[[dict], dict] | None = None, **_ignored):
    signature = inspect.signature(function)

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with span(name or function.__name__, run_type, boundInputs(signature, args, kwargs, process_inputs)) as current:
            result = function(*args, **kwargs)
            current.outputs = result
            return result
    return wrapper


"""
* @brief One Claude API call as an "llm" span: the request as inputs, the reply (set by the caller on
* span.outputs) as outputs.
* @post
* 1. Named after the agent ("optimizer", "validator"), with the model in its metadata.
* 2. The request is what was sent to messages.create. The API key is never part of it.
"""
def llmSpan(agent: str, request: dict):
    return span(agent, "llm", inputs=request, metadata={"model": request.get("model")})


#Adds metadata to the running span, minus None values. A no-op outside a span
def addMetadata(**metadata):
    current = _current.get()
    if current is not None:
        current.metadata.update({key: value for key, value in metadata.items() if value is not None})


"""
* @brief Tags and metadata for each root span started inside it (an eval's label and case id, for example).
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


#The trace the running span belongs to, or None outside a span
def currentTraceId() -> str | None:
    current = _current.get()
    return current.traceId if current else None
