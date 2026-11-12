import json
import os
import logging
from dataclasses import dataclass, field, replace
 
from anthropic import APIError

from agents.auditor import (auditPrompt, runRuleCheck, AuditResult, MIN_REMOVABLE_TOKENS, MIN_REMOVABLE_SHARE,
                            MIN_REMOVABLE_FOR_SHARE)
from agents.optimizer import (optimizePrompt, findRewriteProblems, rewriteResult, OptimizationResult,
                              RejectedAttempt, Answer, Rewrite)
from agents.validator import validatePrompt, ValidationResult, ValidatorReplyError
from agents.locks import extractLocks, shorten
from agents.local_rewrite import localRewrite, isFillerOnlyEdit
from agents.intent import detectIntent, describeIntent
from agents.vagueness import findVagueness, findOptionalMarkers, VaguenessReport
from agents.style import describeStyle
from agents.prompt_types import detectPromptTypes, combineProfiles, DEFAULT_TYPE
from agents.tokens import countTokens, DEFAULT_TARGET

from agents.hooks.orchestrator import OrchestrationHooks
from agents.tracing import traceable, withoutInputs, addMetadata

logger = logging.getLogger(__name__)

#The Optimizer fixes local-check failures, too small a saving and Validator rejections inside its own tool
#loop (SubmissionValidator, up to optimizer.MAX_VALIDATIONS), so a real run makes one attempt. A retry here
#only happens when the Optimizer returns a rewrite it didn't validate; each costs up to MAX_TOOL_TURNS
#Optimizer calls plus a Validator call while the user waits
MAX_OPTIMIZATION_ATTEMPTS = 2
#Lock kinds listed for the Optimizer up front. Code, URLs and steps are left out: the system prompt
#already says to copy them exactly, and repeating a long code block would cost more than it saves
PRESERVE_LOCK_KINDS = ("constraint", "number")
#Listed shortened, as a pointer into the prompt: the Optimizer copies them from there, so repeating them in full isn't needed
VERBATIM_LOCK_KINDS = ("pasted", "quoted")
#A prompt shorter than this rarely has MIN_TOKENS_SAVED to cut, so it isn't worth an Optimizer call. Tune on real runs
MIN_TOKENS_FOR_OPTIMIZER = 15
#A clean-looking prompt at or above this many tokens still gets the Optimizer's own judgment (it reads the
#whole prompt to rewrite it anyway, so this costs nothing extra over the free rule checks), since the rule
#checks can miss subtle waste a long prompt has room for (merged duplicate instructions, padded framing)
#that short prompts don't. Below it, a prompt the rule checks pass is trusted as clean. Replaces the
#Auditor's own LLM-review call (removed 11/4/2026, see auditor.py), which answered the same question with
#a second model call before the Optimizer ever saw the prompt. Lower than that call's old 150-token gate:
#evals/prompts.jsonl's "long-system" case (102 tokens, several differently-worded "always be polite"
#sentences) has nothing a rule check catches but is long enough to be worth the Optimizer's own look. Tune on real runs
MIN_TOKENS_TO_LET_OPTIMIZER_LOOK = 100
#A rewrite must save at least this many tokens and this share of the prompt to be worth a Validator call or a retry.
#The share stays low because a long code block with a polite wrapper can save many tokens but few percent. Tune on real runs
MIN_TOKENS_SAVED = 5
MIN_PERCENT_SAVED = 2.0
#Most clarifying questions answered across every round for one prompt. ask_user is offered only below it,
#so the Optimizer can ask again when answers leave a gap but can't keep the person in a loop. Tune on real runs
MAX_ANSWERED_QUESTIONS = 4
#A submission that only deleted words the rewrite still says (edits.deletionsAreCovered: no negation, number,
#question or qualifier among them) passes without a Validator call, like a filler-only edit. Set False to send
#those to the Validator too, if an eval finds one it should have caught
SKIP_REVIEW_FOR_COVERED_DELETIONS = True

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
    #decided which audit checks ran, the Optimizer's type rules and the Validator's pass score
    promptTypes: list[str] = field(default_factory=lambda: [DEFAULT_TYPE])
    #Set when an Optimizer or Validator API call failed and no LLM rewrite was used because of it
    #(the original or the local rewrite was returned), so a fallback from an outage can be told apart
    #from "no rewrite passed"
    error: str | None = None
    #Set when the Optimizer chose to ask instead of rewriting (ask_user): the questions to show the person.
    #Their answers come back in the next runPipeline call, with the same prompt
    needsClarification: bool = False
    questions: list[str] = field(default_factory=list)
    #Set on a run made without the LLM (runPipeline's llm=False) when the full pipeline would call the Optimizer
    #for this prompt, so the extension can offer "Optimize further". False whenever there's nothing more to do
    canOptimizeFurther: bool = False

