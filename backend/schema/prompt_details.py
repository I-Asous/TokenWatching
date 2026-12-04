from schema.audit import Audit
from schema.audit_issue import AuditIssue
from schema.clarifying_question import ClarifyingQuestion
from schema.context import Context
from schema.llm_call import LlmCall
from schema.optimized_prompts import OptimizedPrompt
from schema.orchestration import Orchestration
from schema.prompts import Prompt
from schema.vagueness import Vagueness
from schema.vagueness_signal import VaguenessSignal
from schema.validation import Validation

# RESPONSE FOR {prompt_id}/details
# it needs all this extra stuff because... these details include more entities...
# ex. the schema for audit doesn't include its details
# also lets us put this all in one place for prompt details...

class AuditDetails(Audit):
    issues: list[AuditIssue]

class AttemptDetails(OptimizedPrompt):
    is_final: bool
    validation: Validation | None

class VaguenessDetails(Vagueness):
    signals: list[VaguenessSignal]

class RunDetails(Orchestration):
    questions: list[ClarifyingQuestion]
    audit: AuditDetails | None
    attempts: list[AttemptDetails]
    llm_calls: list[LlmCall]
    vagueness: VaguenessDetails | None

class PromptDetails(Prompt):
    prompt_types: list[str]
    context: list[Context]
    runs: list[RunDetails]
