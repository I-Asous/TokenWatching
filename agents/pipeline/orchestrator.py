import json
import re
import os
import logging
from dataclasses import replace
 
from anthropic import APIError

from agents.audit.auditor import (auditPrompt, runRuleCheck, cuttableIssues, estimateRemovableTokens, AuditResult,
                            MIN_REMOVABLE_TOKENS, MIN_REMOVABLE_SHARE, MIN_REMOVABLE_FOR_SHARE)
from agents.rewrite.optimizer import (optimizePrompt, rewriteResult, recount, OptimizationResult, ChatMessage,
                                      Rewrite, MAX_TOOL_TURNS, MAX_ASKED_QUESTIONS, MAX_VALIDATIONS, userMessages,
                                      ADDED_WARNING, REFUSAL_SAVING)
from agents.validate.validator import (validatePrompt, ValidationResult, ValidatorReplyError,
                                       VALIDATOR_RETRY_MAX_TOKENS)
from agents.validate.lessons import selectLessons
from agents.rewrite.lessons import selectOptimizerLessons
from agents.analysis.locks import extractLocks, shorten
from agents.rewrite.local import localRewrite, isFillerOnlyEdit
from agents.analysis.intent import detectIntent, describeIntent
from agents.analysis.vagueness import clarificationsFor, findVagueness, findOptionalMarkers, VaguenessReport
from agents.analysis.style import describeStyle
from agents.analysis.prompt_types import detectPromptTypes, combineProfiles
from agents.llm.tokens import countTokens, countingFor, localSaving, localTokenCount, DEFAULT_TARGET

from agents.pipeline.hooks import OrchestrationHooks
from agents.pipeline.results import OrchestrationResult
from agents.llm import redaction
from agents.llm.calls import RunBudget, BudgetExhausted, runBudget
from agents.observability.tracing import traceable, withoutInputs, addMetadata

logger = logging.getLogger(__name__)

#Lock kinds listed for the Optimizer up front. Code, URLs and steps are left out: the system prompt
#already says to copy them exactly, and repeating a long code block would cost more than it saves
PRESERVE_LOCK_KINDS = ("constraint", "number")
#Listed shortened, as a pointer into the prompt: the Optimizer copies them from there, so repeating them in full isn't needed
VERBATIM_LOCK_KINDS = ("pasted", "quoted")
#A line saying what the block after it is ("Here's my attempt at rewriting the prompt:"): its wording may change, what
#it says may not (locks.framingKept)
FRAMING_LOCK_KIND = "framing"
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
#Most Optimizer turns for a prompt sent only for that look (nothing cuttable flagged, no conversation), instead
#of optimizer.MAX_TOOL_TURNS. In phase9 these were 13 of 125 Optimizer runs but 35 of 176 turns (2.7 a run, against
#1.26 for prompts with a flagged issue) for 120 of the 1,318 tokens the Optimizer saved. One revision is still
#allowed after a refusal. Tune on real runs
MAX_TURNS_FOR_A_LOOK = 2
#A look ends on its first too-small saving (optimizer.ToolContext.refusalLimits) instead of the second one. On a long
#prompt with nothing flagged, a first submission under MIN_TOKENS_SAVED means the model found little to cut: in a replay
#of phase11's 17 look runs (11/27/2026), 5 were refused on turn 1 for saving 1-3 tokens, and the second turn submitted
#no edits in 3, fell short again in 1, and reached exactly the 5-token minimum in 1. The second turns that paid off
#followed a reviewer refusal (hlg-spec-repeats, 32 tokens), which this leaves alone. Tune on real runs
LOOK_REFUSAL_LIMITS = {REFUSAL_SAVING: 1}
#A rewrite must save at least this many tokens and this share of the prompt to be worth a Validator call or a retry.
#The share stays low because a long code block with a polite wrapper can save many tokens but few percent. Tune on real runs
MIN_TOKENS_SAVED = 5
MIN_PERCENT_SAVED = 2.0
#Most messages the person sends in the chat about one prompt before ask_user stops being offered, so the Optimizer
#can ask again when a reply leaves a gap but can't keep the person in a loop. They can still keep chatting after it;
#the Optimizer just has to rewrite. Tune on real runs
MAX_USER_TURNS = 4
#What the chat says when the Optimizer's own reply doesn't fit what was returned. Written in ASD-STE100 Simplified
#Technical English, like the Optimizer's replies (optimizer.REPLY_PROPERTY): short sentences, active voice, no filler
REPLY_NOT_APPLIED = "Your change alters what the prompt asks. The prompt is not changed. Say it a different way."
REPLY_ONLY_TRIMMED = "Your change alters what the prompt asks. I removed only the filler. Say it a different way."
REPLY_FAILED = "The AI did not respond. Your prompt is not changed. Try again."
REPLY_NOT_REWRITTEN = "This type of prompt is not safe to rewrite. It is not changed."
REPLY_ASKING = "Answer the questions. I will add your answers to the prompt."
#Most sentences a chat reply keeps (plainReply)
MAX_REPLY_SENTENCES = 2
#Courtesy that opens a reply and says nothing ("Thanks for the answers!", "Got it:", "Great,"): plainReply cuts it
REPLY_COURTESY_RE = re.compile(
    r"^(?:(?:thanks|thank you)(?: so much| very much)?(?: for [^.!?:,]*)?|got it|great|sure|okay|ok|no problem|"
    r"happy to help|of course|perfect|sounds good|understood|noted|all right|alright)\b[\s,.!:;—-]*", re.IGNORECASE)
