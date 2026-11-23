import json
import os
import logging
from dataclasses import dataclass, field, replace
 
from anthropic import APIError

from agents.audit.auditor import (auditPrompt, runRuleCheck, cuttableIssues, estimateRemovableTokens, AuditResult,
                            MIN_REMOVABLE_TOKENS, MIN_REMOVABLE_SHARE, MIN_REMOVABLE_FOR_SHARE)
from agents.rewrite.optimizer import optimizePrompt, rewriteResult, OptimizationResult, Answer, Rewrite, MAX_TOOL_TURNS
from agents.validate.validator import validatePrompt, ValidationResult, ValidatorReplyError
from agents.validate.lessons import selectLessons
from agents.analysis.locks import extractLocks, shorten
from agents.rewrite.local import localRewrite, isFillerOnlyEdit
from agents.analysis.intent import detectIntent, describeIntent
from agents.analysis.vagueness import findVagueness, findOptionalMarkers, VaguenessReport
from agents.analysis.style import describeStyle
from agents.analysis.prompt_types import detectPromptTypes, combineProfiles, DEFAULT_TYPE
from agents.llm.tokens import countTokens, localSaving, localTokenCount, DEFAULT_TARGET

from agents.pipeline.hooks import OrchestrationHooks
from agents.llm import redaction
from agents.observability.tracing import traceable, withoutInputs, addMetadata

logger = logging.getLogger(__name__)

#Lock kinds listed for the Optimizer up front. Code, URLs and steps are left out: the system prompt
#already says to copy them exactly, and repeating a long code block would cost more than it saves
PRESERVE_LOCK_KINDS = ("constraint", "number")
#Listed shortened, as a pointer into the prompt: the Optimizer copies them from there, so repeating them in full isn't needed
VERBATIM_LOCK_KINDS = ("pasted", "quoted")
#A prompt shorter than this rarely has MIN_TOKENS_SAVED to cut, so it isn't worth an Optimizer call. Tune on real runs
MIN_TOKENS_FOR_OPTIMIZER = 15
#Under this many tokens, only an issue naming words a rewrite can cut (auditor.cuttableIssues: filler, wordy phrases,
#repeats) sends a prompt to the Optimizer; style issues alone (token ratio, adverbs, long sentences, dense wording,
#blank lines) or none don't. On the phase7-edits eval, short prompts flagged only for style got a usable rewrite
#in 10 of 59 Optimizer runs, saving 86 tokens in all (6% of what the eval saved) for 22% of its API spend.
#A clean-looking prompt at or above this many tokens still gets the Optimizer's own judgment (it reads the
#whole prompt to rewrite it anyway, so this costs nothing extra over the free rule checks), since the rule
#checks can miss subtle waste a long prompt has room for (merged duplicate instructions, padded framing)
#that short prompts don't. Below it, a prompt the rule checks pass is trusted as clean. Replaces the
#Auditor's own LLM-review call (removed 11/4/2026, see auditor.py), which answered the same question with
#a second model call before the Optimizer ever saw the prompt. Lower than that call's old 150-token gate:
#evals/prompts.jsonl's "long-system" case (102 tokens, several differently-worded "always be polite"
#sentences) has nothing a rule check catches but is long enough to be worth the Optimizer's own look. Tune on real runs
MIN_TOKENS_TO_LET_OPTIMIZER_LOOK = 100
#Most Optimizer turns for a prompt sent only for that look (nothing cuttable flagged, no answers to work in), instead
#of optimizer.MAX_TOOL_TURNS. In phase9 these were 13 of 125 Optimizer runs but 35 of 176 turns (2.7 a run, against
#1.26 for prompts with a flagged issue) for 120 of the 1,318 tokens the Optimizer saved. One revision is still
#allowed after a refusal. Tune on real runs
MAX_TURNS_FOR_A_LOOK = 2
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
#Why the Optimizer wasn't called for a prompt (OrchestrationResult.optimizerSkipped). The first two are safety rules
#forceOptimizer never bypasses; the last three are the gate's judgment that a call isn't worth it
SKIP_TYPE = "type" #the prompt's type may not be optimized (profile.optimize, e.g. an injection attempt)
SKIP_NOT_ENGLISH = "notEnglish" #the local checks can't read it, so nothing would catch a rewrite that dropped a task
SKIP_TOO_SHORT = "tooShort" #under MIN_TOKENS_FOR_OPTIMIZER
SKIP_NOTHING_CUTTABLE = "nothingCuttable" #no cuttable issue, and under MIN_TOKENS_TO_LET_OPTIMIZER_LOOK
SKIP_LOCAL_FINISHED = "localFinished" #the free local rewrite left nothing for the Optimizer (localIsFinished)
GATE_SKIPS = (SKIP_TOO_SHORT, SKIP_NOTHING_CUTTABLE, SKIP_LOCAL_FINISHED)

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
    #Their answers come back in the next runPipeline call, with the same prompt
    needsClarification: bool = False
    questions: list[str] = field(default_factory=list)
    #Set on a run made without the LLM (runPipeline's llm=False) when the full pipeline would call the Optimizer
    #for this prompt, so the extension can offer "Optimize further". False whenever there's nothing more to do
    canOptimizeFurther: bool = False
    #Why the Optimizer wasn't called (one of the SKIP_ constants), or None when it was called, when the person's
    #answers sent the prompt to it, or when llm=False stopped the run first (canOptimizeFurther says whether it would
    #have been). scripts/eval_gate.py uses it to measure what the gate's skips (GATE_SKIPS) leave behind
    optimizerSkipped: str | None = None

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

