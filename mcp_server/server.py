"""
Token Watching as an MCP server: the pipeline's audit, free cleanup, token counting and "Make it clearer" as tools
any MCP client can call (Claude Desktop, Claude Code, VS Code / GitHub Copilot, Cursor).

Runs over stdio on the user's machine, with ANTHROPIC_API_KEY from the repo's .env or the client's env. Only
clarify_prompt and Claude token counts call the API; everything else is local and free.

Run it: python -m mcp_server (setup for each client: mcp_server/README.md)
"""
import logging
import os
import sys
from pathlib import Path
from typing import Annotated, Literal

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from dotenv import load_dotenv  # noqa: E402

#Before the agents are imported: their clients read ANTHROPIC_API_KEY at import, and LANGSMITH_* turns on tracing.
#A key already in the environment (set in the client's MCP config) wins over .env
load_dotenv(REPO / ".env")

import anyio  # noqa: E402
from anyio import from_thread  # noqa: E402
from mcp.server.mcpserver import Context, MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from agents.audit.auditor import AuditResult, auditPrompt, estimateCost  # noqa: E402
from agents.pipeline.hooks import CallCollector  # noqa: E402
from agents.rewrite.optimizer import conversationFromAnswers  # noqa: E402
from agents.pipeline.orchestrator import runPipeline  # noqa: E402
from agents.pipeline.results import OrchestrationResult  # noqa: E402
from agents.analysis.prompt_types import combineProfiles, detectPromptTypes  # noqa: E402
from agents.llm.tokens import DEFAULT_TARGET, countTokensWithSource  # noqa: E402
from agents.observability import otel as otel_tracing  # noqa: E402
from agents.observability.tracing import traceContext  # noqa: E402
from agents.analysis.vagueness import VaguenessReport, findVagueness  # noqa: E402

#stdout carries the protocol over stdio, so nothing else may write to it
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
logger = logging.getLogger(__name__)

#Longer than any prompt typed into a chat box, short enough that a stray paste can't start a huge paid run
MAX_PROMPT_CHARS = 50_000
#The tags runs from here get in LangSmith or the local trace store (agents/observability/tracing.py)
TRACE_TAGS = ["mcp"]

INSTRUCTIONS = """\
Token Watching measures what a prompt costs and makes it shorter or clearer without changing what it asks for.
- count_tokens: tokens and cost of any text, as ChatGPT or Claude would count it.
- audit_prompt: what wastes tokens in a prompt (filler, politeness, wordy phrases, repeats) and what's vague. Free.
- clean_prompt: the free cleanup. Cuts filler with local edits that can't change the request. No LLM call.
- clarify_prompt: an AI rewrite for a clearer prompt, checked to still ask for the same thing. Makes paid Claude
  calls, so offer it rather than calling it unasked. If it returns questions, ask the user and call again with answers.
Show the user the final prompt; don't send it on their behalf."""

mcp = MCPServer("token-watching", title="Token Watching", instructions=INSTRUCTIONS)

Target = Annotated[Literal["chatgpt", "claude"],
                   Field(description="The LLM the prompt is for, whose tokenizer and price are used")]
PromptText = Annotated[str, Field(min_length=1, max_length=MAX_PROMPT_CHARS, description="The prompt, as written")]

LOCAL_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)


class TokenCount(BaseModel):
    """A text's token count for the target LLM, and its input cost."""

    tokens: int
    estimatedCostUsd: float = Field(description="Input cost to send the text, at config/prices.yaml's rate")
    exact: bool = Field(description="False when a Claude count is a local estimate (no API key, or the call failed)")


class Finding(BaseModel):
    """One thing the audit's rule checks found."""

    kind: str
    message: str
    cuttable: bool = Field(description="True when it names words a rewrite can cut; False for a style note")
    tokens: int = Field(description="About how many tokens cutting it saves (0 when there's no estimate)")