#Where one sentence ends and the next starts: ".", "!" or "?", a space, then a capital, so "3.5" and "e.g. this" hold
REPLY_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'(])")
#The vagueness report's level for a prompt too vague to answer well (vagueness.findVagueness)
VAGUE_LEVEL = "vague"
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
#What one run may spend on API requests (calls.RunBudget), checked before every Optimizer turn and Validator call.
#The deadline bounds the person's wait: phase11 had p95 4.2 s and max 6.3 s with the LLM, while the per-call timeouts
#and retries alone allowed ~200 s (4 Optimizer turns of 15 s x 2 attempts, 2 reviews of 10 s x 2 attempts, each
#asked twice when cut off). Calls: every Optimizer turn plus every review and its one retry. Cost: ~10x the cold-cache
#mean (~$0.001 a run, phase11 repriced), so only a runaway reaches it. Tune on real runs
RUN_DEADLINE_SECONDS = 12.0
RUN_MAX_CALLS = MAX_TOOL_TURNS + 2 * MAX_VALIDATIONS
RUN_MAX_COST_USD = 0.01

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
        elif lock.kind == FRAMING_LOCK_KIND:
            items.append(f'framing (keep what it says the text after it is; the wording may change): "{lock.text}"')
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
* @brief The text the local checks and the saving compare a rewrite against when the person is chatting about the prompt.
* @post
* 1. Without anything said by the person it's the prompt itself.
* 2. Otherwise it's the prompt with each of their messages on its own line. It's never shown to anyone or sent as the
*    prompt: it only lets a rewrite state a detail the person gave (and refuses one that drops a number they gave),
*    lets vagueness see a gap they've filled, and caps how much longer than the prompt a rewrite may grow.
"""
def guidedPrompt(prompt: str, conversation: list[ChatMessage]) -> str:
    said = userMessages(conversation)
    if not said:
        return prompt
    return prompt.rstrip() + "\n\n" + "\n".join(said)

#The conversation as the Validator reads it: (role, content) pairs, the rewrite shown with each reply left out
def conversationPairs(conversation: list[ChatMessage]) -> list[tuple[str, str]]:
    pairs = []
    for message in conversation or []:
        content = message.content.strip()
        if message.questions:
            content = " ".join([content, *message.questions]).strip()
        if content:
            pairs.append((message.role, content))
    return pairs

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
* 4. A failed Validator call (or an unusable reply, ValidatorReplyError, or a review the run's budget couldn't cover,
*    BudgetExhausted) sets apiFailed and is raised, so the run's error says the Validator failed.
* 4b. Words the rewrite adds (rewrite.added, optimizer.addedWords), its edits (rewrite.changes) and the local checks'
*    doubts that sent it to review (rewrite.warnings) are passed to the Validator to look at.
* 5. The Overseer's lessons (agents/validate/lessons.py) that best fit the prompt are picked once, locally, on the first
*    Validator call and sent with every review of this request. None are sent when VALIDATOR_LESSONS is off.
"""
class SubmissionValidator:
    def __init__(self, prompt: str, target: str, typeRules: str, hook: OrchestrationHooks,
                 attempts: list[ValidationResult], promptTypes=(), conversation: list[ChatMessage] = None):
        self.prompt = prompt
        self.conversation = conversationPairs(conversation)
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
        #Counted locally: a draft is only saved to the run's history, and the one accepted is counted exactly by
        #optimizePrompt, so a Claude prompt doesn't wait on a count_tokens call before every review
        draft = rewriteResult(self.prompt, rewrite, self.target, exact=False)
        self.hook.saveOptimization(draft)
        self.hook.updateStage("validating")
        #A rewrite the local checks had doubts about (rewrite.warnings) always gets the Validator
        if not rewrite.warnings and isFillerOnlyEdit(self.prompt, draft.optimizedPrompt):
            validation = fillerOnlyValidation(self.prompt, draft.optimizedPrompt)
        elif not rewrite.warnings and rewrite.coveredDeletions and SKIP_REVIEW_FOR_COVERED_DELETIONS:
            validation = coveredDeletionValidation(self.prompt, draft.optimizedPrompt)
        else:
            if self.lessons is None:
                self.lessons = selectLessons(self.prompt, self.promptTypes)
            try:
                validation = self.review(draft.optimizedPrompt, rewrite)
            except (APIError, ValidatorReplyError, BudgetExhausted):
                self.apiFailed = True
                raise
        self.hook.saveValidation(validation)
        self.attempts.append(validation)
        if validation.passed:
            self.accepted[draft.optimizedPrompt] = validation
        self.hook.updateStage("optimizing")
        return validation

    #One Validator review. A reply it couldn't use (cut off at max_tokens or refused, ValidatorReplyError) is asked
    #once more, with more room, before it's raised: raising ends the Optimizer's run and throws away the draft it
    #paid for. A failed API call (APIError) isn't retried here; the SDK already retried it
    def review(self, rewrite: str, submitted: Rewrite | None = None) -> ValidationResult:
        request = {"typeRules": self.typeRules, "onCall": self.hook.saveLLMCall, "lessons": self.lessons,
                   "conversation": self.conversation}
        #Only sent when there are any, so a call (and a test's fake) without them looks as before. The added-words
        #warning is left out of warnings: added names those words already
        if submitted is not None:
            context = {"added": list(submitted.added), "changes": list(submitted.changes),
                       "warnings": [warning for warning in submitted.warnings if not warning.startswith(ADDED_WARNING)]}
            request.update({key: value for key, value in context.items() if value})
        try:
            return validatePrompt(self.prompt, rewrite, **request)
        except ValidatorReplyError as error:
            logger.warning("%s, asking the Validator once more", error)
            return validatePrompt(self.prompt, rewrite, **request, maxTokens=VALIDATOR_RETRY_MAX_TOKENS)