#A rewrite saves enough to be worth a Validator call, a retry or offering it to the Optimizer. Like every bar here,
#it's checked on the local count it was set on (tokens.localSaving), not the target's (a Claude count is ~1.48x)
def savesEnough(optimizationResult: OptimizationResult) -> bool:
    saved, percent = localSaving(optimizationResult.originalPrompt, optimizationResult.optimizedPrompt)
    return saved >= MIN_TOKENS_SAVED and percent >= MIN_PERCENT_SAVED

#A local rewrite saves enough to be offered to the Optimizer as use_local_rewrite. It's free, so it isn't held to
#MIN_TOKENS_SAVED (a floor that pays for LLM calls) but to the Auditor's filler bar. One that saves less (a lone
#"Please") isn't offered, so it doesn't talk the Optimizer out of looking for more, but it's still the whole answer
#when it's finished (localIsFinished) and the fallback when the Optimizer finds nothing
def localSavesEnough(localResult: OptimizationResult) -> bool:
    saved, percent = localSaving(localResult.originalPrompt, localResult.optimizedPrompt)
    return saved >= MIN_REMOVABLE_TOKENS or (saved >= MIN_REMOVABLE_FOR_SHARE and percent >= MIN_REMOVABLE_SHARE * 100)

"""
* @brief Whether a local rewrite leaves nothing for the Optimizer, by the gate a fresh prompt is held to.
* @post
* 1. False when a cuttable issue remains (filler over the Auditor's bar, a wordy phrase, a repeat), or a rewrite of
*    MIN_TOKENS_TO_LET_OPTIMIZER_LOOK tokens or more has style issues: the Optimizer gets its look, with the local
*    rewrite offered when it saves enough. Style issues alone on a shorter rewrite don't count against it, as a
*    prompt in that state isn't sent to the Optimizer either (runPipeline 1c).
* 2. Otherwise True when it saved enough (localSavesEnough), as before 11/13/2026, or when no politeness is left at
*    all (auditor.estimateRemovableTokens). Below the bar isn't enough on its own: a lone "Please" cut from a prompt
*    that keeps "I'd really appreciate it if you could" inside a sentence can take the estimate just under the bar
*    and leave the Optimizer's job undone.
* 3. On phase7-edits, 26 of 216 Optimizer runs ended with the Optimizer choosing the local rewrite it was shown and
*    17 more fell back to it; before this check a finished rewrite also had to save enough, or the Optimizer was
*    called with nothing to offer it.
"""
def localIsFinished(localResult: OptimizationResult, skipChecks: frozenset[str]) -> bool:
    issues = runRuleCheck(localResult.optimizedPrompt, skipChecks)
    if cuttableIssues(issues) or (issues and localTokenCount(localResult.optimizedPrompt) >= MIN_TOKENS_TO_LET_OPTIMIZER_LOOK):
        return False
    return localSavesEnough(localResult) or estimateRemovableTokens(localResult.optimizedPrompt)[0] == 0