class Vagueness(BaseModel):
    """How vague the prompt is, with questions that would pin it down."""

    level: str = Field(description='"clear", "somewhat vague" or "vague"')
    questions: list[str] = Field(description="Clarifying questions to ask the user")


class Audit(BaseModel):
    """What wastes tokens in the prompt, and how vague it is."""

    tokens: int
    estimatedCostUsd: float
    severity: str
    removableTokens: int = Field(description="About how many tokens the cuttable findings could save")
    findings: list[Finding]
    promptTypes: list[str]
    vagueness: Vagueness


class Cleanup(BaseModel):
    """The prompt after the free cleanup, and what it saved."""

    finalPrompt: str
    changed: bool
    tokensSaved: int = Field(description="Tokens cut from the prompt itself; the answer to it may be longer or shorter")
    percentSaved: float
    changes: list[str]
    canOptimizeFurther: bool = Field(description="True when clarify_prompt could do more for this prompt")
    optimizerSkipped: str | None = Field(default=None, description="Why the AI pass wasn't (or wouldn't be) used")


class Clarified(Cleanup):
    """The prompt after the AI pass (or the free cleanup, if no rewrite passed the checks)."""

    needsClarification: bool = Field(description="True when the user should answer questions first")
    questions: list[str]
    reply: str = Field(default="", description="What the AI says to the user about this round, when answers were sent")
    error: str | None = Field(default=None, description="Set when an API call failed and the free result was kept")
    llmCalls: int
    costUsd: float | None = Field(description="What this run's Claude calls cost; None for a model with no price")


class ClarifyingAnswer(BaseModel):
    """The user's answer to a question an earlier clarify_prompt call returned."""

    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(max_length=2000)


def toVagueness(report: VaguenessReport) -> Vagueness:
    return Vagueness(level=report.level, questions=report.questions)


def toAudit(audit: AuditResult, promptTypes: list[str], vagueness: VaguenessReport) -> Audit:
    return Audit(
        tokens=audit.token_count,
        estimatedCostUsd=audit.estimatedCost,
        severity=audit.severity,
        removableTokens=audit.removableTokens,
        findings=[Finding(kind=finding.kind, message=finding.message, cuttable=finding.cuttable, tokens=finding.tokens)
                  for finding in audit.findings],
        promptTypes=promptTypes,
        vagueness=toVagueness(vagueness),
    )


#The fields a client needs from a run, not the whole OrchestrationResult, so the reply doesn't fill its context
def toCleanup(result: OrchestrationResult) -> dict:
    return {
        "finalPrompt": result.finalPrompt,
        "changed": result.finalPrompt != result.originalPrompt,
        "tokensSaved": result.tokensSaved,
        "percentSaved": result.percentSaved,
        "changes": result.changes,
        "canOptimizeFurther": result.canOptimizeFurther,
        "optimizerSkipped": result.optimizerSkipped,
    }


@mcp.tool(annotations=LOCAL_ONLY)
def count_tokens(text: Annotated[str, Field(max_length=MAX_PROMPT_CHARS)], target: Target = DEFAULT_TARGET) -> TokenCount:
    """Counts the tokens in a text as the target LLM would, and what sending it as input costs."""
    tokens, exact = countTokensWithSource(text, target)
    return TokenCount(tokens=tokens, estimatedCostUsd=estimateCost(tokens), exact=exact)


@mcp.tool(annotations=LOCAL_ONLY)
def audit_prompt(prompt: PromptText, target: Target = DEFAULT_TARGET) -> Audit:
    """Finds what wastes tokens in a prompt (filler, politeness, wordy phrases, repeated sentences, style) and what's
    vague about it, with clarifying questions. Rule checks only, no LLM call. Changes nothing."""
    promptTypes = detectPromptTypes(prompt)
    profile = combineProfiles(promptTypes)
    audit = auditPrompt(prompt, target, skipChecks=profile.skipChecks)
    return toAudit(audit, promptTypes, findVagueness(prompt))