#What one Optimizer attempt, inside runPipeline's retry loop, decided to do next. Internal to runPipeline;
#not part of the pipeline's public result
@dataclass
class AttemptOutcome:
    #Set to return this result at once: the Optimizer's own submit_rewrite loop already validated the
    #rewrite (true for every real run, since it always validates what it submits before returning), or it
    #chose ask_user or use_local_rewrite. None means the attempt settled nothing on its own
    result: OrchestrationResult | None = None
    #True to let the loop call the Optimizer again (a rewrite the safety-net checks below rejected).
    #False stops the loop: no savings, or an API failure (recorded on runPipeline's own error variable,
    #not here, since every caller of tryOptimizationAttempt already has that variable in scope)
    retry: bool = False

"""
* @brief Lists what a rewrite of this prompt must keep, for the Optimizer's message.
* @post
* 1. Each task the prompt asks for (intent.py) comes first, as "task: ..." lines.
* 2. Then every constraint and number lock (locks.py), as "rule: ..." and "number: ..." lines, and any
*    pasted material or quoted text, shortened, as lines saying to copy it word for word: editing it does the
*    task instead of leaving it to the model.
* 3. Then every optional request ("Maybe add tests."), as "optional: ..." lines, so the "maybe"
*    isn't cut as filler.
* 4. Then what the answer should be like (style.py), one line per family: "tone: professional / polished
*    (asked 2 times, once is enough); not casual". A requirement asked in several sentences is one line,
*    so the Optimizer can say it once instead of keeping every repeat.
* 5. These are the same things the local checks reject a rewrite for, so the Optimizer sees
*    them before its first attempt instead of only after a rejection.
"""
def buildMustPreserve(prompt: str) -> list[str]:
    items = describeIntent(detectIntent(prompt))
    for lock in extractLocks(prompt):
        if lock.kind in PRESERVE_LOCK_KINDS:
            items.append(f"{'rule' if lock.kind == 'constraint' else lock.kind}: {lock.text}")
        elif lock.kind in VERBATIM_LOCK_KINDS:
            items.append(f'{lock.kind} text (copy it word for word, don\'t edit it): "{shorten(lock.text)}"')
    items += [f"optional (keep it optional): {sentence}" for sentence in findOptionalMarkers(prompt)]
    items += describeStyle(prompt)
    return items

"""
* @brief The pass recorded for a rewrite that only made local edits (isFillerOnlyEdit): deleted politeness, filler
* or a repeated sentence, or shortened a wordy phrase.
* @post
* 1. Nothing the prompt asks for was removed or reworded, so no Validator call is made.
* 2. It's saved like any other validation, so the run's history shows why the Validator wasn't called.
"""
def fillerOnlyValidation(prompt: str, rewrite: str) -> ValidationResult:
    return ValidationResult(
        originalPrompt=prompt,
        optimizedPrompt=rewrite,
        qualityScore=10,
        passed=True,
        reasoning="Only politeness, filler, repeated sentences and wordy phrases were cut, nothing was reworded.",
        reactTrace="Deletion-only edit checked locally, Validator not called.",
    )

#The pass recorded for a submission that only deleted words the rewrite still says (edits.deletionsAreCovered)
def coveredDeletionValidation(prompt: str, rewrite: str) -> ValidationResult:
    return ValidationResult(
        originalPrompt=prompt,
        optimizedPrompt=rewrite,
        qualityScore=10,
        passed=True,
        reasoning="Only deleted words the rewrite still says elsewhere, with no negation, number or qualifier among them.",
        reactTrace="Covered deletions checked locally, Validator not called.",
    )

