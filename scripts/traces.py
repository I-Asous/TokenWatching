"""
Browses the local trace store (agents/observability/local.py): every pipeline run recorded with LOCAL_TRACING=true.

Usage:
python3 scripts/traces.py list [--tag phase10] [--case filler-dragon] [--name runPipeline] [--errors] [--limit 30]
python3 scripts/traces.py show TRACE_ID [--full] [--system]
python3 scripts/traces.py serve [--port 8765]
python3 scripts/traces.py prune --older-than 14d

TRACE_ID can be the first few characters of an id, as list prints it. An eval record's traceId opens its case.
The file is LOCAL_TRACES_DB, or evals/traces.sqlite. Stdlib only, and serve listens on 127.0.0.1 only.
"""
import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents.observability.local import dbPath  # noqa: E402

SHORT_ID = 8
#System prompt characters show prints without --system: the Optimizer's is ~20,000 and the same on every turn
SYSTEM_PREVIEW = 160
TEXT_PREVIEW = 300

TRACE_LIST_SQL = """
SELECT s.trace_id, s.name, s.start_ms, s.end_ms, s.error, s.tags, s.metadata,
       (SELECT COUNT(*) FROM spans c WHERE c.trace_id = s.trace_id AND c.run_type = 'llm') AS llm_calls,
       (SELECT COALESCE(SUM(COALESCE(json_extract(c.metadata, '$.inputTokens'), 0)
                            + COALESCE(json_extract(c.metadata, '$.cacheReadTokens'), 0)
                            + COALESCE(json_extract(c.metadata, '$.cacheWriteTokens'), 0)
                            + COALESCE(json_extract(c.metadata, '$.outputTokens'), 0)), 0)
          FROM spans c WHERE c.trace_id = s.trace_id AND c.run_type = 'llm') AS tokens,
       (SELECT COUNT(*) FROM spans c WHERE c.trace_id = s.trace_id AND c.error IS NOT NULL) AS errors
FROM spans s
WHERE s.parent_id IS NULL {filters}
ORDER BY s.start_ms DESC
LIMIT ?
"""


def openDb(path: Path | None = None) -> sqlite3.Connection:
    path = path or dbPath()
    if not path.exists():
        sys.exit(f"No traces yet at {path}. Run the pipeline with LOCAL_TRACING=true first.")
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    return connection


