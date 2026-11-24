"""
The Overseer's tools as an MCP server, for the people improving the Validator, not for end users: an MCP client such
as Claude Code drives the Overseer (scripts/overseer/oversee.py) with them, deciding what to look at and what to try next.

Every tool here is free: none calls the Claude API. local_judges and trace_disagreements run local models
(sentence-transformers, from requirements-embed.txt), which load in seconds and download once. The paid step,
re-judging pairs with the Validator, stays in scripts/overseer/oversee.py, with its call and dollar caps.

Run it: python mcp_server/overseer.py
Add it to Claude Code: claude mcp add overseer -- /path/to/TokenWatching/.venv/bin/python \
                       /path/to/TokenWatching/mcp_server/overseer.py
"""
import logging
import sys
from pathlib import Path
from typing import Annotated, Literal

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import anyio  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402
from pydantic import Field  # noqa: E402

from scripts.overseer import tools as overseer_tools  # noqa: E402
from scripts.overseer.tools import ToolInputError  # noqa: E402

#stdout carries the protocol over stdio, so nothing else may write to it
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

INSTRUCTIONS = """\
Tools for teaching the Validator (the agent that checks a rewrite still asks for the same thing) from its mistakes.
None calls the Claude API.
- list_mistakes: the Validator's wrong verdicts on labeled pairs, grouped by mutation (missed losses) or category
  (false rejects). Start here.
- inspect_pair: everything saved about one pair: prompts, label, the Validator's reason, the Opus judge's findings,
  the local judges' scores, and the lessons it's shown. Use it to see why the Validator was wrong.
- generate_pairs: more labeled pairs for a group that's too small to trust a lesson on. Writes them to a file the
  next scripts/overseer/oversee.py run judges (about $0.0002 a pair), so say how many before making many.
- query_traces / trace_disagreements: real Validator verdicts, and the ones a local judge disagrees with. A
  likelyFalseReject is strong evidence; a possibleMissedLoss is only worth an inspect.
- list_optimizer_mistakes / inspect_optimizer_mistake: the Optimizer's rewrites an eval's judge says lost meaning,
  grouped by why, with what the current code stops (handled) and what's still open. An open group that recurs across
  runs is what to write an Optimizer lesson for (config/optimizer-lessons.jsonl).
The loop itself (paid, capped) is: python scripts/overseer/oversee.py --dry-run, then without --dry-run."""

mcp = MCPServer("overseer", title="Token Watching Overseer", instructions=INSTRUCTIONS)

READS_FILES = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)
#Loads a model from the Hugging Face cache, downloading it the first time
RUNS_LOCAL_MODEL = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=True)
WRITES_PAIRS = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                               open_world_hint=False)

Split = Annotated[Literal["train", "held-out", "all"],
                  Field(description="Which pairs: train (lessons are learned from these), held-out (lessons are "
                                    "checked on these), or all")]
Kind = Annotated[Literal["missed-loss", "false-reject"] | None,
                 Field(description="missed-loss: a bad rewrite the Validator passed; false-reject: a good one it "
                                   "failed")]
Limit = Annotated[int, Field(ge=1, le=overseer_tools.MAX_LIMIT)]
Mutation = Literal["good", "drop-constraint", "drop-detail", "flip-negation", "change-number", "make-required",
                   "add-requirement"]
Judge = Literal["embed", "nli"]