"""
* @brief Validates the Optimizer's submissions during its tool loop (passed to optimizePrompt as validate).
* @post
* 1. Each draft is saved through the hooks as an optimization, then its validation, in that order, so the
*    backend links every verdict to the rewrite it judged.
* 2. A filler-only edit passes without a Validator call (fillerOnlyValidation), and so does one whose edits only
*    deleted words the rewrite still says (rewrite.coveredDeletions, while SKIP_REVIEW_FOR_COVERED_DELETIONS),
*    unless the local checks left warnings on it (optimizer.REVIEWABLE_PROBLEMS). Anything else goes to the
*    Validator with the prompt type's rules.
* 3. Every validation is added to attempts, and a passed one to accepted (by rewrite text): runPipeline returns
*    a rewrite only if it's there. A failed one goes back to the Optimizer as the refusal, in the same conversation.
* 4. A failed Validator call (or an unusable reply, ValidatorReplyError) sets apiFailed and is raised, so the
*    run's error says the Validator failed.
* 5. The Overseer's lessons (agents/validate/lessons.py) that best fit the prompt are picked once, locally, on the first
*    Validator call and sent with every review of this request. None are sent when VALIDATOR_LESSONS is off.
"""
class SubmissionValidator:
    def __init__(self, clarified: str, target: str, typeRules: str, hook: OrchestrationHooks,
                 attempts: list[ValidationResult], promptTypes=()):
        self.clarified = clarified
        self.promptTypes = tuple(promptTypes)
        self.lessons = None
        self.target = target
        self.typeRules = typeRules
        self.hook = hook
        self.attempts = attempts
        self.accepted: dict[str, ValidationResult] = {}
        self.apiFailed = False

    @traceable(name="validateSubmission")
    def __call__(self, rewrite: Rewrite) -> ValidationResult:
        draft = rewriteResult(self.clarified, rewrite, self.target)
        self.hook.saveOptimization(draft)
        self.hook.updateStage("validating")
        #A rewrite the local checks had doubts about (rewrite.warnings) always gets the Validator
        if not rewrite.warnings and isFillerOnlyEdit(self.clarified, draft.optimizedPrompt):
            validation = fillerOnlyValidation(self.clarified, draft.optimizedPrompt)
        elif not rewrite.warnings and rewrite.coveredDeletions and SKIP_REVIEW_FOR_COVERED_DELETIONS:
            validation = coveredDeletionValidation(self.clarified, draft.optimizedPrompt)
        else:
            if self.lessons is None:
                self.lessons = selectLessons(self.clarified, self.promptTypes)
            try:
                validation = validatePrompt(self.clarified, draft.optimizedPrompt,
                                            typeRules=self.typeRules,
                                            onCall=self.hook.saveLLMCall,
                                            lessons=self.lessons)
            except (APIError, ValidatorReplyError):
                self.apiFailed = True
                raise
        self.hook.saveValidation(validation)
        self.attempts.append(validation)
        if validation.passed:
            self.accepted[draft.optimizedPrompt] = validation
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

#Why the gate keeps a prompt from the Optimizer on its audit alone (SKIP_TOO_SHORT or SKIP_NOTHING_CUTTABLE), or
#None if it doesn't. A short prompt goes to the Optimizer only for an issue naming words it can cut; a long prompt gets
#its own look even with none (see MIN_TOKENS_TO_LET_OPTIMIZER_LOOK). Both length gates use the local count they were
#tuned on, so a Claude prompt (counted ~1.48x higher) isn't sent to the Optimizer at a shorter length than the same
#ChatGPT prompt
def auditGate(auditResult: AuditResult) -> str | None:
    if auditResult.localTokenCount < MIN_TOKENS_FOR_OPTIMIZER:
        return SKIP_TOO_SHORT
    if not cuttableIssues(auditResult.issues) and auditResult.localTokenCount < MIN_TOKENS_TO_LET_OPTIMIZER_LOOK:
        return SKIP_NOTHING_CUTTABLE
    return None

#Records a local rewrite's pass (no Validator call) and returns it as the accepted result
def acceptLocal(prompt: str, clarified: str, localResult: OptimizationResult, auditResult: AuditResult,
                attempts: list[ValidationResult], vagueness: VaguenessReport, promptTypes: list[str],
                hook: OrchestrationHooks, error: str | None = None) -> OrchestrationResult:
    localValidation = fillerOnlyValidation(clarified, localResult.optimizedPrompt)
    hook.saveValidation(localValidation)
    return acceptedResult(prompt, localResult, auditResult, attempts + [localValidation], vagueness, promptTypes, error)

