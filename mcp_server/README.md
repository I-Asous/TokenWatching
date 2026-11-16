# Token Watching MCP server

The Token Watching pipeline as tools any [MCP](https://modelcontextprotocol.io) client can call: Claude Desktop,
Claude Code, VS Code (GitHub Copilot agent mode), Cursor and others. Ask "how many tokens is this prompt?" or
"tighten this prompt" in your editor or chat, and the client calls the same Auditor, free cleanup and AI pass the
browser extension uses.

It runs locally over stdio, with your own `ANTHROPIC_API_KEY`. Nothing is saved to the Token Watching backend.

## Tools

| Tool | What it does | Calls Claude |
|---|---|---|
| `count_tokens(text, target)` | Tokens as ChatGPT (`o200k_base`) or Claude counts them, and the input cost at `config/prices.yaml`'s rate. `exact` is false when a Claude count is the local estimate (no key, or the count call failed) | Only for `target="claude"` (the free `count_tokens` endpoint) |
| `audit_prompt(prompt, target)` | The Auditor's findings (filler, politeness, wordy phrases, repeats, style), severity, removable tokens, prompt types, and how vague the prompt is, with clarifying questions. Changes nothing | No* |
| `clean_prompt(prompt, target)` | The free cleanup: local edits that can't change what the prompt asks for. Returns the new prompt, tokens saved, what changed, and `canOptimizeFurther` | No* |
| `clarify_prompt(prompt, target, answers?)` | "Make it clearer": the Optimizer rewrites, local checks and the Validator confirm it still asks for the same thing. Returns the rewrite, the run's Claude calls and their cost. If `needsClarification` is true, answer `questions` and call again with the same prompt and `answers` | **Yes** (paid; usually a fraction of a cent) |

\* Except an exact Claude token count when `target="claude"`.

The three free tools are marked read-only, so clients may run them without asking. `clarify_prompt` isn't, so
clients ask before spending money. It reports each stage (auditing, optimizing, validating) as MCP progress.

There's also a prompt, `tighten_this` (a slash command in clients that show MCP prompts): it runs `clean_prompt`
and offers `clarify_prompt`.

## Setup

From the repo root, once:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m spacy download en_core_web_sm
.venv/bin/python -m nltk.downloader cmudict
```

Put `ANTHROPIC_API_KEY=...` in the repo's `.env` (the server loads it itself), or set it in the client config's
`env`, which wins over `.env`. Without a key, `count_tokens`, `audit_prompt` and `clean_prompt` still work (Claude
counts become estimates), and `clarify_prompt` returns an error that says what's missing.

Below, replace `/path/to/TokenWatching` with the repo's absolute path.

### Claude Code

```bash
claude mcp add token-watching -- /path/to/TokenWatching/.venv/bin/python /path/to/TokenWatching/mcp_server/server.py
```

### Claude Desktop

Settings → Developer → Edit Config (`claude_desktop_config.json`), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "token-watching": {
      "command": "/path/to/TokenWatching/.venv/bin/python",
      "args": ["/path/to/TokenWatching/mcp_server/server.py"]
    }
  }
}
```

### VS Code (GitHub Copilot)

The repo ships [.vscode/mcp.json](../.vscode/mcp.json), so opening the repo in VS Code offers to start the server.
Use it from Copilot Chat in agent mode. For other workspaces, add the same entry to your user `mcp.json`
(Command Palette → "MCP: Open User Configuration") with absolute paths.

### Cursor and other clients

Any stdio MCP client works with the same command and args as Claude Desktop.

## Try it

- "Count the tokens in this prompt for Claude: ..."
- "Audit this prompt for wasted tokens: ..."
- "Clean up this prompt: ..." then "make it clearer"

To poke at the tools without a client, use the MCP Inspector:

```bash
npx @modelcontextprotocol/inspector .venv/bin/python mcp_server/server.py
```

## Notes

- **Logging goes to stderr.** stdout carries the protocol, so nothing in the server may print to it.
- **Tracing:** with LangSmith, local or OpenTelemetry tracing turned on in `.env` (`agents/tracing.py`), runs are traced and tagged `mcp`.
  With `OTEL_TRACING=true`, each call is one trace from the MCP SDK's `tools/call <tool>` span down to every
  pipeline step and Claude call, and a client that sends W3C trace context in `_meta` gets the server's spans in its
  own trace.
- **Limits:** prompts are capped at 50,000 characters (`MAX_PROMPT_CHARS`), and `answers` at 10.
- **Tests:** `pytest tests/test_mcp_server.py` (offline, in-process client); `pytest -m live tests/test_mcp_server.py`
  runs a real `clarify_prompt`.

## Next: a remote server

Copilot Studio and Agentforce only connect to remote MCP servers over HTTPS. The plan is to mount this server's
Streamable HTTP app at `/mcp` on the FastAPI backend, verify OAuth access tokens issued through Clerk, and run each
call through `RunOrchestrator` so it's saved to the user's history like an extension run.
