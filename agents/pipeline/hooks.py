from agents.analysis.vagueness import VaguenessReport
from agents.audit.auditor import AuditResult
from agents.rewrite.optimizer import OptimizationResult
from agents.validate.validator import ValidationResult
from agents.llm.calls import LLMCall
from agents.pipeline.results import OrchestrationResult

class OrchestrationHooks:
    # USE WHEN UPDATING WHERE AN ORCHESTRATION IS CURRENTLY AT (auditing, optimizing, etc)
    def updateStage(self, status: str): pass

    # USE WHEN SAVING THE DATA OF AN ORCHESTRATION RESULT
    def saveAudit(self, result: AuditResult): pass
    def saveOptimization(self, result: OptimizationResult): pass
    def saveValidation(self, result: ValidationResult): pass
    def savePromptTypes(self, promptTypes: list[str]): pass
    def saveVagueness(self, vagueness: VaguenessReport): pass

    # USE WHEN AN AGENT MAKES AN API REQUEST (one per request, failed ones too). a validator call is
    # saved right before the validation it produced, so the backend can link the two
    def saveLLMCall(self, call: LLMCall): pass

    # USE WHEN THE ORCHESTRATOR IS DONE AND REACHED A CONCLUSION
    def finishJob(self, result: OrchestrationResult): pass

    # USE TO SHOW THE FREE RESULT WHILE THE LLM PASS IS STILL RUNNING. returns whether the person was shown it
    # (the pipeline then holds the LLM's rewrite to saving more than it, see runPipeline's freeResultShown)
    def showDraft(self, result: OrchestrationResult) -> bool:  # pylint: disable=unused-argument
        return False

# keeps every API request the agents make, so a run's token use and cost can be reported
# (scripts/run_pipeline.py, the MCP server's clarify_prompt)
class CallCollector(OrchestrationHooks):
    def __init__(self):
        self.calls: list[LLMCall] = []

    def saveLLMCall(self, call: LLMCall):
        self.calls.append(call)

    # USD for every call, failed ones included (they have no cost); None when a call's model has no price
    def totalCost(self) -> float | None:
        if any(call.cost is None and call.succeeded for call in self.calls):
            return None
        return sum(call.cost or 0 for call in self.calls)