"""
* @brief Adds the person's answers to clarifying questions to their prompt.
* @post
* 1. Without answers the prompt is returned as is.
* 2. Each answer goes on its own line after its question ("Who is it for? Beginners"), so the
*    prompt still reads well if it's sent like this, when no rewrite passes.
* 3. This is the text the Auditor, the Optimizer and the Validator work on.
"""
def clarifyPrompt(prompt: str, answers: list[Answer]) -> str:
    if not answers:
        return prompt
    lines = "\n".join(f"{answer.question.strip()} {answer.answer.strip()}" for answer in answers)
    return f"{prompt.rstrip()}\n\n{lines}"

"""
* @brief The text the local checks compare a rewrite of a clarified prompt against.
* @post
* 1. Without answers it's the prompt itself.
* 2. Otherwise it's the prompt with each answer on its own line, without the questions: the local
*    checks would read "Who is it for?" as a question the rewrite has to keep asking.
* 3. Numbers, rules and tasks in the answers are kept, so a rewrite may state them and must not drop them.
"""
def referencePrompt(prompt: str, answers: list[Answer]) -> str:
    if not answers:
        return prompt
    return prompt.rstrip() + "\n\n" + "\n".join(answer.answer.strip() for answer in answers)

"""
* @brief Adds the person's answers to a local rewrite of their own prompt.
* @post
* 1. The local rewrite is made from the prompt alone, since closing thanks are only deleted at the end
*    of a prompt, and the answers would come after them.
* 2. The answers are added after it as in clarifyPrompt, and its savings are counted against the
*    clarified prompt, the text it replaces.
"""
def withAnswers(localResult: OptimizationResult, clarified: str, answers: list[Answer],
                target: str) -> OptimizationResult:
    optimizedPrompt = clarifyPrompt(localResult.optimizedPrompt, answers)
    originalTokens = countTokens(clarified, target)
    optimizedTokens = countTokens(optimizedPrompt, target)
    tokensSaved = max(originalTokens - optimizedTokens, 0)
    return replace(localResult, originalPrompt=clarified, optimizedPrompt=optimizedPrompt,
                   originalTokens=originalTokens, optimizedTokens=optimizedTokens, tokensSaved=tokensSaved,
                   percentSaved=round(tokensSaved / originalTokens * 100, 2) if originalTokens else 0.0)

#Whether the local checks can read the prompt. They only parse English (intent.py), so for any other language a
#rewrite's tasks and options go unchecked and the Optimizer isn't called. Without the spaCy model it counts as English
def isEnglish(prompt: str) -> bool:
    intent = detectIntent(prompt)
    return intent is None or intent.isEnglish

#A rewrite saves enough to be worth a Validator call, a retry or offering it to the Optimizer
def savesEnough(optimizationResult: OptimizationResult) -> bool:
    return optimizationResult.tokensSaved >= MIN_TOKENS_SAVED and optimizationResult.percentSaved >= MIN_PERCENT_SAVED

#A local rewrite saves enough to stand in for the Optimizer, or to be offered to it as use_local_rewrite. It's free,
#so it isn't held to MIN_TOKENS_SAVED (a floor that pays for LLM calls) but to the Auditor's filler bar. One that
#saves less (a lone "Please") is still used when the Optimizer won't run, and as the fallback when it does
def localSavesEnough(localResult: OptimizationResult) -> bool:
    return (localResult.tokensSaved >= MIN_REMOVABLE_TOKENS
            or (localResult.tokensSaved >= MIN_REMOVABLE_FOR_SHARE
                and localResult.percentSaved >= MIN_REMOVABLE_SHARE * 100))