def toolCall(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ToolInputError as error:
        raise ToolError(str(error)) from error


@mcp.tool(annotations=READS_FILES)
def list_mistakes(split: Split = "train", kind: Kind = None,
                  group: Annotated[str | None, Field(description="One group, e.g. drop-detail or duplicates")] = None,
                  limit: Annotated[Limit, Field(description="Most pair ids listed per group")] = 20) -> dict:
    """The Validator's wrong verdicts on the labeled pairs, grouped as the Overseer learns from them, biggest first.
    Verdicts are the ones under the active lessons where an oversee.py run cached them; staleVerdicts counts pairs
    still on their saved verdict from before the lessons."""
    return toolCall(overseer_tools.listMistakes, split, kind, group, limit)


@mcp.tool(annotations=READS_FILES)
def inspect_pair(pair_id: Annotated[str, Field(description="A pair id from list_mistakes, e.g. "
                                                           "add-requirement:filler-jammy-egg")]) -> dict:
    """Everything saved about one labeled pair: both prompts, the label, the Validator's verdict and reason (saved,
    and as it stands with the lessons), the Opus judge's lost and added items, the lock check's problems, the local
    judges' saved scores, and the lessons the Validator is shown for it."""
    return toolCall(overseer_tools.inspectPair, pair_id)


@mcp.tool(annotations=WRITES_PAIRS)
def generate_pairs(kind: Annotated[Mutation, Field(description="A mutation that makes a known-bad rewrite, or good "
                                                              "for a known-good one")],
                   n: Annotated[int, Field(ge=1, le=overseer_tools.MAX_LIMIT, description="How many to make")] = 10,
                   seed: Annotated[int, Field(description="Another seed gives other cases first")] = 0,
                   write: Annotated[bool, Field(description="False to preview without saving")] = True) -> dict:
    """Makes new labeled pairs from the eval cases, locally, for a mistake group too small to learn from. They're
    saved to evals/results/overseer-pairs.jsonl with no Validator verdict; the next scripts/overseer/oversee.py run judges
    them (about $0.0002 each). casesWithNothingNew counts cases the mutation had no new rewrite for."""
    return toolCall(overseer_tools.generatePairs, kind, n, seed, write)


@mcp.tool(annotations=READS_FILES)
def query_traces(contains: Annotated[str | None, Field(description="Text either prompt contains")] = None,
                 failed_only: Annotated[bool, Field(description="Only rewrites the Validator rejected")] = False,
                 since_days: Annotated[float | None, Field(gt=0, description="Only the last N days")] = None,
                 tag: Annotated[str | None, Field(description="Only runs with this tag, e.g. mcp")] = None,
                 limit: Limit = 20) -> dict:
    """Real Validator verdicts from the local trace store (runs made with LOCAL_TRACING=true), newest first. Open a
    whole run with: python scripts/traces.py show TRACE_ID."""
    return toolCall(overseer_tools.queryTraces, contains, failed_only, since_days, tag, limit)


@mcp.tool(annotations=RUNS_LOCAL_MODEL)
async def local_judges(pair_id: Annotated[str | None, Field(description="A labeled pair's id")] = None,
                       original: Annotated[str | None, Field(description="Or an original prompt...")] = None,
                       rewrite: Annotated[str | None, Field(description="...and its rewrite")] = None,
                       judges: Annotated[list[Judge], Field(min_length=1)] = None,
                       fresh: Annotated[bool, Field(description="Run the model even when a saved verdict "
                                                                "exists")] = False) -> dict:
    """The local embedding and NLI judges' verdicts on a pair, saved ones first. They aren't ground truth: NLI
    catches 98% of bad rewrites but also fails 40% of good ones, so an NLI pass is strong evidence a rewrite is fine
    and an NLI fail is weak evidence it isn't."""
    chosen = tuple(judges or overseer_tools.JUDGES)
    return await anyio.to_thread.run_sync(
        lambda: toolCall(overseer_tools.localJudges, pair_id, original, rewrite, chosen, fresh))


@mcp.tool(annotations=RUNS_LOCAL_MODEL)
async def trace_disagreements(limit: Annotated[int, Field(ge=1, le=50, description="How many of the newest real "
                                                                                    "verdicts to check")] = 20,
                              judge: Judge = "nli") -> dict:
    """Real Validator verdicts a local judge disagrees with: the likely Validator mistakes in real traffic, with no
    labels and no API call. likelyFalseReject (the judge passed what the Validator failed) comes first and is strong;
    possibleMissedLoss is only a lead to inspect."""
    return await anyio.to_thread.run_sync(lambda: toolCall(overseer_tools.traceDisagreements, limit, judge))


OptimizerCluster = Annotated[Literal["pasted-edited", "injection-reworded", "framing-dropped", "added", "dropped",
                                     "changed"] | None,
                             Field(description="One cluster: why the rewrite lost meaning")]


@mcp.tool(annotations=READS_FILES)
def list_optimizer_mistakes(label: Annotated[str, Field(description="An eval run in evals/results, e.g. m0-baseline "
                                                                    "(scripts/eval_baseline.py --judge N)")] = "m0-baseline",
                            cluster: OptimizerCluster = None,
                            open_only: Annotated[bool, Field(description="Leave out the groups the current code "
                                                                         "already stops")] = False,
                            limit: Annotated[Limit, Field(description="Most case ids listed per group")] = 20) -> dict:
    """The Optimizer's rewrites that an eval's judge says lost meaning, grouped by why (pasted text edited, an
    injection reworded, framing dropped, something added, dropped or changed), biggest open group first. handled
    groups are ones the current locks or injection check would stop; open ones are what lessons are for."""
    return toolCall(overseer_tools.listOptimizerMistakes, label, cluster, limit, open_only)


@mcp.tool(annotations=READS_FILES)
def inspect_optimizer_mistake(case_id: Annotated[str, Field(description="A case id from list_optimizer_mistakes")],
                              label: Annotated[str, Field(description="The eval run it's from")] = "m0-baseline") -> dict:
    """Everything saved about one judged rewrite: both prompts, the judge's lost and added items, the Validator's
    reasons, and what the current code makes of it (local check problems, pasted spans, prompt types, the lessons
    the Optimizer would be shown)."""
    return toolCall(overseer_tools.inspectOptimizerMistake, label, case_id)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