"""
* @brief Runs the full pipeline on a single prompt: prompt types, the Auditor, the free local rewrite and,
* when it's worth it, one Optimizer run that validates its own submissions, falling back to the free result
* (or the original prompt) if no rewrite passes.

* Token counts and savings are measured with the tokenizer of the target
* LLM the user is prompting ("chatgpt" or "claude").

* @post
* 0. The prompt's types are detected first (prompt_types.py) and their profiles combined, strictest
*    setting winning. The profile is passed on: skipChecks to the Auditor, optimizerRules to the
*    Optimizer and the Validator (so both work from the same rules; weakening one is a meaningful loss to the Validator).
*    A type with optimize=False skips optimization.
* 0b. If the person answered clarifying questions (answers, from an earlier ask_user or the vagueness
*    report), the answers are added to the prompt (clarifyPrompt) and the whole pipeline runs on that.
*    The local checks compare rewrites against the prompt plus the answers alone (referencePrompt).
* 1. The Auditor runs first. Its estimated cost is at inputTokenRate (the person's USD per 1,000 tokens, from the
*    extension's Settings) when given, so what's saved matches what they're shown, otherwise at config/prices.yaml's price.
* 1b. If the local edits (local_rewrite.py: politeness and filler, word-for-word repeated sentences,
*    wordy phrases) finish the job (localIsFinished: no cuttable issue left, and either enough saved or no
*    politeness left at all), that rewrite is returned with no Optimizer or Validator call (not with answers,
*    which need the Optimizer). This is tried even when the Auditor found no issues, since it's free.
*    Where 1c or 1d would return the prompt unchanged, any local rewrite is returned instead, so
*    "Please explain DNS. Thanks" loses its "Please" and "Thanks" with no LLM call.
* 1c. Otherwise, if the Auditor found nothing a rewrite can cut (auditor.cuttableIssues: no issues, or style
*    issues alone) and the prompt is under MIN_TOKENS_TO_LET_OPTIMIZER_LOOK tokens, the original prompt is
*    returned unchanged with no LLM call: a short prompt with nothing to cut is trusted as clean. At or above that length, the Optimizer gets a look anyway even with no issues, since the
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
* 2. The Optimizer is called once, with the Auditor's issues (as findings placed on the prompt's sentence numbers),
*    the type's rules and the list of what this prompt must keep (buildMustPreserve). It submits edits through submit_rewrite, and each submission
*    is checked inside its own tool loop (optimizer.py's findSubmissionProblems): the local checks
*    (findRewriteProblems, against referencePrompt; a dropped rule or reworded task is left to the Validator
*    instead, optimizer.REVIEWABLE_PROBLEMS), the minimum saving (MIN_TOKENS_SAVED and
*    MIN_PERCENT_SAVED; with answers, only a longer rewrite is refused), then SubmissionValidator, which
*    passes a filler-only edit or covered deletions without a Validator call and sends anything else to the
*    Validator with the type's rules. A refusal goes back into the same conversation with
*    every problem listed, so the Optimizer revises there (up to optimizer.MAX_TOOL_TURNS turns, or
*    MAX_TURNS_FOR_A_LOOK for a prompt sent only for the Optimizer's own look (1c), and MAX_VALIDATIONS reviews;
*    two refusals for the same reason end it too, optimizer.MAX_REFUSALS_OF_A_KIND). There is no second Optimizer
*    call from here.
* 2b. The Optimizer may instead choose one of two other tools:
*    - use_local_rewrite, offered when the local edits save enough but leave other
*      issues. That rewrite is accepted with no Validator call. A local rewrite that saves less isn't
*      offered, but is still the fallback when no LLM rewrite passes.
*      With freeResultShown (the person already has the free result and asked for more: the extension's
*      "Make it clearer"), it's never offered, since choosing it paid for a reply that changed nothing
*      (29 of 157 phase8 Optimizer runs). A changed rewrite then has to save MIN_TOKENS_SAVED more than the
*      local rewrite did, so it never replaces what the person has with something that saves less. The local
*      rewrite stays the fallback.
*    - ask_user, offered when the vagueness report has questions and fewer than MAX_ANSWERED_QUESTIONS
*      have been answered. No rewrite is made: the result has needsClarification set and the
*      Optimizer's questions, for the extension to ask.
* 3. A rewrite is returned only if SubmissionValidator accepted it. One the Optimizer returns changed but
*    unvalidated breaks optimizePrompt's contract, so it's logged and not used.
* 4. If no rewrite passes (the Optimizer submitted none, ran out of turns or reviews, or left the prompt
*    unchanged), the local rewrite from 1b is returned if there is one, otherwise the original prompt (with
*    the answers, if any) unchanged. A rewrite the Validator rejected is never sent, even if it would have
*    saved tokens. The same goes for a failed Optimizer or Validator API call (including a timeout): the
*    error is recorded on the result's error field, and it is never fed back to the Optimizer (it says
*    nothing about the rewrite).
* 5. The original's vagueness report (vagueness.py) is attached to every result, including when
*    optimization is skipped, so the extension can ask its clarifying questions. With attachments (names of
*    files the person attached), "fix this" isn't flagged as missing material, and the Optimizer is told
*    the files exist (it never sees their contents).
* 6. An OrchestrationResult capturing every attempt, the audit findings,
*    the final token/cost savings (if any), and the Optimizer's list of
*    changes for the accepted rewrite is returned. When the Optimizer wasn't called, optimizerSkipped says why
*    (the SKIP_ constants).
* 7. With forceOptimizer (evals only, scripts/eval_gate.py), the gate's judgment is bypassed: the Optimizer is called
*    whatever the prompt's length or audit issues (auditGate), and even when the local rewrite looks finished
*    (localIsFinished), on the same turn budget a prompt sent for a look gets when nothing cuttable was flagged.
*    The safety rules still apply: a type that may not be optimized or a prompt that isn't English never reaches it.
* 8. Every Claude request the run makes has the prompt's and the answers' private values (secrets, emails, phone
*    numbers..., agents/llm/redaction.py) replaced with placeholders, and the replies get the values back, so the
*    Optimizer and the Validator never see them. Everything local (audit, edits, lock check, the result) uses the
*    real text. REDACT_PRIVATE_DATA=false turns it off.
"""
@traceable(name="runPipeline", process_inputs=withoutInputs("hook"))
def runPipeline(prompt: str, target: str = DEFAULT_TARGET, hook: OrchestrationHooks | None = None,
                answers: list[Answer] | None = None, llm: bool = True,
                inputTokenRate: float | None = None,
                attachments: list[str] | None = None,
                freeResultShown: bool = False,
                forceOptimizer: bool = False) -> OrchestrationResult:
    with redaction.session(prompt, *(answer.answer for answer in answers or [])):
        return runStages(prompt, target, hook, answers, llm, inputTokenRate, attachments, freeResultShown,
                         forceOptimizer)


