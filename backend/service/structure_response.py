## helpar to structure the response into a proper insert and stuff (bc sometimes it has more stuff...)
from agents.audit.auditor import AuditResult
from agents.llm.calls import LLMCall
from agents.rewrite.optimizer import OptimizationResult
from agents.pipeline.results import OrchestrationResult
from agents.validate.validator import ValidationResult
from schema.audit import AuditInsert
from schema.llm_call import LlmCallInsert
from schema.optimized_prompts import OptimizedPromptInsert
from schema.orchestration import OrchestrationUpdate
from schema.validation import ValidationInsert


def structure_response(result, user_id: str, run_id=None, optimized_prompt_id=None, feedback_validation_id=None, final_optimized_prompt_id=None, llm_call_id=None):
    if isinstance(result, AuditResult):
        return AuditInsert(user_id=user_id, run_id=run_id, token_count=result.token_count, estimated_cost=result.estimatedCost, severity=result.severity)
    
    if isinstance(result, OptimizationResult):
        return OptimizedPromptInsert(
            user_id=user_id,
            run_id=run_id,
            llm_call_id=llm_call_id,
            feedback_validation_id=feedback_validation_id,
            txt_prompt=result.optimizedPrompt,
            tokens=result.optimizedTokens,
            tokens_saved=result.tokensSaved,
            percent_saved=result.percentSaved,
            unchanged=result.optimizedPrompt == result.originalPrompt,
            changes=result.changes,
            preserved_constraints=result.preservedConstraints)
    
    if isinstance(result, ValidationResult):
        return ValidationInsert(user_id=user_id, optimized_prompt_id=optimized_prompt_id, llm_call_id=llm_call_id,
                                score=result.qualityScore, passed=result.passed,
                                reasoning=result.reasoning, react_trace=result.reactTrace)

    # input_tokens counts cache reads and writes too (also saved on their own); cost already prices them at their own rates
    if isinstance(result, LLMCall):
        return LlmCallInsert(user_id=user_id, run_id=run_id, agent=result.agent, model=result.model,
                             input_tokens=result.inputTokens, output_tokens=result.outputTokens,
                             cache_read_tokens=result.cacheReadTokens, cache_write_tokens=result.cacheWriteTokens,
                             cost=result.cost, latency_ms=result.latencyMs,
                             succeeded=result.succeeded, error_message=result.error)
    
    if isinstance(result, OrchestrationResult):
        return OrchestrationUpdate(status="done", final_optimized_prompt_id=final_optimized_prompt_id, optimizer_skipped=result.optimizerSkipped)

    
    raise TypeError(f"{type(result).__name__} is not a value type to structure...")