"""
* @brief Validates the Optimizer's submissions during its tool loop (passed to optimizePrompt as validate).
* @post
* 1. Each draft is saved through the hooks as an optimization, then its validation, in that order, so the
*    backend links every verdict to the rewrite it judged, the same as a validated attempt outside the loop.
* 2. A filler-only edit passes without a Validator call (fillerOnlyValidation), and so does one whose edits only
*    deleted words the rewrite still says (rewrite.coveredDeletions, while SKIP_REVIEW_FOR_COVERED_DELETIONS).
*    Anything else goes to the Validator with the prompt type's pass score and rules.
* 3. Every validation is added to attempts; a failed one also to rejectedAttempts, a passed one to accepted
*    (by rewrite text), so the orchestrator uses that verdict instead of validating the rewrite again.
* 4. A failed Validator call (or an unusable reply, ValidatorReplyError) sets apiFailed and is raised, so the
*    run's error says the Validator failed.
"""
class SubmissionValidator:
    def __init__(self, clarified: str, target: str, passScore: int, typeRules: str, hook: OrchestrationHooks,
                 attempts: list[ValidationResult], rejectedAttempts: list[RejectedAttempt]):
        self.clarified = clarified
        self.target = target
        self.passScore = passScore
        self.typeRules = typeRules
        self.hook = hook
        self.attempts = attempts
        self.rejectedAttempts = rejectedAttempts
        self.accepted: dict[str, ValidationResult] = {}
        self.apiFailed = False

    @traceable(name="validateSubmission")
    def __call__(self, rewrite: Rewrite) -> ValidationResult:
        draft = rewriteResult(self.clarified, rewrite, self.target)
        self.hook.saveOptimization(draft)
        self.hook.updateStage("validating")
        if isFillerOnlyEdit(self.clarified, draft.optimizedPrompt):
            validation = fillerOnlyValidation(self.clarified, draft.optimizedPrompt)
        elif rewrite.coveredDeletions and SKIP_REVIEW_FOR_COVERED_DELETIONS:
            validation = coveredDeletionValidation(self.clarified, draft.optimizedPrompt)
        else:
            try:
                validation = validatePrompt(self.clarified, draft.optimizedPrompt,
                                            passScore=self.passScore, typeRules=self.typeRules,
                                            onCall=self.hook.saveLLMCall)
            except (APIError, ValidatorReplyError):
                self.apiFailed = True
                raise
        self.hook.saveValidation(validation)
        self.attempts.append(validation)
        if validation.passed:
            self.accepted[draft.optimizedPrompt] = validation
        else:
            self.rejectedAttempts.append(RejectedAttempt(draft.optimizedPrompt, validation.reasoning))
        self.hook.updateStage("optimizing")
        return validation

#The result when no rewrite is used: the prompt as the person wrote it, with their answers if they gave any
def unchangedResult(prompt: str, finalPrompt: str, auditResult: AuditResult, vagueness: VaguenessReport,
                    promptTypes: list[str], attempts: list[ValidationResult] = None,
                    error: str | None = None) -> OrchestrationResult:
    return OrchestrationResult(
        originalPrompt=prompt,
        finalPrompt=finalPrompt,
        wasOptimized=False,
        auditResult=auditResult,
        attempts=attempts or [],
        vagueness=vagueness,
        promptTypes=promptTypes,
        error=error,
    )

#The result for a rewrite that passed, from the Optimizer or the local rewrite
def acceptedResult(prompt: str, optimizationResult: OptimizationResult, auditResult: AuditResult,
                   attempts: list[ValidationResult], vagueness: VaguenessReport,
                   promptTypes: list[str], error: str | None = None) -> OrchestrationResult:
    return OrchestrationResult(
        originalPrompt=prompt,
        finalPrompt=optimizationResult.optimizedPrompt,
        wasOptimized=True,
        auditResult=auditResult,
        attempts=attempts,
        tokensSaved=optimizationResult.tokensSaved,
        percentSaved=optimizationResult.percentSaved,
        changes=optimizationResult.changes,
        vagueness=vagueness,
        promptTypes=promptTypes,
        error=error,
    )

#Records a local rewrite's pass (no Validator call) and returns it as the accepted result
def acceptLocal(prompt: str, clarified: str, localResult: OptimizationResult, auditResult: AuditResult,
                attempts: list[ValidationResult], vagueness: VaguenessReport, promptTypes: list[str],
                hook: OrchestrationHooks, error: str | None = None) -> OrchestrationResult:
    localValidation = fillerOnlyValidation(clarified, localResult.optimizedPrompt)
    hook.saveValidation(localValidation)
    return acceptedResult(prompt, localResult, auditResult, attempts + [localValidation], vagueness, promptTypes, error)