@mcp.tool(annotations=LOCAL_ONLY)
def clean_prompt(prompt: PromptText, target: Target = DEFAULT_TARGET) -> Cleanup:
    """Returns the prompt with its filler cut (greetings, request wrappers, closing thanks, wordy phrases, repeated
    sentences, a tone, length, wording or format asked twice) by local edits that can't change what it asks for. Free, no LLM call. canOptimizeFurther says whether
    clarify_prompt could do more."""
    with traceContext(tags=TRACE_TAGS):
        result = runPipeline(prompt, target, llm=False)
    return Cleanup(**toCleanup(result))


#Sends each pipeline stage to the client as a progress notification, from the worker thread the pipeline runs in
class ProgressHooks(CallCollector):
    """CallCollector that also reports each pipeline stage as MCP progress."""

    def __init__(self, ctx: Context):
        super().__init__()
        self.ctx = ctx
        self.step = 0

    def updateStage(self, status: str):
        self.step += 1
        try:
            from_thread.run(self.ctx.report_progress, self.step, None, status)
        except Exception:  # pylint: disable=broad-except
            #Progress is a nicety: a client that went away mustn't fail the run
            logger.debug("Couldn't report stage %s", status, exc_info=True)


#Not marked read-only, though it changes nothing: clients may run read-only tools without asking, and this one costs money
@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                                      open_world_hint=True))
async def clarify_prompt(prompt: PromptText, ctx: Context, target: Target = DEFAULT_TARGET,
                         answers: Annotated[list[ClarifyingAnswer],
                                            Field(max_length=10, description="Answers to questions from an earlier "
                                                  "call, sent with the same prompt")] | None = None) -> Clarified:
    """Rewrites the prompt with Claude for a clearer, more direct prompt, then checks the rewrite still asks for the
    same thing (local checks, then a second model). It's for clarity, not to save money: answers to rewritten prompts
    tend to run longer, so it rarely lowers what a conversation costs. Makes paid Claude API calls (usually a fraction
    of a cent), so offer it to the user rather than calling it unasked. If needsClarification is true, ask the user the questions
    and call again with the same prompt and their answers. If nothing passes the checks, the free cleanup is returned."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise ToolError("clarify_prompt needs ANTHROPIC_API_KEY: put it in the repo's .env, or in the env of this "
                        "server's MCP config. The free tools (audit_prompt, clean_prompt) work without it.")
    hooks = ProgressHooks(ctx)
    #The answers guide the rewrite; they're never pasted into the prompt
    conversation = conversationFromAnswers([(item.question, item.answer) for item in answers or []])

    def run() -> OrchestrationResult:
        with traceContext(tags=TRACE_TAGS):
            return runPipeline(prompt, target, hook=hooks, conversation=conversation, llm=True, freeResultShown=True)

    result = await anyio.to_thread.run_sync(run)
    return Clarified(
        **toCleanup(result),
        needsClarification=result.needsClarification,
        questions=result.questions,
        reply=result.reply,
        error=result.error,
        llmCalls=len(hooks.calls),
        costUsd=hooks.totalCost(),
    )


@mcp.prompt(title="Tighten a prompt")
def tighten_this(prompt: str) -> str:
    """Cut the filler from a prompt for free, then offer the AI pass."""
    return ("Run clean_prompt on the prompt below and show me the cleaned version with the tokens saved. If "
            "canOptimizeFurther is true, ask whether I want clarify_prompt to make it clearer (it costs a little).\n\n"
            f"<prompt>\n{prompt}\n</prompt>")


def main():
    #With OTEL_TRACING on, the provider is set up before the first request, so the MCP SDK's "tools/call" span of
    #every call (the first included) is the parent of the pipeline's spans
    if otel_tracing.enabled():
        otel_tracing.setup()
    mcp.run()


if __name__ == "__main__":
    main()