#The result when no rewrite is used: the prompt as the person wrote it. Never with the conversation pasted in
def unchangedResult(prompt: str, auditResult: AuditResult, vagueness: VaguenessReport,
                    promptTypes: list[str], attempts: list[ValidationResult] = None,
                    error: str | None = None) -> OrchestrationResult:
    return OrchestrationResult(
        originalPrompt=prompt,
        finalPrompt=prompt,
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
def acceptLocal(prompt: str, localResult: OptimizationResult, auditResult: AuditResult,
                attempts: list[ValidationResult], vagueness: VaguenessReport, promptTypes: list[str],
                hook: OrchestrationHooks, error: str | None = None) -> OrchestrationResult:
    localValidation = fillerOnlyValidation(prompt, localResult.optimizedPrompt)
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
* 0b. With a conversation (the chat about this prompt: the Optimizer's replies and questions, and what the person
*    said back), every stage still works on the person's own prompt. The conversation only guides: the Optimizer
*    reads it and may work a detail the person gave into the existing sentences, and the Validator reads it so that
*    detail isn't a loss. Nothing from it is ever pasted into the prompt, and the result's finalPrompt is the
*    prompt itself whenever no rewrite passes. The local checks and the saving compare rewrites against
*    guidedPrompt (the prompt plus what the person said), so a rewrite may grow by what they added, no more.
*    The conversation is used only with llm=True: the free pass can't work it in, so it ignores it.
* 1. The Auditor runs first. Its estimated cost is at inputTokenRate (the person's USD per 1,000 tokens, from the
*    extension's Settings) when given, so what's saved matches what they're shown, otherwise at config/prices.yaml's price.
* 1b. If the local edits (local_rewrite.py: politeness and filler, word-for-word repeated sentences,
*    wordy phrases) finish the job (localIsFinished: no cuttable issue left, and either enough saved or no
*    politeness left at all), that rewrite is returned with no Optimizer or Validator call (not in a
*    conversation, which needs the Optimizer). This is tried even when the Auditor found no issues, since it's free.
*    Where 1c or 1d would return the prompt unchanged, any local rewrite is returned instead, so
*    "Please explain DNS. Thanks" loses its "Please" and "Thanks" with no LLM call.
* 1c. Otherwise, if the Auditor found nothing a rewrite can cut (auditor.cuttableIssues: no issues, or style
*    issues alone) and the prompt is under MIN_TOKENS_TO_LET_OPTIMIZER_LOOK tokens, the original prompt is
*    returned unchanged with no LLM call: a short prompt with nothing to cut is trusted as clean. At or above that length, the Optimizer gets a look anyway even with no issues, since the
*    rule checks can miss subtle waste a long prompt has room for (merged duplicate instructions, padded
*    framing) -- it already has to read the whole prompt to rewrite it, so this costs nothing beyond a
*    normal Optimizer call, and it can mark the prompt unchanged itself if there's truly nothing to cut.
*    In a conversation, the Optimizer always runs regardless of length, since replying is what was asked for.
* 1d. A prompt under MIN_TOKENS_FOR_OPTIMIZER tokens is returned unchanged with no Optimizer call
*    (unless in a conversation). So is a prompt that isn't English, conversation or not (isEnglish): the local
*    checks can't read it, so nothing would catch a rewrite that dropped a task or an option.
* 1e. With llm=False, the run stops where the Optimizer would be called: the local rewrite from 1b is
*    returned if there is one, otherwise the prompt unchanged, with canOptimizeFurther set. No API call is
*    made at all, so the person gets an answer at once and can ask for the full pass, which runs again with llm=True.
* 1f. With llm=True and no conversation, a prompt the vagueness report rates "vague" that 1c or 1d keeps from the
*    Optimizer comes back with needsClarification and the report's questions (at most optimizer.MAX_ASKED_QUESTIONS),
*    with no LLM call, and the local rewrite if there is one. The answers come back in the next run's conversation.
* 1g. Before the Optimizer is called (not in a conversation), the local rewrite is offered to hook.showDraft, so the
*    person can see it while the LLM works. If they were shown it, the run goes on as with freeResultShown.
* 1h. Counts the person sees (tokensSaved, percentSaved) are the target's own, for the original and the result alike
*    (tokens.countPair); every decision uses the local count. Drafts and the local rewrite count with local
*    estimates until one is the result shown, so a Claude prompt makes one count_tokens call for its result.
* 2. The Optimizer is called once, with the Auditor's issues (as findings placed on the prompt's sentence numbers),
*    the type's rules and the list of what this prompt must keep (buildMustPreserve). It submits edits through submit_rewrite, and each submission
*    is checked inside its own tool loop (optimizer.py's findSubmissionProblems): the local checks
*    (findRewriteProblems, against guidedPrompt in a conversation; a dropped rule or reworded task is left to the Validator
*    instead, optimizer.REVIEWABLE_PROBLEMS), the minimum saving (MIN_TOKENS_SAVED and
*    MIN_PERCENT_SAVED; in a conversation, only a rewrite longer than guidedPrompt is refused), then SubmissionValidator, which
*    passes a filler-only edit or covered deletions without a Validator call and sends anything else to the
*    Validator with the type's rules. A refusal goes back into the same conversation with
*    every problem listed, so the Optimizer revises there (up to optimizer.MAX_TOOL_TURNS turns, or
*    MAX_TURNS_FOR_A_LOOK for a prompt sent only for the Optimizer's own look (1c), and MAX_VALIDATIONS reviews;
*    two refusals for the same reason end it too, optimizer.MAX_REFUSALS_OF_A_KIND, and for a look one too-small
*    saving does, LOOK_REFUSAL_LIMITS). There is no second Optimizer call from here.
* 2b. The Optimizer may instead choose one of two other tools:
*    - use_local_rewrite, offered when the local edits save enough but leave other issues, and never in a
*      conversation, since it can't work in anything the person said. Otherwise offered when it saves enough but leaves other
*      issues. That rewrite is accepted with no Validator call. A local rewrite that saves less isn't
*      offered, but is still the fallback when no LLM rewrite passes.
*      With freeResultShown (the person already has the free result and asked for more: the MCP server's
*      clarify_prompt, or a draft shown in 1g), it's never offered, since choosing it paid for a reply that changed nothing
*      (29 of 157 phase8 Optimizer runs). A changed rewrite then has to save MIN_TOKENS_SAVED more than the
*      local rewrite did, so it never replaces what the person has with something that saves less. The local
*      rewrite stays the fallback.
*    - ask_user, offered when the vagueness report has questions and the person has sent fewer than MAX_USER_TURNS
*      messages. No rewrite is made: the result has needsClarification set and the
*      Optimizer's questions, for the extension to ask.
*    Every choice carries the Optimizer's reply to the person (result.reply), for the chat. When what's returned
*    isn't what the Optimizer chose (a fallback or a failed call), the reply says so instead (the REPLY_ constants).
* 3. A rewrite is returned only if SubmissionValidator accepted it. One the Optimizer returns changed but
*    unvalidated breaks optimizePrompt's contract, so it's logged and not used.
* 4. If no rewrite passes (the Optimizer submitted none, ran out of turns or reviews, or left the prompt
*    unchanged), the local rewrite from 1b is returned if there is one, otherwise the original prompt
*    unchanged. A rewrite the Validator rejected is never sent, even if it would have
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
* 7b. The run's API requests share one budget (RUN_DEADLINE_SECONDS, RUN_MAX_CALLS, RUN_MAX_COST_USD, calls.RunBudget):
*    no request starts too close to the deadline or past either cap, and none may run past the deadline. One that
*    can't start ends the Optimizer's run like a failed call (4): the free result or the original comes back, with
*    error "Run budget used up: ...".
* 7c. model is the model the person picked on the site (the extension reads it off the page), or None. A Claude
*    prompt's tokens are counted with it and its cost priced at it when config/prices.yaml lists it (tokens.countingFor);
*    otherwise, and for every decision, the run counts and prices as without it.
* 8. Every Claude request the run makes has the prompt's and the conversation's private values (secrets, emails, phone
*    numbers..., agents/llm/redaction.py) replaced with placeholders, and the replies get the values back, so the
*    Optimizer and the Validator never see them. Everything local (audit, edits, lock check, the result) uses the
*    real text. REDACT_PRIVATE_DATA=false turns it off.
"""
@traceable(name="runPipeline", process_inputs=withoutInputs("hook"))
def runPipeline(prompt: str, target: str = DEFAULT_TARGET, hook: OrchestrationHooks | None = None,
                conversation: list[ChatMessage] | None = None, llm: bool = True,
                inputTokenRate: float | None = None,
                attachments: list[str] | None = None,
                freeResultShown: bool = False,
                forceOptimizer: bool = False,
                model: str | None = None) -> OrchestrationResult:
    conversation = conversation or []
    texts = [text for message in conversation for text in (message.content, message.prompt, *message.questions)]
    with redaction.session(prompt, *texts), countingFor(model), runBudget(RunBudget.start(RUN_DEADLINE_SECONDS,
                                                                                          RUN_MAX_CALLS,
                                                                                          RUN_MAX_COST_USD)):
        return runStages(prompt, target, hook, conversation, llm, inputTokenRate, attachments, freeResultShown,
                         forceOptimizer)


#runPipeline's steps, inside its redaction session
def runStages(prompt: str, target: str, hook: OrchestrationHooks | None, conversation: list[ChatMessage], llm: bool,
              inputTokenRate: float | None, attachments: list[str] | None, freeResultShown: bool,
              forceOptimizer: bool) -> OrchestrationResult:  # pylint: disable=too-many-arguments,too-many-positional-arguments

    # we do this so if we want to run it without hooks, we can!
    hook = hook or OrchestrationHooks()
    #With LangSmith tracing on (dev and evals only, see agents/observability/tracing.py), the backend's run_id links the trace to
    #its orchestration row in the DB
    addMetadata(target=target, llm=llm, freeResultShown=freeResultShown, forceOptimizer=forceOptimizer,
                dbRunId=getattr(hook, "run_id", None))

    #The free pass can't work a conversation in, so it's only used with the LLM. chatting: the person said something
    conversation = conversation if llm else []
    said = userMessages(conversation)
    chatting = bool(said)
    guided = guidedPrompt(prompt, conversation)

    promptTypes = detectPromptTypes(prompt)
    profile = combineProfiles(promptTypes)
    addMetadata(promptTypes=promptTypes)
    hook.savePromptTypes(promptTypes)

    hook.updateStage("auditing")
    auditResult = auditPrompt(prompt, target, skipChecks=profile.skipChecks, inputTokenRate=inputTokenRate)
    hook.saveAudit(auditResult)

    #Read with what the person said too, so a gap they filled isn't suggested as a question again
    #Attached files are material "fix this" can point to, so they aren't asked about either
    vagueness = findVagueness(guided, hasAttachments=bool(attachments))
    hook.saveVagueness(vagueness)

    if not profile.optimize:
        orchestrationResult = unchangedResult(prompt, auditResult, vagueness, promptTypes)
        orchestrationResult.optimizerSkipped = SKIP_TYPE
        if chatting:
            orchestrationResult.reply = REPLY_NOT_REWRITTEN
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    #The local edits (politeness and filler, repeated sentences, a requirement asked twice, wordy phrases) are free and
    #can't change the request. They're tried even when the audit found nothing, so a lone "Please" or a word-for-word
    #repeat too short for the audit's checks is still cut. In a conversation it's only the fallback, since it can't work in what the person said
    localResult = localRewrite(prompt, target, profile.skipChecks, requireClean=False)
    #Offered to the Optimizer as use_local_rewrite only when it saves enough, so a lone "Please" cut doesn't
    #talk it out of looking for more
    offeredLocal = localResult if localResult and not chatting and localSavesEnough(localResult) else None

    #The gate (auditGate) is passed in a conversation, where the Optimizer is always called to reply, and by
    #forceOptimizer. A prompt sent only for a look (nothing cuttable flagged) gets a shorter turn budget (MAX_TURNS_FOR_A_LOOK)
    onlyForALook = not chatting and not cuttableIssues(auditResult.issues)
    skipped = None if chatting or forceOptimizer else auditGate(auditResult)
    if skipped is None and not isEnglish(prompt):
        skipped = SKIP_NOT_ENGLISH
    optimizerRuns = skipped is None

    #A vague prompt the gate keeps from the Optimizer (short ones mostly: "Write a blog post.") is asked about with the
    #vagueness report's own questions, with no LLM call. ask_user only exists inside the Optimizer, so before this
    #these prompts came back unchanged with nothing asked (phase9: 29 of 33 missed "vague" cases never reached it).
    #Only when the person asked for the full pass (llm), so the free pass's result stays as it was
    if llm and not chatting and not optimizerRuns and vagueness.level == VAGUE_LEVEL and vagueness.questions:
        if localResult:
            localResult = recount(localResult, target)
            hook.updateStage("optimizing")
            hook.saveOptimization(localResult)
            orchestrationResult = acceptLocal(prompt, localResult, auditResult, [], vagueness, promptTypes, hook)
        else:
            orchestrationResult = unchangedResult(prompt, auditResult, vagueness, promptTypes)
        orchestrationResult.optimizerSkipped = skipped
        orchestrationResult.needsClarification = True
        orchestrationResult.questions = vagueness.questions[:MAX_ASKED_QUESTIONS]
        orchestrationResult.clarifications = clarificationsFor(prompt, vagueness, orchestrationResult.questions)
        orchestrationResult.reply = REPLY_ASKING
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    #The local rewrite is the whole rewrite, with no Optimizer or Validator call, when the Optimizer won't run, or when
    #it's finished (localIsFinished: nothing left that a rewrite can cut), however little it saved. One that leaves
    #cuttable issues is offered to the Optimizer when it saves enough, and is the fallback if no LLM rewrite passes
    if localResult and (not optimizerRuns
                        or not chatting and not forceOptimizer and localIsFinished(localResult, profile.skipChecks)):
        localResult = recount(localResult, target)
        hook.updateStage("optimizing")
        hook.saveOptimization(localResult)
        orchestrationResult = acceptLocal(prompt, localResult, auditResult, [], vagueness, promptTypes, hook)
        orchestrationResult.optimizerSkipped = skipped or SKIP_LOCAL_FINISHED
        if chatting:
            orchestrationResult.reply = REPLY_NOT_REWRITTEN
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    if not optimizerRuns:
        orchestrationResult = unchangedResult(prompt, auditResult, vagueness, promptTypes)
        orchestrationResult.optimizerSkipped = skipped
        if chatting:
            orchestrationResult.reply = REPLY_NOT_REWRITTEN
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    #Without the LLM - free result is the answer and the Optimizer pass is offered instead of run
    if not llm:
        if localResult:
            localResult = recount(localResult, target)
            hook.updateStage("optimizing")
            hook.saveOptimization(localResult)
            orchestrationResult = acceptLocal(prompt, localResult, auditResult, [], vagueness, promptTypes, hook)
        else:
            orchestrationResult = unchangedResult(prompt, auditResult, vagueness, promptTypes)
        orchestrationResult.canOptimizeFurther = True
        hook.finishJob(orchestrationResult)
        return orchestrationResult

    #The free result is shown while the Optimizer works (hooks.showDraft, the websocket's "draft" message), so the
    #person isn't left waiting on the LLM for what the local rewrite already did. Once they've seen it, it counts as
    #the free result they already have (step 2b). It's counted exactly here, since it's shown; the count is cached, so
    #the fallback below doesn't count it again
    if localResult and not chatting:
        localResult = recount(localResult, target)
        draft = acceptedResult(prompt, localResult, auditResult, [], vagueness, promptTypes)
        freeResultShown = hook.showDraft(draft) or freeResultShown

    #The bar a changed submission has to clear, the same as savesEnough; in a conversation only a rewrite longer than
    #the guided prompt is refused. After the free pass, it's counted on top of what the local rewrite already saved (step 2b)
    minTokensSaved = 0 if chatting else MIN_TOKENS_SAVED
    if freeResultShown and not chatting:
        offeredLocal = None
        if localResult:
            minTokensSaved += localSaving(localResult.originalPrompt, localResult.optimizedPrompt)[0]

    attempts: list[ValidationResult] = []
    error = None
    #Validates each submission inside the Optimizer's own tool loop, so a rejection goes back into the same
    #conversation and the Optimizer revises there (up to optimizer.MAX_VALIDATIONS reviews, MAX_TOOL_TURNS turns)
    submissionValidator = SubmissionValidator(prompt, target, profile.optimizerRules, hook, attempts,
                                              promptTypes=promptTypes, conversation=conversation)

    hook.updateStage("optimizing")
    try:
        #What to keep comes from the prompt alone: "don't cut the examples" in the chat is feedback for the
        #Optimizer, not a rule the prompt has to state
        optimizationResult = optimizePrompt(prompt, auditResult.issues, target,
                                            mustPreserve=buildMustPreserve(prompt),
                                            typeRules=profile.optimizerRules,
                                            localResult=offeredLocal,
                                            questions=vagueness.questions,
                                            maxQuestions=max(MAX_USER_TURNS - len(said), 0),
                                            conversation=conversation,
                                            checkAgainst=guided if chatting else None,
                                            savingAgainst=guided if chatting else None,
                                            minTokensSaved=minTokensSaved,
                                            minPercentSaved=0.0 if chatting else MIN_PERCENT_SAVED,
                                            validate=submissionValidator,
                                            onCall=hook.saveLLMCall,
                                            attachments=attachments,
                                            maxTurns=MAX_TURNS_FOR_A_LOOK if onlyForALook else MAX_TOOL_TURNS,
                                            refusalLimits=LOOK_REFUSAL_LIMITS if onlyForALook else None,
                                            findings=auditResult.findings,
                                            lessons=selectOptimizerLessons(prompt, promptTypes))
    except (APIError, ValidatorReplyError, BudgetExhausted) as apiError:
        agent = "Validator" if submissionValidator.apiFailed else "Optimizer"
        error = (f"Run budget used up: {apiError}" if isinstance(apiError, BudgetExhausted)
                 else f"{agent} call failed: {apiError}")
        logger.warning("%s, returning the original prompt", error)
        optimizationResult = None

    orchestrationResult = None
    if optimizationResult is not None:
        #Validated during the Optimizer's loop: the draft and its verdict are already saved and in attempts
        if (optimizationResult.action == "rewrite"
                and optimizationResult.optimizedPrompt in submissionValidator.accepted):
            orchestrationResult = acceptedResult(prompt, optimizationResult, auditResult, attempts, vagueness,
                                                 promptTypes)
            orchestrationResult.reply = plainReply(optimizationResult.reply)
        else:
            #The local rewrite it chose is shown, so it's counted exactly (it carries the local estimates)
            if optimizationResult.action == "local":
                optimizationResult = recount(optimizationResult, target)
            hook.saveOptimization(optimizationResult)
            #The Optimizer chose to ask: nothing is rewritten until the person answers
            if optimizationResult.action == "ask_user":
                orchestrationResult = unchangedResult(prompt, auditResult, vagueness, promptTypes, attempts)
                orchestrationResult.needsClarification = True
                orchestrationResult.questions = optimizationResult.questions
                orchestrationResult.clarifications = clarificationsFor(prompt, vagueness, optimizationResult.questions)
                orchestrationResult.reply = plainReply(optimizationResult.reply)
            #The Optimizer chose the local rewrite, which can't change the request: no Validator call
            elif optimizationResult.action == "local":
                orchestrationResult = acceptLocal(prompt, optimizationResult, auditResult, attempts,
                                                  vagueness, promptTypes, hook)
                orchestrationResult.reply = plainReply(optimizationResult.reply)
            #A changed rewrite the Validator never passed is never sent. optimizePrompt only returns a changed one
            #once validate accepts it, so this means a caller broke that contract
            elif optimizationResult.optimizedPrompt != prompt:
                logger.warning("The Optimizer returned a rewrite that wasn't validated, keeping the original")

    #No LLM rewrite passed (or an API call failed), so it fails closed: the local rewrite still saves tokens without
    #changing the request, otherwise the prompt goes back as is. The Optimizer's reply is kept only when it left
    #the prompt unchanged on purpose (no edits), since then it already says why
    keptOnPurpose = (optimizationResult is not None and optimizationResult.action == "rewrite"
                     and optimizationResult.optimizedPrompt == prompt and optimizationResult.reply)
    if orchestrationResult is None and localResult:
        localResult = recount(localResult, target)
        hook.saveOptimization(localResult)
        orchestrationResult = acceptLocal(prompt, localResult, auditResult, attempts, vagueness,
                                          promptTypes, hook, error)
        if chatting:
            orchestrationResult.reply = (REPLY_FAILED if error else plainReply(optimizationResult.reply) if keptOnPurpose
                                         else REPLY_ONLY_TRIMMED)
    elif orchestrationResult is None:
        orchestrationResult = unchangedResult(prompt, auditResult, vagueness, promptTypes, attempts, error)
        if chatting:
            orchestrationResult.reply = (REPLY_FAILED if error else plainReply(optimizationResult.reply) if keptOnPurpose
                                         else REPLY_NOT_APPLIED)
    hook.finishJob(orchestrationResult)
    return orchestrationResult

"""
* @brief Holds the Optimizer's chat reply to the ASD-STE100 style its instructions ask for, whatever it wrote.
* @post
* 1. Courtesy that opens it ("Thanks for the answers!", "Got it:", "Great,") is cut, as often as it repeats.
* 2. At most MAX_REPLY_SENTENCES sentences are kept, with whitespace collapsed and the first letter capitalized.
* 3. A reply that is only courtesy comes back as it was (trimmed), so the chat never goes blank.
"""
def plainReply(reply: str) -> str:
    text = " ".join(reply.split())
    trimmed = text
    while (cut := REPLY_COURTESY_RE.sub("", trimmed, count=1)) != trimmed:
        trimmed = cut
    if not trimmed:
        return text
    sentences = REPLY_SENTENCE_END_RE.split(trimmed)
    kept = " ".join(sentences[:MAX_REPLY_SENTENCES])
    return kept[:1].upper() + kept[1:]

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