"""
* @brief Runs the full Auditor -> Optimizer -> Validator pipeline on a
* single prompt then retrying the Optimizer with the rejected rewrite and the
* Validator's reason if a rewrite fails validation, and falling back to the original
* prompt if no rewrite passes within the retry budget.

* Token counts and savings are measured with the tokenizer of the target
* LLM the user is prompting ("chatgpt" or "claude").

* @post
* 0. The prompt's types are detected first (prompt_types.py) and their profiles combined, strictest
*    setting winning. The profile is passed on: skipChecks to the Auditor, optimizerRules to the
*    Optimizer and the Validator (so both work from the same rules), passScore to the Validator.
*    A type with optimize=False skips optimization.
* 0b. If the person answered clarifying questions (answers, from an earlier ask_user or the vagueness
*    report), the answers are added to the prompt (clarifyPrompt) and the whole pipeline runs on that.
*    The local checks compare rewrites against the prompt plus the answers alone (referencePrompt).
* 1. The Auditor runs first.
* 1b. If the local edits (local_rewrite.py: politeness and filler, word-for-word repeated sentences,
*    wordy phrases) leave nothing for the rule checks to flag and save enough by the Auditor's filler bar
*    (localSavesEnough: MIN_REMOVABLE_TOKENS, or MIN_REMOVABLE_FOR_SHARE at MIN_REMOVABLE_SHARE of the
*    prompt), that rewrite is returned with no Optimizer or Validator call (not with answers, which need
*    the Optimizer). This is tried even when the Auditor found no issues, since it's free.
*    Where 1c or 1d would return the prompt unchanged, any local rewrite is returned instead, however little
*    it saves, so "Please explain DNS. Thanks" loses its "Please" and "Thanks" with no LLM call.
* 1c. Otherwise, if the Auditor found no issues and the prompt is under MIN_TOKENS_TO_LET_OPTIMIZER_LOOK
*    tokens, the original prompt is returned unchanged with no LLM call: a clean, short prompt is trusted
*    as clean. At or above that length, the Optimizer gets a look anyway even with no issues, since the
*    rule checks can miss subtle waste a long prompt has room for (merged duplicate instructions, padded
*    framing) -- it already has to read the whole prompt to rewrite it, so this costs nothing beyond a
*    normal Optimizer call, and it can mark the prompt unchanged itself if there's truly nothing to cut.
*    With answers, the Optimizer always runs regardless of length, since working them in is what was asked for.
* 1d. A prompt under MIN_TOKENS_FOR_OPTIMIZER tokens is returned unchanged with no Optimizer call
*    (unless it has answers). So is a prompt that isn't English, answers or not (isEnglish): the local
*    checks can't read it, so nothing would catch a rewrite that dropped a task or an option.
* 1e. With llm=False, the run stops where the Optimizer would be called: the local rewrite from 1b is
*    returned if there is one, otherwise the prompt unchanged, with canOptimizeFurther set. No API call is
*    made at all, so the person gets an answer at once and can ask for the full pass, which runs again with llm=True.
* 2. the Optimizer produces a rewrite using the Auditor's
*    issues, the type's rules and the list of what this prompt must keep (buildMustPreserve),
*    plus, on retries, every earlier rewrite the Validator rejected along with its reason.
*    It submits through a tool and revises after any refusal (see optimizer.py), and only
*    returns a rewrite that passes the local checks below.
* 2b. The Optimizer may instead choose one of two other tools:
*    - use_local_rewrite, offered when the local edits save enough but leave other
*      issues. That rewrite is accepted with no Validator call. A local rewrite that saves less isn't
*      offered, but is still the fallback when no LLM rewrite passes.
*    - ask_user, offered when the vagueness report has questions and fewer than MAX_ANSWERED_QUESTIONS
*      have been answered. No rewrite is made: the result has needsClarification set and the
*      Optimizer's questions, for the extension to ask.
* 3. In the one real call site (service/orchestrator.py), the Optimizer always validates what it submits
*    itself (submit_rewrite runs findRewriteProblems and, unless the edit is filler-only, the Validator,
*    before ever returning -- see optimizer.py's findSubmissionProblems), so a returned "rewrite" action
*    is always already in submissionValidator.accepted and the loop below returns it at once. The
*    findRewriteProblems / Validator check still run again here as a safety net for a caller that
*    validates submissions some other way: if anything is broken, the attempt fails without a Validator
*    call and those reasons are passed back to the Optimizer; otherwise the Validator checks the rewrite
*    against the original prompt, with the type's rules and pass score, unless the rewrite only deleted
*    politeness and filler (isFillerOnlyEdit), which passes without a Validator call.
* 4. If it passes, that rewrite becomes the final prompt and the loop
*    stops immediately NO wasted extra calls.
* 5. If it fails, the Optimizer is retried (up to
*    MAX_OPTIMIZATION_ATTEMPTS total attempts) with each rejected
*    rewrite and the Validator's reasoning fed back in, so each retry
*    sees exactly what it wrote and what that broke instead of
*    repeating the same mistake.
* 6. If a rewrite saves under MIN_TOKENS_SAVED tokens or MIN_PERCENT_SAVED of the prompt, the
*    loop stops without validating or retrying it. With answers, any rewrite that changed the
*    prompt and isn't longer goes on, since it works the answers in.
* 7. If no attempt passes, the local rewrite offered in 2b is returned if there is one, otherwise the
*    original prompt (with the answers, if any) unchanged. A rewrite the Validator rejected is never sent,
*    even if it would have saved tokens. The same goes for a failed Optimizer or Validator API call
*    (including a timeout): the loop stops, the error is recorded on the result's
*    error field, and it is never fed back to the Optimizer (it says nothing about the rewrite).
* 8. The original's vagueness report (vagueness.py) is attached to every result, including when
*    optimization is skipped, so the extension can ask its clarifying questions.
* 9. An OrchestrationResult capturing every attempt, the audit findings,
*    the final token/cost savings (if any), and the Optimizer's list of
*    changes for the accepted rewrite is returned.
"""
@traceable(name="runPipeline", process_inputs=withoutInputs("hook"))
def runPipeline(prompt: str, target: str = DEFAULT_TARGET, hook: OrchestrationHooks | None = None,
                answers: list[Answer] | None = None, llm: bool = True) -> OrchestrationResult:

    # we do this so if we want to run it without hooks, we can!
    hook = hook or OrchestrationHooks()
    #With LangSmith tracing on (dev and evals only, see agents/tracing.py), the backend's run_id links the trace to
    #its orchestration row in the DB
    addMetadata(target=target, llm=llm, dbRunId=getattr(hook, "run_id", None))

    answers = [answer for answer in answers or [] if answer.answer.strip()]
    clarified = clarifyPrompt(prompt, answers)
    reference = referencePrompt(prompt, answers)

    promptTypes = detectPromptTypes(clarified)
    profile = combineProfiles(promptTypes)
    addMetadata(promptTypes=promptTypes)

    hook.updateStage("auditing")
    auditResult = auditPrompt(clarified, target, skipChecks=profile.skipChecks)
    hook.saveAudit(auditResult)

    #Read from the answers too, so a gap they filled isn't suggested as a question again
    vagueness = findVagueness(reference)

    if not profile.optimize:
        orchestrationResult = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes)
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    #The local edits (politeness and filler, repeated sentences, wordy phrases) are free and can't change the request.
    #They're tried even when the audit found nothing, so a lone "Please" or a word-for-word repeat too short for the
    #audit's checks is still cut. With answers, the Optimizer's own bar applies, since the Optimizer is always called then
    localResult = localRewrite(prompt, target, profile.skipChecks, requireClean=False)
    if localResult and answers:
        localResult = withAnswers(localResult, clarified, answers, target)
        if not savesEnough(localResult):
            localResult = None
    #Offered to the Optimizer as use_local_rewrite only when it saves enough, so a lone "Please" cut doesn't
    #talk it out of looking for more
    offeredLocal = localResult if localResult and (answers or localSavesEnough(localResult)) else None

    #A long prompt gets the Optimizer's own look even with no rule-flagged issues (see MIN_TOKENS_TO_LET_OPTIMIZER_LOOK).
    #Both length gates use the local count they were tuned on, so a Claude prompt (counted ~1.48x higher) isn't sent
    #to the Optimizer at a shorter length than the same ChatGPT prompt
    givesOptimizerAChance = auditResult.issues or auditResult.localTokenCount >= MIN_TOKENS_TO_LET_OPTIMIZER_LOOK
    optimizerRuns = ((answers or givesOptimizerAChance and auditResult.localTokenCount >= MIN_TOKENS_FOR_OPTIMIZER)
                     and isEnglish(prompt))

    #The local rewrite is the whole rewrite, with no Optimizer or Validator call, when the Optimizer won't run, or when
    #it saves enough and leaves nothing for the rule checks to flag. One that leaves other issues is offered to the
    #Optimizer, and is the fallback if no LLM rewrite passes
    if localResult and not answers and (not optimizerRuns or offeredLocal and not runRuleCheck(
            localResult.optimizedPrompt, profile.skipChecks)):
        hook.updateStage("optimizing")
        hook.saveOptimization(localResult)
        orchestrationResult = acceptLocal(prompt, clarified, localResult, auditResult, [], vagueness, promptTypes, hook)
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    if not optimizerRuns:
        orchestrationResult = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes)
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    #Without the LLM - free result is the answer and the Optimizer pass is offered instead of run
    if not llm:
        if localResult:
            hook.updateStage("optimizing")
            hook.saveOptimization(localResult)
            orchestrationResult = acceptLocal(prompt, clarified, localResult, auditResult, [], vagueness,
                                              promptTypes, hook)
        else:
            orchestrationResult = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes)
        orchestrationResult.canOptimizeFurther = True
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    attempts: list[ValidationResult] = []
    rejectedAttempts: list[RejectedAttempt] = []
    mustPreserve = buildMustPreserve(reference)
    maxQuestions = max(MAX_ANSWERED_QUESTIONS - len(answers), 0)
    error = None
    submissionValidator = SubmissionValidator(clarified, target, profile.passScore, profile.optimizerRules, hook,
                                              attempts, rejectedAttempts)

    """
    * @brief Runs one Optimizer call and judges what it returned. Closes over runPipeline's locals (and
    * mutates its error, attempts and rejectedAttempts) instead of taking them as parameters, since it has
    * no purpose outside the loop below.
    * @post
    * 1. outcome.result is set, and the loop below returns it at once, when the Optimizer's own
    *    submit_rewrite already validated this rewrite (submissionValidator.accepted -- true for every
    *    real run, since the orchestrator always passes a validate that runs before submit_rewrite can
    *    return), or it chose ask_user or use_local_rewrite.
    * 2. outcome.retry is True only to call the Optimizer again: a rewrite the safety-net checks below
    *    reject (see runPipeline's docstring, point 3, for why a real run doesn't reach them), or one the
    *    Validator rejected outside the Optimizer's own loop.
    * 3. Otherwise outcome is empty, meaning stop: no savings (or, with answers, nothing worked in), or an
    *    API failure, recorded on the enclosing error variable since AttemptOutcome has nowhere to put it.
    """
    def tryOptimizationAttempt() -> AttemptOutcome:
        nonlocal error
        try:
            optimizationResult = optimizePrompt(clarified, auditResult.issues, target,
                                                rejectedAttempts=list(rejectedAttempts),
                                                mustPreserve=mustPreserve,
                                                typeRules=profile.optimizerRules,
                                                localResult=offeredLocal,
                                                questions=vagueness.questions,
                                                maxQuestions=maxQuestions,
                                                answers=answers,
                                                checkAgainst=reference if answers else None,
                                                #Same bar as savesEnough below; with answers only a longer rewrite is refused
                                                minTokensSaved=0 if answers else MIN_TOKENS_SAVED,
                                                minPercentSaved=0.0 if answers else MIN_PERCENT_SAVED,
                                                validate=submissionValidator,
                                                onCall=hook.saveLLMCall)
        except (APIError, ValidatorReplyError) as apiError:
            agent = "Validator" if submissionValidator.apiFailed else "Optimizer"
            error = f"{agent} call failed: {apiError}"
            logger.warning("%s, returning the original prompt", error)
            return AttemptOutcome()

        #Validated during the Optimizer's loop: the draft and its verdict are already saved and in attempts
        if (optimizationResult.action == "rewrite"
                and optimizationResult.optimizedPrompt in submissionValidator.accepted):
            return AttemptOutcome(acceptedResult(prompt, optimizationResult, auditResult, attempts, vagueness,
                                                 promptTypes))
        hook.saveOptimization(optimizationResult)

        #The Optimizer chose to ask: nothing is rewritten until the person answers
        if optimizationResult.action == "ask_user":
            result = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes, attempts)
            result.needsClarification = True
            result.questions = optimizationResult.questions
            return AttemptOutcome(result)

        #The Optimizer chose the local rewrite, which only deleted politeness and filler: no Validator call
        if optimizationResult.action == "local":
            return AttemptOutcome(acceptLocal(prompt, clarified, optimizationResult, auditResult, attempts,
                                              vagueness, promptTypes, hook))

        #A rewrite that saves little or nothing (unchanged or longer) isn't worth a Validator call or a retry.
        #With answers, saving isn't the point: any rewrite that works them in without growing goes on
        if answers:
            if (optimizationResult.optimizedPrompt == clarified
                    or optimizationResult.optimizedTokens > optimizationResult.originalTokens):
                return AttemptOutcome()
        elif not savesEnough(optimizationResult):
            return AttemptOutcome()

        hook.updateStage("validating")
        #Free local check first: a rewrite that drops a code block, URL, rule, step, number, task or option
        #is REJECTED without paying for a Validator call then exact reasons go back to the Optimizer.
        #The Optimizer already runs this exact check, against this same reference text, before it submits
        #(optimizer.py's findSubmissionProblems), so this never finds anything for a real run; it's a
        #safety net for a caller that validates submissions some other way
        brokenLocks = findRewriteProblems(reference, optimizationResult.optimizedPrompt)
        if brokenLocks:
            reason = "Dropped or changed required parts: " + "; ".join(brokenLocks)

            brokenLockValidation = ValidationResult(
                originalPrompt=clarified,
                optimizedPrompt=optimizationResult.optimizedPrompt,
                qualityScore=0,
                passed=False,
                reasoning=reason,
                reactTrace="Failed the local lock check, Validator not called.",
            )
            attempts.append(brokenLockValidation)
            rejectedAttempts.append(RejectedAttempt(optimizationResult.optimizedPrompt, reason))

            hook.saveValidation(brokenLockValidation)
            return AttemptOutcome(retry=True)

        #A rewrite that only deleted politeness and filler can't have changed the request, so it skips the
        #Validator. Anything else is validated: an unvalidated rewrite is never sent, so a failed call falls back
        if isFillerOnlyEdit(clarified, optimizationResult.optimizedPrompt):
            validationResult = fillerOnlyValidation(clarified, optimizationResult.optimizedPrompt)
        else:
            try:
                validationResult = validatePrompt(clarified, optimizationResult.optimizedPrompt,
                                                  passScore=profile.passScore,
                                                  typeRules=profile.optimizerRules,
                                                  onCall=hook.saveLLMCall)
            except (APIError, ValidatorReplyError) as apiError:
                error = f"Validator call failed: {apiError}"
                logger.warning("%s, returning the original prompt", error)
                return AttemptOutcome()
        hook.saveValidation(validationResult)

        attempts.append(validationResult)

        if validationResult.passed:
            return AttemptOutcome(acceptedResult(prompt, optimizationResult, auditResult, attempts, vagueness,
                                                 promptTypes))

        #Feed the rejected rewrite and the Validator's reasoning back in so the next
        #attempt sees what it wrote and what that broke, instead of failing the same way again
        rejectedAttempts.append(
            RejectedAttempt(optimizationResult.optimizedPrompt, validationResult.reasoning)
        )
        return AttemptOutcome(retry=True)

    for _ in range(MAX_OPTIMIZATION_ATTEMPTS):
        hook.updateStage("optimizing")
        outcome = tryOptimizationAttempt()
        if outcome.result is not None:
            hook.finishJob(outcome.result)
            return outcome.result
        if not outcome.retry:
            break
    #No LLM rewrite passed within the retry amount (or an API call failed) SO fail gets closed:
    #the local rewrite still saves tokens without changing the request, otherwise the prompt goes back as is
    if localResult:
        hook.saveOptimization(localResult)
        orchestrationResult = acceptLocal(prompt, clarified, localResult, auditResult, attempts, vagueness,
                                          promptTypes, hook, error)
    else:
        orchestrationResult = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes, attempts, error)
    hook.finishJob(orchestrationResult)
    return orchestrationResult

if __name__ == "__main__":
    sample = ("Please, could you kindly help me write a short story? I would really appreciate it if you could make it about a dragon. Thank you so much!") 
    
    result = runPipeline(sample)

    print("Original:", result.originalPrompt)
    print()
    print("Final:", result.finalPrompt)
    print()
    print("Optimized:", result.wasOptimized)
    print()
    print("Prompt types:", result.promptTypes)
    print()
    print("Audit severity:", result.auditResult.severity)
    print()
    print("Audit issues:", result.auditResult.issues)
    print()
    summary = {
        "attempts": [
            {
                "attempt": i,
                "score": attempt.qualityScore,
                "passed": attempt.passed,
                "reason": attempt.reasoning,
            }
            for i, attempt in enumerate(result.attempts, start=1)
        ],
    }
    if result.wasOptimized:
        summary["changes"] = result.changes
        summary["tokensSaved"] = result.tokensSaved
        summary["percentSaved"] = result.percentSaved
    print(json.dumps(summary, indent=2))
    print()
