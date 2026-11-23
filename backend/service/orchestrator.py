# TODO: so many imports can we like not...

# from agents.pipeline.orchestrator import runPipeline 
# from schema.orchestrator import OrchestrationResult
from collections.abc import Callable
from dataclasses import dataclass, field

from supabase import Client

from agents.pipeline.hooks import OrchestrationHooks
from agents.pipeline.orchestrator import runPipeline
from agents.pipeline.results import OrchestrationResult
from agents.rewrite.optimizer import Answer
from agents.validate.validator import ValidationResult
from repository.client import get_supabase
from repository.context import create_contexts
from repository.llm_call import create_llm_call
from repository.orchestration import create_orchestration, update_orchestration, update_orchestration_status
from repository.prompts import create_prompt, get_user_input_prompt
from repository.optimized_prompts import create_optimized_prompt

from repository.storage import context_file_exists
from repository.validation import create_validation
from schema.context import ContextCreate, ContextInsert
from schema.optimized_prompts import OptimizedPromptInsert
from schema.orchestration import OrchestrationInsert, OrchestrationUpdate
from schema.prompts import PromptInsert
from service.audit import save_audit
from service.structure_response import structure_response
from util.decorators import ignore_db_errors

from agents.audit.auditor import AuditResult
from agents.llm.calls import LLMCall, runApiKey
from agents.rewrite.optimizer import OptimizationResult
from schema.validation import ValidationInsert


