"""
What a pipeline run returns. Kept apart from orchestrator.py so the hooks (hooks.py) can name it without importing
the orchestrator, which imports the hooks.
"""
from dataclasses import dataclass, field

from agents.audit.auditor import AuditResult
from agents.analysis.prompt_types import DEFAULT_TYPE
from agents.analysis.vagueness import Clarification, VaguenessReport
from agents.validate.validator import ValidationResult

@dataclass
class OrchestrationResult:
    originalPrompt: str
    finalPrompt: str
    wasOptimized: bool
    auditResult: AuditResult
    attempts: list[ValidationResult] = field(default_factory=list)
    tokensSaved: int = 0
    percentSaved: float = 0.0
    changes: list[str] = field(default_factory=list)
    #How vague the original is, with clarifying questions for the extension to ask. The Optimizer never
    #fills these gaps itself, since any guess changes the request
    vagueness: VaguenessReport = field(default_factory=VaguenessReport)
    #Every type the prompt was detected as, strictest first (prompt_types.py). Their combined profile
    #decided which audit checks ran, and the type rules the Optimizer and the Validator work from
    promptTypes: list[str] = field(default_factory=lambda: [DEFAULT_TYPE])
    #Set when an Optimizer or Validator API call failed and no LLM rewrite was used because of it
    #(the original or the local rewrite was returned), so a fallback from an outage can be told apart
    #from "no rewrite passed"
    error: str | None = None
    #Set when the Optimizer chose to ask instead of rewriting (ask_user): the questions to show the person.
    #Their replies come back in the next runPipeline call's conversation, with the same prompt
    needsClarification: bool = False
    questions: list[str] = field(default_factory=list)
    #The same questions laid out for the extension (vagueness.clarificationsFor), one per question in the same order:
    #where each sits in the prompt as a blank, and the answers it can offer to tap
    clarifications: list[Clarification] = field(default_factory=list)
    #What the Optimizer says to the person in the chat about this prompt. Empty outside a conversation
    reply: str = ""
    #Set on a run made without the LLM (runPipeline's llm=False) when the full pipeline would call the Optimizer
    #for this prompt, so the extension can offer "Optimize further". False whenever there's nothing more to do
    canOptimizeFurther: bool = False
    #Why the Optimizer wasn't called (one of orchestrator's SKIP_ constants), or None when it was called, when the
    #person's conversation sent the prompt to it, or when llm=False stopped the run first (canOptimizeFurther says whether
    #it would have been). scripts/eval_gate.py uses it to measure what the gate's skips (GATE_SKIPS) leave behind
    optimizerSkipped: str | None = None