#runPipeline's steps, inside its redaction session
def runStages(prompt: str, target: str, hook: OrchestrationHooks | None, answers: list[Answer] | None, llm: bool,
              inputTokenRate: float | None, attachments: list[str] | None, freeResultShown: bool,
              forceOptimizer: bool) -> OrchestrationResult:  # pylint: disable=too-many-arguments,too-many-positional-arguments

    # we do this so if we want to run it without hooks, we can!
    hook = hook or OrchestrationHooks()
    #With LangSmith tracing on (dev and evals only, see agents/observability/tracing.py), the backend's run_id links the trace to
    #its orchestration row in the DB
    addMetadata(target=target, llm=llm, freeResultShown=freeResultShown, forceOptimizer=forceOptimizer,
                dbRunId=getattr(hook, "run_id", None))

    answers = [answer for answer in answers or [] if answer.answer.strip()]
    clarified = clarifyPrompt(prompt, answers)
    reference = referencePrompt(prompt, answers)

    promptTypes = detectPromptTypes(clarified)
    profile = combineProfiles(promptTypes)
    addMetadata(promptTypes=promptTypes)

    hook.updateStage("auditing")
    auditResult = auditPrompt(clarified, target, skipChecks=profile.skipChecks, inputTokenRate=inputTokenRate)
    hook.saveAudit(auditResult)

    #Read from the answers too, so a gap they filled isn't suggested as a question again
    #Attached files are material "fix this" can point to, so they aren't asked about either
    vagueness = findVagueness(reference, hasAttachments=bool(attachments))

    if not profile.optimize:
        orchestrationResult = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes)
        orchestrationResult.optimizerSkipped = SKIP_TYPE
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

    #The gate (auditGate) is passed by answers, which the Optimizer is always called to work in, and by forceOptimizer.
    #A prompt sent only for a look (nothing cuttable flagged) gets a shorter turn budget (MAX_TURNS_FOR_A_LOOK)
    onlyForALook = not answers and not cuttableIssues(auditResult.issues)
    skipped = None if answers or forceOptimizer else auditGate(auditResult)
    if skipped is None and not isEnglish(prompt):
        skipped = SKIP_NOT_ENGLISH
    optimizerRuns = skipped is None

    #The local rewrite is the whole rewrite, with no Optimizer or Validator call, when the Optimizer won't run, or when
    #it's finished (localIsFinished: nothing left that a rewrite can cut), however little it saved. One that leaves
    #cuttable issues is offered to the Optimizer when it saves enough, and is the fallback if no LLM rewrite passes
    if localResult and not answers and (not optimizerRuns
                                        or not forceOptimizer and localIsFinished(localResult, profile.skipChecks)):
        hook.updateStage("optimizing")
        hook.saveOptimization(localResult)
        orchestrationResult = acceptLocal(prompt, clarified, localResult, auditResult, [], vagueness, promptTypes, hook)
        orchestrationResult.optimizerSkipped = skipped or SKIP_LOCAL_FINISHED
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    if not optimizerRuns:
        orchestrationResult = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes)
        orchestrationResult.optimizerSkipped = skipped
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

    #The bar a changed submission has to clear, the same as savesEnough; with answers only a longer rewrite is refused.
    #After the free pass, it's counted on top of what the local rewrite already saved (step 2b)
    minTokensSaved = 0 if answers else MIN_TOKENS_SAVED
    if freeResultShown and not answers:
        offeredLocal = None
        if localResult:
            minTokensSaved += localSaving(localResult.originalPrompt, localResult.optimizedPrompt)[0]

    attempts: list[ValidationResult] = []
    error = None
    #Validates each submission inside the Optimizer's own tool loop, so a rejection goes back into the same
    #conversation and the Optimizer revises there (up to optimizer.MAX_VALIDATIONS reviews, MAX_TOOL_TURNS turns)
    submissionValidator = SubmissionValidator(clarified, target, profile.optimizerRules, hook, attempts,
                                              promptTypes=promptTypes)

    hook.updateStage("optimizing")
    try:
        optimizationResult = optimizePrompt(clarified, auditResult.issues, target,
                                            mustPreserve=buildMustPreserve(reference),
                                            typeRules=profile.optimizerRules,
                                            localResult=offeredLocal,
                                            questions=vagueness.questions,
                                            maxQuestions=max(MAX_ANSWERED_QUESTIONS - len(answers), 0),
                                            answers=answers,
                                            checkAgainst=reference if answers else None,
                                            minTokensSaved=minTokensSaved,
                                            minPercentSaved=0.0 if answers else MIN_PERCENT_SAVED,
                                            validate=submissionValidator,
                                            onCall=hook.saveLLMCall,
                                            attachments=attachments,
                                            maxTurns=MAX_TURNS_FOR_A_LOOK if onlyForALook else MAX_TOOL_TURNS,
                                            findings=auditResult.findings)
    except (APIError, ValidatorReplyError) as apiError:
        agent = "Validator" if submissionValidator.apiFailed else "Optimizer"
        error = f"{agent} call failed: {apiError}"
        logger.warning("%s, returning the original prompt", error)
        optimizationResult = None

    orchestrationResult = None
    if optimizationResult is not None:
        #Validated during the Optimizer's loop: the draft and its verdict are already saved and in attempts
        if (optimizationResult.action == "rewrite"
                and optimizationResult.optimizedPrompt in submissionValidator.accepted):
            orchestrationResult = acceptedResult(prompt, optimizationResult, auditResult, attempts, vagueness,
                                                 promptTypes)
        else:
            hook.saveOptimization(optimizationResult)
            #The Optimizer chose to ask: nothing is rewritten until the person answers
            if optimizationResult.action == "ask_user":
                orchestrationResult = unchangedResult(prompt, clarified, auditResult, vagueness, promptTypes, attempts)
                orchestrationResult.needsClarification = True
                orchestrationResult.questions = optimizationResult.questions
            #The Optimizer chose the local rewrite, which can't change the request: no Validator call
            elif optimizationResult.action == "local":
                orchestrationResult = acceptLocal(prompt, clarified, optimizationResult, auditResult, attempts,
                                                  vagueness, promptTypes, hook)
            #A changed rewrite the Validator never passed is never sent. optimizePrompt only returns a changed one
            #once validate accepts it, so this means a caller broke that contract
            elif optimizationResult.optimizedPrompt != clarified:
                logger.warning("The Optimizer returned a rewrite that wasn't validated, keeping the original")

    #No LLM rewrite passed (or an API call failed), so it fails closed: the local rewrite still saves tokens without
    #changing the request, otherwise the prompt goes back as is
    if orchestrationResult is None and localResult:
        hook.saveOptimization(localResult)
        orchestrationResult = acceptLocal(prompt, clarified, localResult, auditResult, attempts, vagueness,
                                          promptTypes, hook, error)
    elif orchestrationResult is None:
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
