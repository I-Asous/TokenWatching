# TODO: so many imports can we like not...

# from agents.pipeline.orchestrator import runPipeline 
# from schema.orchestrator import OrchestrationResult
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from supabase import Client

from agents.pipeline.hooks import OrchestrationHooks
from agents.pipeline.orchestrator import runPipeline
from agents.pipeline.results import OrchestrationResult
from agents.rewrite.optimizer import ChatMessage
from agents.validate.validator import ValidationResult
from repository.clarifying_question import answer_question, create_questions, get_run_questions
from repository.client import get_supabase
from repository.context import create_contexts
from repository.llm_call import create_llm_call
from repository.orchestration import create_orchestration, get_prompt_orchestrations, update_orchestration, update_orchestration_status
from repository.prompts import create_prompt, get_user_input_prompt
from repository.optimized_prompts import create_optimized_prompt

from repository.storage import context_file_exists
from repository.validation import create_validation
from schema.clarifying_question import ClarifyingQuestionInsert
from schema.context import ContextCreate, ContextInsert
from schema.optimized_prompts import OptimizedPromptInsert
from schema.orchestration import OrchestrationInsert, OrchestrationUpdate
from schema.prompts import PromptInsert
from service.audit import save_audit
from service.structure_response import structure_response

from agents.audit.auditor import AuditResult
from agents.llm.calls import LLMCall, runApiKey
from agents.rewrite.optimizer import OptimizationResult
from schema.validation import ValidationInsert

# longest attachment name passed on to the pipeline (it goes in the Optimizer's message)
MAX_ATTACHMENT_NAME = 255

logger = logging.getLogger(__name__)