def loads(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


"""
* @brief The newest root spans (one per trace), with filters.
* @post
* 1. tag matches one of the root's tags, case its caseId metadata, name its span name; errors keeps traces with a
*    failed span anywhere in them.
* 2. Each row has the trace id, name, start, duration in ms, tags, metadata, LLM call count, every token those calls
*    sent and got back (cache reads and writes included, as llm_calls counts them), and failed span count.
"""
def listTraces(connection: sqlite3.Connection, tag: str | None = None, case: str | None = None,
               name: str | None = None, errors: bool = False, limit: int = 30) -> list[dict]:
    filters, params = [], []
    if tag:
        filters.append("AND EXISTS (SELECT 1 FROM json_each(s.tags) WHERE value = ?)")
        params.append(tag)
    if case:
        filters.append("AND json_extract(s.metadata, '$.caseId') = ?")
        params.append(case)
    if name:
        filters.append("AND s.name = ?")
        params.append(name)
    if errors:
        filters.append("AND EXISTS (SELECT 1 FROM spans c WHERE c.trace_id = s.trace_id AND c.error IS NOT NULL)")
    rows = connection.execute(TRACE_LIST_SQL.format(filters=" ".join(filters)), [*params, limit]).fetchall()
    return [{
        "traceId": row["trace_id"], "name": row["name"], "startMs": row["start_ms"],
        "durationMs": round(row["end_ms"] - row["start_ms"]) if row["end_ms"] else None,
        "tags": loads(row["tags"]) or [], "metadata": loads(row["metadata"]) or {},
        "llmCalls": row["llm_calls"], "tokens": row["tokens"], "errors": row["errors"],
    } for row in rows]


#The full trace id a prefix names. Exits with the candidates when it names none or several
def resolveTraceId(connection: sqlite3.Connection, prefix: str) -> str:
    ids = [row[0] for row in connection.execute(
        "SELECT DISTINCT trace_id FROM spans WHERE trace_id LIKE ? LIMIT 6", (prefix + "%",))]
    if len(ids) == 1:
        return ids[0]
    if not ids:
        raise LookupError(f"No trace starts with {prefix!r}.")
    raise LookupError(f"{prefix!r} matches several traces: {', '.join(i[:12] for i in ids)}. Give more characters.")


#Every span of a trace, in start order, with JSON fields decoded
def traceSpans(connection: sqlite3.Connection, traceId: str) -> list[dict]:
    rows = connection.execute("SELECT * FROM spans WHERE trace_id = ? ORDER BY start_ms", (traceId,)).fetchall()
    return [{
        "id": row["id"], "parentId": row["parent_id"], "name": row["name"], "runType": row["run_type"],
        "startMs": row["start_ms"], "endMs": row["end_ms"],
        "durationMs": round(row["end_ms"] - row["start_ms"]) if row["end_ms"] else None,
        "inputs": loads(row["inputs"]), "outputs": loads(row["outputs"]), "error": row["error"],
        "metadata": loads(row["metadata"]) or {}, "tags": loads(row["tags"]) or [],
    } for row in rows]


#Spans as (depth, span) in tree order. A span whose parent isn't in the trace (a run that crashed) is a root
def walkTree(spans: list[dict]) -> list[tuple[int, dict]]:
    ids = {span["id"] for span in spans}
    children: dict[str | None, list[dict]] = {}
    for span in spans:
        children.setdefault(span["parentId"] if span["parentId"] in ids else None, []).append(span)
    ordered = []
    def visit(span, depth):
        ordered.append((depth, span))
        for child in children.get(span["id"], []):
            visit(child, depth + 1)
    for root in children.get(None, []):
        visit(root, 0)
    return ordered


def firstLine(text, limit: int = 120) -> str:
    text = str(text or "").strip().splitlines()[0] if str(text or "").strip() else ""
    return text if len(text) <= limit else text[:limit - 1] + "…"


"""
* @brief One line saying what a span did, for show and the web viewer.
* @post
* 1. An llm span: model, tokens in and out, stop reason and the tools it called.
* 2. A runTool span: the tool, and "refused: <first line>" or "ok" (runTool returns (content, isError, result)).
* 3. A Validator span: passed or failed, with its score. A validateSubmission span likewise.
* 4. Anything else: "" (its error, if any, is shown separately).
"""
def summarize(span: dict) -> str:
    metadata, outputs, inputs = span["metadata"], span["outputs"], span["inputs"] or {}
    if span["runType"] == "llm":
        parts = [str(metadata.get("model", ""))]
        if "inputTokens" in metadata:
            parts.append(f"{metadata.get('inputTokens')} in / {metadata.get('outputTokens')} out")
        if metadata.get("cacheReadTokens"):
            parts.append(f"{metadata['cacheReadTokens']} cached")
        if metadata.get("stopReason"):
            parts.append(str(metadata["stopReason"]))
        if metadata.get("toolCalls"):
            parts.append("calls " + ", ".join(metadata["toolCalls"]))
        return " · ".join(part for part in parts if part)
    if span["name"] == "runTool" and isinstance(outputs, list) and len(outputs) >= 2:
        tool = inputs.get("name", "") if isinstance(inputs, dict) else ""
        return f"{tool}: refused: {firstLine(outputs[0])}" if outputs[1] else f"{tool}: ok"
    if span["name"] in ("Validator", "validateSubmission") and isinstance(outputs, dict) and "passed" in outputs:
        return f"{'passed' if outputs['passed'] else 'FAILED'} ({outputs.get('qualityScore')}/10) " \
               f"{firstLine(outputs.get('reasoning'), 100)}"
    return ""


#A content block of a message or reply, as text lines
def blockLines(block, preview: int) -> list[str]:
    if isinstance(block, str):
        return [shorten(block, preview)]
    kind = block.get("type")
    if kind == "text":
        return [shorten(block.get("text", ""), preview)]
    if kind == "tool_use":
        return [f"[tool_use {block.get('name')}] {json.dumps(block.get('input'), ensure_ascii=False)}"]
    if kind == "tool_result":
        flag = " ERROR" if block.get("is_error") else ""
        return [f"[tool_result{flag}] {shorten(contentText(block.get('content')), preview)}"]
    if kind == "thinking":
        return ["[thinking]"]
    return [f"[{kind}]"]


def contentText(content) -> str:
    if isinstance(content, list):
        return " ".join(block.get("text", "") if isinstance(block, dict) else str(block) for block in content)
    return str(content or "")


def shorten(text: str, limit: int) -> str:
    text = str(text)
    return text if limit <= 0 or len(text) <= limit else text[:limit] + f"… ({len(text)} chars)"


#An llm span's request and reply as a chat: system prompt (shortened unless showSystem), messages, then the reply
def chatLines(span: dict, showSystem: bool) -> list[str]:
    request, reply = span["inputs"] or {}, span["outputs"] or {}
    lines = []
    system = request.get("system")
    if system:
        text = contentText(system) if isinstance(system, list) else str(system)
        lines.append("system: " + (text if showSystem else shorten(text, SYSTEM_PREVIEW)))
    for message in request.get("messages", []):
        content = message.get("content")
        blocks = content if isinstance(content, list) else [content]
        for block in blocks:
            for line in blockLines(block, 0 if showSystem else TEXT_PREVIEW * 4):
                lines.append(f"{message.get('role')}: {line}")
    if isinstance(reply, dict):
        for block in reply.get("content") or []:
            for line in blockLines(block, 0):
                lines.append(f"reply: {line}")
    return lines


def printTrace(spans: list[dict], full: bool = False, showSystem: bool = False):
    for depth, span in walkTree(spans):
        indent = "  " * depth
        duration = f"{span['durationMs']} ms" if span["durationMs"] is not None else "unfinished"
        kind = f" [{span['runType']}]" if span["runType"] not in ("chain",) else ""
        summary = summarize(span)
        print(f"{indent}{span['name']}{kind}  {duration}{'  ' + summary if summary else ''}")
        if span["error"]:
            print(f"{indent}  ! {span['error']}")
        if depth == 0 and (span["tags"] or span["metadata"]):
            print(f"{indent}  tags {span['tags']}  metadata {json.dumps(span['metadata'], ensure_ascii=False)}")
        if not full:
            continue
        if span["runType"] == "llm":
            for line in chatLines(span, showSystem):
                print(f"{indent}  | {line}")
        else:
            print(f"{indent}  in:  {json.dumps(span['inputs'], ensure_ascii=False)}")
            print(f"{indent}  out: {json.dumps(span['outputs'], ensure_ascii=False)}")


def formatTime(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%m-%d %H:%M:%S")


def printList(traces: list[dict]):
    if not traces:
        print("No traces match.")
        return
    print(f"{'trace':<{SHORT_ID}}  {'started':<14}  {'name':<12} {'ms':>6}  {'llm':>3}  {'tokens':>7}  err  tags / case")
    for trace in traces:
        case = trace["metadata"].get("caseId", "")
        tags = ",".join(tag for tag in trace["tags"] if tag)
        print(f"{trace['traceId'][:SHORT_ID]:<{SHORT_ID}}  {formatTime(trace['startMs']):<14}  {trace['name'][:12]:<12} "
              f"{trace['durationMs'] or 0:>6}  {trace['llmCalls']:>3}  {trace['tokens']:>7}  "
              f"{'!' if trace['errors'] else ' ':>3}  {tags}{'  ' + case if case else ''}")


#"14d", "12h", "30m" as milliseconds
def parseAge(text: str) -> float:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([dhm])", text.strip())
    if not match:
        raise ValueError(f"Use a number and d, h or m, like 14d (got {text!r})")
    return float(match.group(1)) * {"d": 86_400_000, "h": 3_600_000, "m": 60_000}[match.group(2)]


#Deletes every trace whose newest span ended before the cutoff, then compacts the file. Returns the traces deleted
def prune(path: Path, olderThanMs: float) -> int:
    cutoff = time.time() * 1000 - olderThanMs
    connection = sqlite3.connect(path)
    try:
        old = [row[0] for row in connection.execute(
            "SELECT trace_id FROM spans GROUP BY trace_id HAVING MAX(COALESCE(end_ms, start_ms)) < ?", (cutoff,))]
        connection.executemany("DELETE FROM spans WHERE trace_id = ?", [(traceId,) for traceId in old])
        connection.commit()
        connection.execute("VACUUM")
    finally:
        connection.close()
    return len(old)


VIEWER_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Local Traces</title>
<style>
:root { --bg:#fbfbfa; --panel:#fff; --text:#1d1d1b; --muted:#6b6b66; --line:#e3e2de; --accent:#2f5fd0;
        --bad:#b42318; --badbg:#fde8e7; --okbg:#e7f4ea; --ok:#1e7a3a; --code:#f4f3f0; --sel:#eaf0fd; }
@media (prefers-color-scheme: dark) { :root { --bg:#161615; --panel:#1f1f1d; --text:#e9e8e4; --muted:#9a9993;
        --line:#33332f; --accent:#7ea2ff; --bad:#ff8a80; --badbg:#3a1f1d; --okbg:#1c3324; --ok:#7fd49a;
        --code:#262623; --sel:#24304d; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text); font:14px/1.45 -apple-system,system-ui,sans-serif; }
header { display:flex; gap:8px; align-items:center; padding:10px 16px; border-bottom:1px solid var(--line); flex-wrap:wrap; }
header h1 { font-size:15px; margin:0 12px 0 0; }
input, button { font:inherit; color:inherit; background:var(--panel); border:1px solid var(--line); border-radius:6px; padding:4px 8px; }
button { cursor:pointer; }
main { display:grid; grid-template-columns:minmax(260px,1fr) minmax(280px,1.2fr) minmax(320px,2fr); height:calc(100vh - 50px); }
section { overflow:auto; border-right:1px solid var(--line); }
.row { padding:7px 12px; border-bottom:1px solid var(--line); cursor:pointer; }
.row:hover, .row.sel { background:var(--sel); }
.muted { color:var(--muted); font-size:12px; }
.bad { color:var(--bad); } .ok { color:var(--ok); }
.tree div.node { padding:3px 8px; cursor:pointer; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; border-radius:4px; }
.tree div.node:hover, .tree div.node.sel { background:var(--sel); }
.pill { font-size:11px; padding:0 6px; border-radius:9px; background:var(--code); margin-left:4px; }
#detail { padding:12px 16px; }
pre { background:var(--code); padding:8px 10px; border-radius:6px; white-space:pre-wrap; word-break:break-word; font:12px/1.4 ui-monospace,Menlo,monospace; }
.msg { border-left:3px solid var(--line); padding:4px 10px; margin:6px 0; }
.msg.reply { border-color:var(--accent); }
.msg .who { font-size:11px; text-transform:uppercase; color:var(--muted); letter-spacing:.04em; }
.block-err { background:var(--badbg); }
@media (max-width: 800px) { main { grid-template-columns:1fr; height:auto; } section { border-right:0; border-bottom:1px solid var(--line); max-height:60vh; } }
</style></head><body>
<header><h1>Local traces</h1>
<input id="tag" placeholder="tag (e.g. phase10)" size="16"><input id="case" placeholder="case id" size="16">
<label class="muted"><input type="checkbox" id="errors"> errors only</label><button id="go">Filter</button>
<span class="muted" id="count"></span></header>
<main><section id="list"></section><section class="tree" id="tree"></section><section id="detail"><p class="muted">Pick a trace, then a step.</p></section></main>
<script>
const $ = (id) => document.getElementById(id);
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
function pre(value) { return el("pre", "", typeof value === "string" ? value : JSON.stringify(value, null, 2)); }
async function loadList() {
  const q = new URLSearchParams({ tag: $("tag").value, case: $("case").value, errors: $("errors").checked ? "1" : "" });
  const traces = await (await fetch("/api/traces?" + q)).json();
  $("count").textContent = traces.length + " traces";
  const list = $("list"); list.replaceChildren();
  for (const t of traces) {
    const row = el("div", "row");
    const title = el("div", "", t.name + "  ");
    title.append(el("span", "muted", (t.durationMs ?? "?") + " ms · " + t.llmCalls + " llm · " + t.tokens + " tok"));
    if (t.errors) title.append(el("span", "pill bad", "error"));
    row.append(title, el("div", "muted", new Date(t.startMs).toLocaleString() + "  " + t.tags.join(", ") + (t.metadata.caseId ? "  " + t.metadata.caseId : "")));
    row.onclick = () => { for (const r of list.children) r.classList.remove("sel"); row.classList.add("sel"); loadTrace(t.traceId); };
    list.append(row);
  }
}
async function loadTrace(id) {
  const data = await (await fetch("/api/trace/" + encodeURIComponent(id))).json();
  const tree = $("tree"); tree.replaceChildren();
  for (const s of data.spans) {
    const node = el("div", "node");
    node.style.paddingLeft = (8 + s.depth * 16) + "px";
    node.append(el("span", s.error ? "bad" : "", s.name));
    if (s.runType !== "chain") node.append(el("span", "pill", s.runType));
    node.append(el("span", "muted", "  " + (s.durationMs ?? "?") + " ms  " + (s.summary || "")));
    node.onclick = () => { for (const n of tree.children) n.classList.remove("sel"); node.classList.add("sel"); showSpan(s); };
    tree.append(node);
  }
  if (data.spans.length) { tree.children[0].classList.add("sel"); showSpan(data.spans[0]); }
}
function blockEl(block) {
  if (typeof block === "string") return el("div", "", block);
  if (block.type === "text") return el("div", "", block.text);
  if (block.type === "tool_use") { const d = el("div"); d.append(el("b", "", "tool_use " + block.name)); d.append(pre(block.input)); return d; }
  if (block.type === "tool_result") {
    const d = el("div", block.is_error ? "block-err" : "");
    d.append(el("b", block.is_error ? "bad" : "ok", block.is_error ? "tool_result (refused)" : "tool_result"));
    const c = Array.isArray(block.content) ? block.content.map((b) => b.text ?? "").join(" ") : String(block.content ?? "");
    d.append(pre(c)); return d;
  }
  return el("div", "muted", "[" + block.type + "]");
}
function chat(span) {
  const box = el("div"); const req = span.inputs || {}; const reply = span.outputs || {};
  if (req.system) {
    const d = el("details"); d.append(el("summary", "muted", "system prompt"));
    d.append(pre(Array.isArray(req.system) ? req.system.map((b) => b.text).join("\n") : req.system)); box.append(d);
  }
  for (const m of req.messages || []) {
    const msg = el("div", "msg"); msg.append(el("div", "who", m.role));
    for (const b of Array.isArray(m.content) ? m.content : [m.content]) msg.append(blockEl(b));
    box.append(msg);
  }
  const r = el("div", "msg reply"); r.append(el("div", "who", "reply · " + (reply.stop_reason || "")));
  for (const b of reply.content || []) r.append(blockEl(b));
  box.append(r);
  const rest = { ...req }; delete rest.system; delete rest.messages;
  const d = el("details"); d.append(el("summary", "muted", "request settings (tools, model, output config)")); d.append(pre(rest)); box.append(d);
  return box;
}
function showSpan(s) {
  const d = $("detail"); d.replaceChildren();
  d.append(el("h3", "", s.name), el("div", "muted", s.runType + " · " + (s.durationMs ?? "?") + " ms · " + new Date(s.startMs).toLocaleTimeString()));
  if (s.summary) d.append(el("p", "", s.summary));
  if (s.error) d.append(el("p", "bad", s.error));
  if (Object.keys(s.metadata).length) { d.append(el("h4", "", "Metadata")); d.append(pre(s.metadata)); }
  if (s.runType === "llm") { d.append(el("h4", "", "Conversation")); d.append(chat(s)); return; }
  d.append(el("h4", "", "Inputs")); d.append(pre(s.inputs)); d.append(el("h4", "", "Outputs")); d.append(pre(s.outputs));
}
$("go").onclick = loadList;
for (const id of ["tag", "case"]) $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") loadList(); });
loadList();
</script></body></html>"""


def makeHandler(path: Path):
    class Handler(BaseHTTPRequestHandler):
        def sendJson(self, value, status: int = 200):
            body = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # pylint: disable=invalid-name
            url = urlparse(self.path)
            if url.path == "/":
                body = VIEWER_HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            connection = openDb(path)
            try:
                if url.path == "/api/traces":
                    query = {key: values[0] for key, values in parse_qs(url.query).items()}
                    self.sendJson(listTraces(connection, tag=query.get("tag") or None, case=query.get("case") or None,
                                             errors=bool(query.get("errors")), limit=int(query.get("limit", 200))))
                elif url.path.startswith("/api/trace/"):
                    try:
                        traceId = resolveTraceId(connection, url.path.rsplit("/", 1)[-1])
                    except LookupError as error:
                        self.sendJson({"error": str(error)}, 404)
                        return
                    spans = [{**span, "depth": depth, "summary": summarize(span)}
                             for depth, span in walkTree(traceSpans(connection, traceId))]
                    self.sendJson({"traceId": traceId, "spans": spans})
                else:
                    self.sendJson({"error": "not found"}, 404)
            finally:
                connection.close()

        def log_message(self, *args):  # quiet: one line per request isn't useful here
            pass
    return Handler


def main():
    parser = argparse.ArgumentParser(description="Browse the local trace store (LOCAL_TRACING=true runs).")
    parser.add_argument("--db", type=Path, help="trace file (default: LOCAL_TRACES_DB or evals/traces.sqlite)")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="newest traces")
    listing.add_argument("--tag")
    listing.add_argument("--case")
    listing.add_argument("--name")
    listing.add_argument("--errors", action="store_true")
    listing.add_argument("--limit", type=int, default=30)
    showing = commands.add_parser("show", help="one trace as a tree")
    showing.add_argument("trace_id")
    showing.add_argument("--full", action="store_true", help="add each step's inputs and outputs, and every Claude call as a chat")
    showing.add_argument("--system", action="store_true", help="with --full, print system prompts and long text in full")
    serving = commands.add_parser("serve", help="web viewer on 127.0.0.1")
    serving.add_argument("--port", type=int, default=8765)
    pruning = commands.add_parser("prune", help="delete old traces")
    pruning.add_argument("--older-than", required=True, help="e.g. 14d, 12h")
    args = parser.parse_args()
    path = args.db or dbPath()

    if args.command == "serve":
        openDb(path).close()
        server = ThreadingHTTPServer(("127.0.0.1", args.port), makeHandler(path))
        print(f"Traces from {path}\nOpen http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    if args.command == "prune":
        if not path.exists():
            sys.exit(f"No traces at {path}.")
        print(f"Deleted {prune(path, parseAge(args.older_than))} traces.")
        return

    connection = openDb(path)
    try:
        if args.command == "list":
            printList(listTraces(connection, args.tag, args.case, args.name, args.errors, args.limit))
        else:
            try:
                traceId = resolveTraceId(connection, args.trace_id)
            except LookupError as error:
                sys.exit(str(error))
            print(f"trace {traceId}")
            printTrace(traceSpans(connection, traceId), args.full, args.system)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