@dataclass
class RunOrchestrator(OrchestrationHooks):
    user_id: str 
    prompt: str
    target: str
    context: list[ContextCreate] = field(default_factory=list)
    answers: list[Answer] = field(default_factory=list)
    # false runs only the free local cleanup; true runs the Optimizer and Validator too
    llm: bool = False
    # optional: called with each new stage (ex. to tell the user over a websocket)
    on_stage: Callable[[str], None] | None = None
    # the user's Anthropic key for this run's Optimizer and Validator requests
    api_key: str | None = None
    prompt_id: int | None = None
    db: Client = field(default_factory=get_supabase, init=False)
    run_id: int | None = field(default=None, init=False)
    status: str = field(default="pending", init=False)
    last_optimized_prompt_id: int | None = field(default=None, init=False)
    last_rejected_validation_id: int | None = field(default=None, init=False)
    final_optimized_prompt_id: int | None = field(default=None, init=False)
    db_error: bool = field(default=False, init=False)

    # before we can run the pipeline, we save anything necessary beforehand and then we can continue (and actually run it!)
    def execute(self) -> OrchestrationResult:
        if self.prompt_id:
            self.loadPrompt()
        else:
            # for our context, we make sure that it is legit context and not fake!
            # TODO: make this into another function perhaps
            # TODO: PART 2, change the exception bc it's generic right now
            for i in self.context:
                # checking to make sure that the file is actually the user's file
                curr = i.file_link
                folder = curr.split("/")

                # since files should be in the "user_id/id.ext" format
                if len(folder) != 2:
                    raise Exception("this is not a valid file link")

                # check to make sure the file is theirs
                # we check [-2] in the case that people upload a file like "attacker/../victim/whatever.ext"
                # in this case the .. collapses and supabase gets "victim/whatever.ext" that is bad security!!
                if folder[-2] != self.user_id:
                    raise Exception("this is not your file")

                # checking to make sure the file actually exists
                if not context_file_exists(db=get_supabase(),path=curr):
                    raise Exception("this file doesn't even exist!")

        self.saveRun()

        keyToken = runApiKey.set(self.api_key)
        try:
            result = runPipeline(self.prompt, self.target, hook=self, answers=self.answers, llm=self.llm)
            if not result.wasOptimized:
                result.finalPrompt = self.prompt
            for answer in self.answers:
                result.finalPrompt = result.finalPrompt.replace(f"{answer.question.strip()} {answer.answer.strip()}", answer.answer.strip())
            return result
        except Exception as e:
            self.saveFailure(e)
            raise RuntimeError(f"Orchestration error: {str(e)}") from e
        finally:
            # the key only applies to this run
            runApiKey.reset(keyToken)

    # saves the prompt, context, and creates the run. this is in another function to add error handling
    @ignore_db_errors
    def saveRun(self):
        # unless the user asked questions and we start a new run, we have to save the prompt
        if not self.prompt_id:
            promptFormatted : PromptInsert = PromptInsert(user_id=self.user_id, txt_prompt=self.prompt, target=self.target)
            savedPrompt = create_prompt(self.db, promptFormatted)
            self.prompt_id = savedPrompt[0]["prompt_id"]

            # inserting context in the db
            context_formatted = []
            savedContext = None
            if self.context:
                for i in self.context:
                    context_formatted.append(ContextInsert(**i.model_dump(exclude={"in_context_storage"}), in_context_storage=True, user_id=self.user_id, prompt_id=self.prompt_id))
                savedContext = create_contexts(self.db, context_formatted)

        savedRun = create_orchestration(self.db, OrchestrationInsert(user_id=self.user_id, prompt_id=self.prompt_id))
        self.run_id = savedRun[0]["run_id"]

    # saves error that occurs WHEN IN THE EXECUTE()
    # in separate function so we can add error handling to it
    @ignore_db_errors
    def saveFailure(self, e: Exception):
        update_orchestration(self.db, self.run_id, OrchestrationUpdate(
            status="failed",
            error_stage=self.status if self.status != "pending" else "other",
            error_message=str(e)))

    # allows something else (ex. orchestrator, agent) to update what stage they're currently at
    # this is done bc the other functions here (saveAudit, etc), don't necessarily mean they went
    # to the next stage. it is only the function that calls the agent in orchestrator that does it
    def updateStage(self, status: str):
        self.status = status
        self.saveStage(status)
        if self.on_stage:
            self.on_stage(status)

    @ignore_db_errors
    def saveStage(self, status: str):
        update_orchestration_status(self.db, self.run_id, status)

    # calls repository to save an audit
    @ignore_db_errors
    def saveAudit(self, audit: AuditResult):
        save_audit(self.db, self.user_id, self.run_id, audit)

    # calls repository to save an optimization
    @ignore_db_errors
    def saveOptimization(self, optimization: OptimizationResult):
        optimizationFormatted : OptimizedPromptInsert = structure_response(optimization, self.user_id, run_id=self.run_id, feedback_validation_id=self.last_rejected_validation_id)
        savedOptimization = create_optimized_prompt(self.db, optimizationFormatted)
        self.last_optimized_prompt_id = savedOptimization[0]["optimized_prompt_id"]

    # calls repository to save a validation
    @ignore_db_errors
    def saveValidation(self, validation: ValidationResult):
        validationFormated : ValidationInsert = structure_response(validation, self.user_id, optimized_prompt_id=self.last_optimized_prompt_id)
        savedValidation = create_validation(self.db, validationFormated)

        if validation.passed:
            self.final_optimized_prompt_id = self.last_optimized_prompt_id
        else:
            self.last_rejected_validation_id = savedValidation[0]["validation_id"]

    # saves one api request an agent made (optimizer turns and validator calls, failed ones too)
    @ignore_db_errors
    def saveLLMCall(self, call: LLMCall):
        create_llm_call(self.db, structure_response(call, self.user_id, run_id=self.run_id))

    # orchestrator is done with it's job and we can update it with any necessary information
    @ignore_db_errors
    def finishJob(self, result: OrchestrationResult):
        orchestrationFormated : OrchestrationUpdate = structure_response(result, self.user_id, final_optimized_prompt_id=self.final_optimized_prompt_id)
        # an agent's api call failed and the original prompt was returned, so the run is still done
        # but we keep which stage failed and why (the stage is still the one that was running)
        if result.error:
            orchestrationFormated.error_stage = self.status
            orchestrationFormated.error_message = result.error
        update_orchestration(self.db, self.run_id, orchestrationFormated)

    # if a user asks questions and we have to start a new run, then this function allows us to get the prompt
    def loadPrompt(self):
        prompt = get_user_input_prompt(self.db, self.prompt_id)
        if not prompt or prompt["user_id"] != self.user_id:
            raise Exception("this is not your prompt")
        self.prompt = prompt["txt_prompt"]
        self.target = prompt["target"]