@dataclass
class RunOrchestrator(OrchestrationHooks):
    user_id: str
    prompt: str
    target: str
    context: list[ContextCreate] = field(default_factory=list)
    # the chat about this prompt so far; it guides the rewrite and is never pasted into the prompt
    conversation: list[ChatMessage] = field(default_factory=list)
    # false runs only the free local cleanup; true runs the Optimizer and Validator too
    llm: bool = False
    # USD per 1,000 tokens the person set for this target, or None to use config/prices.yaml
    input_token_rate: float | None = None
    # optional: called with each new stage (ex. to tell the user over a websocket)
    on_stage: Callable[[str], None] | None = None
    # optional: called with the free result while the LLM pass still runs (ex. the websocket's "draft" message)
    on_draft: Callable[[OrchestrationResult], None] | None = None
    # true: the run's history (audit, drafts, verdicts, llm calls, final status) is kept in memory and only written
    # by flush(), which the routes call after the person has their result, so they never wait on the database for
    # it. the prompt and run rows are still written first, since the reply carries prompt_id. false: each row is
    # written as it happens, as before
    defer_saves: bool = False
    # the user's Anthropic key for this run's Optimizer and Validator requests
    api_key: str | None = None
    prompt_id: int | None = None
    db: Client = field(default_factory=get_supabase, init=False)
    run_id: int | None = field(default=None, init=False)
    status: str = field(default="pending", init=False)
    last_optimized_prompt_id: int | None = field(default=None, init=False)
    last_rejected_validation_id: int | None = field(default=None, init=False)
    final_optimized_prompt_id: int | None = field(default=None, init=False)
    # the validator call made since the last saved optimization, so the validation saved next links to it
    last_validator_call_id: int | None = field(default=None, init=False)
    # rows this run couldn't save (see trySave)
    failed_saves: int = field(default=0, init=False)
    # with defer_saves, the saves waiting for flush(), in the order they happened
    pending: list[Callable[[], None]] = field(default_factory=list, init=False)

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
        self.later(lambda: self.trySave("answers", self.saveAnswers))

        keyToken = runApiKey.set(self.api_key)
        try:
            # the pipeline decides whether the person has seen the free result: only when showDraft reached them
            result = runPipeline(self.prompt, self.target, hook=self, conversation=self.conversation, llm=self.llm,
                                 inputTokenRate=self.input_token_rate, attachments=self.attachmentNames())
            if not result.wasOptimized:
                result.finalPrompt = self.prompt
            return result
        except Exception as e:
            # what happened before the failure is saved first, then the failure itself
            self.flush()
            # a failed save here would hide the error that ended the run, so it's only logged
            self.trySave("failed run", lambda: update_orchestration(self.db, self.run_id, OrchestrationUpdate(
                status="failed",
                error_stage=self.status if self.status != "pending" else "other",
                error_message=str(e))))
            raise RuntimeError(f"Orchestration error: {str(e)}") from e
        finally:
            # the key only applies to this run
            runApiKey.reset(keyToken)

    # the names the pipeline is told about: the uploaded name the extension sent, or the stored file's name
    def attachmentNames(self) -> list[str]:
        names = []
        for item in self.context:
            name = (item.metadata or {}).get("name")
            if not isinstance(name, str) or not name.strip():
                name = item.file_link.rsplit("/", 1)[-1]
            names.append(name.strip()[:MAX_ATTACHMENT_NAME])
        return names

    # saves the prompt, context, and creates the run. if this fails the run still goes on (the person still gets
    # their prompt back), but with no run row there's nothing for the rest of the history to hang off, so
    # trySave skips every save after it instead of waiting on a database that's down
    def saveRun(self):
        try:
            # unless the user asked questions and we start a new run, we have to save the prompt
            if not self.prompt_id:
                promptFormatted : PromptInsert = PromptInsert(user_id=self.user_id, txt_prompt=self.prompt, target=self.target)
                savedPrompt = create_prompt(self.db, promptFormatted)
                self.prompt_id = savedPrompt[0]["prompt_id"]

                # inserting context in the db
                if self.context:
                    context_formatted = [ContextInsert(**i.model_dump(exclude={"in_context_storage"}), in_context_storage=True,
                                                       user_id=self.user_id, prompt_id=self.prompt_id)
                                         for i in self.context]
                    create_contexts(self.db, context_formatted)

            last = self.conversation[-1] if self.conversation else None
            reply = last.content.strip() if last and last.role == "user" and last.content.strip() else None
            savedRun = create_orchestration(self.db, OrchestrationInsert(user_id=self.user_id, prompt_id=self.prompt_id, reply=reply))
            self.run_id = savedRun[0]["run_id"]
        except Exception:  # pylint: disable=broad-except
            self.failed_saves += 1
            logger.exception("couldn't save the run for prompt %s", self.prompt_id)

    # saves one row of the run's history. the history is a record, not the result: a save that fails (the
    # database is down, a row doesn't fit the schema) is logged and counted, and the run goes on, so the person
    # still gets their prompt back. before this, a failed llm_call insert after a rewrite passed failed the whole run
    # each save's time is logged at debug level, to see how much of the person's wait is the database
    def trySave(self, what: str, save: Callable[[], list[dict] | None]) -> list[dict] | None:
        # the run's row was never saved (see saveRun), so nothing after it can be linked to it
        if self.run_id is None:
            return None
        started = time.monotonic()
        try:
            return save()
        except Exception:  # pylint: disable=broad-except
            self.failed_saves += 1
            logger.exception("couldn't save the %s for run %s", what, self.run_id)
            return None
        finally:
            logger.debug("saving the %s for run %s took %d ms", what, self.run_id,
                         round((time.monotonic() - started) * 1000))

    # runs a save now, or with defer_saves keeps it for flush(). saves run in the order they happened either way,
    # so each validation still links to the draft and the validator call saved just before it
    def later(self, save: Callable[[], None]):
        if self.defer_saves:
            self.pending.append(save)
        else:
            save()

    # writes the saves defer_saves kept, in order. never raises: the person already has their result, and a save
    # that fails is logged and counted like any other (trySave)
    def flush(self):
        while self.pending:
            save = self.pending.pop(0)
            try:
                save()
            except Exception:  # pylint: disable=broad-except
                self.failed_saves += 1
                logger.exception("couldn't save part of the history for run %s", self.run_id)

    # allows something else (ex. orchestrator, agent) to update what stage they're currently at
    # this is done bc the other functions here (saveAudit, etc), don't necessarily mean they went
    # to the next stage. it is only the function that calls the agent in orchestrator that does it
    def updateStage(self, status: str):
        self.status = status
        # the person hears about the stage first, so they never wait on the database for it. on_stage raising
        # (they closed the socket) still stops the run, so a cancelled run doesn't keep spending their API key
        if self.on_stage:
            self.on_stage(status)
        # with defer_saves, a status row would only be written after the run is over, when finishJob writes the
        # final one anyway; the stage reached is still kept in self.status, for a failure's error_stage
        if not self.defer_saves:
            self.trySave(f"{status} status", lambda: update_orchestration_status(self.db, self.run_id, status))

    # shows the person the free result while the LLM pass runs, if there's someone to show it to
    def showDraft(self, result: OrchestrationResult) -> bool:
        if not self.on_draft:
            return False
        self.on_draft(result)
        return True

    # calls repository to save an audit
    def saveAudit(self, audit: AuditResult):
        self.later(lambda: self.trySave("audit", lambda: save_audit(self.db, self.user_id, self.run_id, audit)))

    # calls repository to save an optimization
    def saveOptimization(self, optimization: OptimizationResult):
        self.later(lambda: self.writeOptimization(optimization))

    def writeOptimization(self, optimization: OptimizationResult):
        def save():
            optimizationFormatted : OptimizedPromptInsert = structure_response(optimization, self.user_id, run_id=self.run_id, feedback_validation_id=self.last_rejected_validation_id)
            return create_optimized_prompt(self.db, optimizationFormatted)
        savedOptimization = self.trySave("optimization", save)
        # the validation saved next links to this row, so if it wasn't saved that links to nothing,
        # not to the draft saved before it
        self.last_optimized_prompt_id = savedOptimization[0]["optimized_prompt_id"] if savedOptimization else None
        # every validation comes after its optimization is saved, so a validator call from before this one
        # (a reply that couldn't be parsed, say) never gets linked to a validation it didn't make
        self.last_validator_call_id = None

    # calls repository to save a validation
    def saveValidation(self, validation: ValidationResult):
        self.later(lambda: self.writeValidation(validation))

    def writeValidation(self, validation: ValidationResult):
        # a filler-only or lock-check validation has no validator call, so this stays None for those
        def save():
            validationFormated : ValidationInsert = structure_response(validation, self.user_id, optimized_prompt_id=self.last_optimized_prompt_id,
                                                                       llm_call_id=self.last_validator_call_id)
            return create_validation(self.db, validationFormated)
        savedValidation = self.trySave("validation", save)
        self.last_validator_call_id = None

        if validation.passed:
            self.final_optimized_prompt_id = self.last_optimized_prompt_id
        else:
            self.last_rejected_validation_id = savedValidation[0]["validation_id"] if savedValidation else None

    # saves one api request an agent made (optimizer turns and validator calls, failed ones too)
    def saveLLMCall(self, call: LLMCall):
        self.later(lambda: self.writeLLMCall(call))

    def writeLLMCall(self, call: LLMCall):
        savedCall = self.trySave(f"{call.agent} call",
                                 lambda: create_llm_call(self.db, structure_response(call, self.user_id, run_id=self.run_id)))
        # the validation saved next is this call's verdict. a failed call raises before any validation is saved
        if call.agent == "validator" and call.succeeded and savedCall:
            self.last_validator_call_id = savedCall[0]["call_id"]

    # orchestrator is done with it's job and we can update it with any necessary information
    def finishJob(self, result: OrchestrationResult):
        # the stage the run ended in, as it was now: with defer_saves the save runs later
        stage = self.status
        self.later(lambda: self.writeFinishedJob(result, stage))
        if result.needsClarification:
            self.later(lambda: self.trySave("questions", lambda: self.saveQuestions(result.questions)))

    def saveQuestions(self, questions: list[str]):
        rows = [ClarifyingQuestionInsert(user_id=self.user_id, run_id=self.run_id, question=q.strip())
                for q in questions if q.strip()]
        if rows:
            create_questions(self.db, rows)

    def saveAnswers(self):
        if len(self.conversation) < 2:
            return
        asked, reply = self.conversation[-2], self.conversation[-1]
        if reply.role != "user" or not reply.content.strip() or not asked.questions:
            return
        wanted = {q.strip().lower() for q in asked.questions}
        runIds = [run["run_id"] for run in get_prompt_orchestrations(self.db, self.prompt_id)]
        for row in get_run_questions(self.db, runIds):
            if row["answer"] is None and row["question"].strip().lower() in wanted:
                answer_question(self.db, row["question_id"], reply.content.strip())

    def writeFinishedJob(self, result: OrchestrationResult, stage: str):
        def save():
            orchestrationFormated : OrchestrationUpdate = structure_response(result, self.user_id, final_optimized_prompt_id=self.final_optimized_prompt_id)
            # an agent's api call failed and the original prompt was returned, so the run is still done
            # but we keep which stage failed and why (the stage is still the one that was running)
            if result.error:
                orchestrationFormated.error_stage = stage
                orchestrationFormated.error_message = result.error
            return update_orchestration(self.db, self.run_id, orchestrationFormated)
        if self.failed_saves:
            logger.warning("run %s finished with %s rows of its history unsaved", self.run_id, self.failed_saves)
        self.trySave("finished run", save)

    # if a user asks questions and we have to start a new run, then this function allows us to get the prompt
    def loadPrompt(self):
        prompt = get_user_input_prompt(self.db, self.prompt_id)
        if not prompt or prompt["user_id"] != self.user_id:
            raise Exception("this is not your prompt")
        self.prompt = prompt["txt_prompt"]
        self.target = prompt["target"]
