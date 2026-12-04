"""
Offline tests for how the backend's RunOrchestrator saves LLM calls and links each validation to its Validator call.
conftest.py puts backend/ on the path.
"""
import pytest
import repository.client
from service import orchestrator as service
from agents.llm.calls import LLMCall, runApiKey
from agents.rewrite.optimizer import OptimizationResult
from agents.validate.validator import ValidationResult
from schema.context import ContextCreate

VALIDATOR_CALL = LLMCall(agent="validator", model="claude-haiku-5-5", inputTokens=300, outputTokens=40,
                         cacheReadTokens=250, cacheWriteTokens=0, cost=0.00005, latencyMs=900)


def optimization(text="Write a poem."):
    return OptimizationResult(originalPrompt="Please write a poem.", optimizedPrompt=text, originalTokens=6,
                              optimizedTokens=4, tokensSaved=2, percentSaved=33.3)

def validation(passed=True):
    return ValidationResult(originalPrompt="Please write a poem.", optimizedPrompt="Write a poem.",
                            qualityScore=9 if passed else 4, passed=passed, reasoning="ok")

#A RunOrchestrator for run 7 whose inserts are recorded as (table, row) and get ids 1, 2, 3... in order
@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(repository.client, "create_client", lambda *args, **kwargs: object())
    repository.client.get_supabase.cache_clear()
    saved = []
    def recorder(table, idKey):
        def insert(db, row):
            saved.append((table, row))
            return [{idKey: len(saved)}]
        return insert
    monkeypatch.setattr(service, "create_llm_call", recorder("llm_call", "call_id"))
    monkeypatch.setattr(service, "create_validation", recorder("validation", "validation_id"))
    monkeypatch.setattr(service, "create_optimized_prompt", recorder("optimized_prompt", "optimized_prompt_id"))
    runner = service.RunOrchestrator(user_id="user_me", prompt="Please write a poem.", target="claude")
    runner.run_id = 7
    yield runner, saved
    repository.client.get_supabase.cache_clear()

#An LLM call is saved under the run and the user, with its tokens (cache reads and writes too), cost and latency
def test_saveLLMCall_inserts_row(run):
    runner, saved = run
    runner.saveLLMCall(VALIDATOR_CALL)
    [(table, row)] = saved
    assert table == "llm_call"
    assert row.model_dump() == {
        "run_id": 7, "user_id": "user_me", "agent": "validator", "model": "claude-haiku-5-5",
        "input_tokens": 300, "output_tokens": 40, "cache_read_tokens": 250, "cache_write_tokens": 0,
        "cost": 0.00005, "latency_ms": 900,
        "succeeded": True, "error_message": None,
    }

#The validation saved after a Validator call links to it; one saved after the next optimization
#with no Validator call (a filler-only edit) doesn't
def test_validation_links_to_its_validator_call(run):
    runner, saved = run
    runner.saveOptimization(optimization())
    runner.saveLLMCall(VALIDATOR_CALL)
    runner.saveValidation(validation(passed=False))
    runner.saveOptimization(optimization("Write a sea poem."))
    runner.saveValidation(validation())

    validations = [row for table, row in saved if table == "validation"]
    assert [row.llm_call_id for row in validations] == [2, None]

#Optimizer calls and failed Validator calls are saved, but no validation links to them
def test_failed_or_optimizer_calls_are_not_linked(run):
    runner, saved = run
    runner.saveLLMCall(LLMCall(agent="optimizer", model="claude-haiku-5-5", inputTokens=500, outputTokens=60))
    runner.saveOptimization(optimization())
    runner.saveLLMCall(LLMCall(agent="validator", model="claude-haiku-5-5", succeeded=False, error="timeout"))
    runner.saveValidation(validation())

    assert [table for table, _ in saved] == ["llm_call", "optimized_prompt", "llm_call", "validation"]
    assert saved[2][1].error_message == "timeout" and saved[2][1].succeeded is False
    assert saved[3][1].llm_call_id is None


def failing(*args, **kwargs):
    raise RuntimeError("Database error: connection reset")

def finished(prompt="Please write a poem."):
    return service.OrchestrationResult(originalPrompt=prompt, finalPrompt="Write a poem.", wasOptimized=True,
                                       auditResult=None)

#A save that fails is counted and logged, never raised, and nothing saved after it links to a row that isn't there
def test_failed_saves_dont_fail_the_run_or_mislink(run, monkeypatch):
    runner, saved = run
    runner.saveOptimization(optimization())
    monkeypatch.setattr(service, "create_llm_call", failing)
    runner.saveLLMCall(VALIDATOR_CALL)
    runner.saveValidation(validation(passed=False))
    monkeypatch.setattr(service, "create_optimized_prompt", failing)
    runner.saveOptimization(optimization("Write a sea poem."))
    runner.saveValidation(validation())

    #the Validator call, the second draft, and the second verdict (a validation needs its draft's row)
    assert runner.failed_saves == 3
    validations = [row for table, row in saved if table == "validation"]
    #the first verdict is saved without its Validator call; the second isn't pinned on the first draft
    assert [(row.optimized_prompt_id, row.llm_call_id) for row in validations] == [(1, None)]
    assert runner.final_optimized_prompt_id is None

#The person hears about each stage before the database is written, and a failed status write doesn't stop the run.
#A closed socket (on_stage raising) still stops it, so a cancelled run doesn't keep spending the person's key
def test_updateStage_tells_the_person_first(run, monkeypatch):
    runner, _saved = run
    order = []
    monkeypatch.setattr(service, "update_orchestration_status", lambda db, runId, status: order.append(f"db {status}"))
    runner.on_stage = lambda status: order.append(f"sent {status}")
    runner.updateStage("auditing")
    assert order == ["sent auditing", "db auditing"]

    monkeypatch.setattr(service, "update_orchestration_status", failing)
    runner.updateStage("optimizing")
    assert runner.failed_saves == 1 and runner.status == "optimizing"

    def closed(status):
        raise RuntimeError("websocket closed")
    runner.on_stage = closed
    with pytest.raises(RuntimeError):
        runner.updateStage("validating")

#With the database failing on every write after the run's row, the pipeline's result still comes back
def test_execute_returns_the_result_when_history_writes_fail(run, monkeypatch):
    runner, _saved = run
    monkeypatch.setattr(service, "create_prompt", lambda db, row: [{"prompt_id": 1}])
    monkeypatch.setattr(service, "create_orchestration", lambda db, row: [{"run_id": 7}])
    for name in ("update_orchestration_status", "save_audit", "create_llm_call", "create_optimized_prompt",
                 "create_validation", "update_orchestration"):
        monkeypatch.setattr(service, name, failing)
    def pipeline(prompt, target, hook, **kwargs):
        hook.updateStage("optimizing")
        hook.saveOptimization(optimization())
        hook.saveLLMCall(VALIDATOR_CALL)
        hook.saveValidation(validation())
        result = finished(prompt)
        hook.finishJob(result)
        return result
    monkeypatch.setattr(service, "runPipeline", pipeline)
    assert runner.execute().finalPrompt == "Write a poem."
    #the status, the draft, the Validator call, the verdict and the finished run
    assert runner.failed_saves == 5

#The pipeline is told each attached file's uploaded name, or the stored file's name when the extension sent none
def test_attachmentNames(run):
    runner, _ = run
    runner.context = [ContextCreate(type="file", file_link="user_me/1.py", metadata={"name": " app.py "}),
                      ContextCreate(type="file", file_link="user_me/2.txt"),
                      ContextCreate(type="file", file_link="user_me/3.md", metadata={"name": 7})]
    assert service._attachmentNames(runner.context) == ["app.py", "2.txt", "3.md"]

#The user's key is in place while the pipeline runs and cleared afterwards, even when the run fails
@pytest.mark.parametrize("fails", [False, True])
def test_api_key_only_applies_during_the_run(run, monkeypatch, fails):
    runner, _saved = run
    runner.api_key = "sk-ant-user"
    monkeypatch.setattr(service, "create_prompt", lambda db, row: [{"prompt_id": 1}])
    monkeypatch.setattr(service, "create_orchestration", lambda db, row: [{"run_id": 7}])
    monkeypatch.setattr(service, "update_orchestration", lambda *args: None)
    seen = []
    def pipeline(*args, **kwargs):
        seen.append(runApiKey.get())
        if fails:
            raise ValueError("the run failed")
        return finished()
    monkeypatch.setattr(service, "runPipeline", pipeline)

    if fails:
        with pytest.raises(RuntimeError):
            runner.execute()
    else:
        runner.execute()
    assert seen == ["sk-ant-user"]
    assert runApiKey.get() is None


#Stubs the saving steps and the pipeline, and records which ones ran; existing holds the files in storage
def stubRun(monkeypatch, existing=("user_me/a.pdf",)):
    ran = []
    monkeypatch.setattr("service.context.context_file_exists", lambda db, path: path in existing)
    monkeypatch.setattr(service, "create_prompt", lambda db, row: ran.append("prompt") or [{"prompt_id": 1}])
    monkeypatch.setattr(service, "create_contexts", lambda db, rows: ran.append("context"))
    monkeypatch.setattr(service, "create_orchestration", lambda db, row: ran.append("run") or [{"run_id": 7}])
    monkeypatch.setattr(service, "runPipeline", lambda *args, **kwargs: ran.append("pipeline") or finished())
    return ran

def attach(runner, path):
    runner.context = [ContextCreate(type="file", file_link=path)]

#A file in another user's folder stops the run before anything is saved
def test_context_from_another_user_is_rejected(run, monkeypatch):
    runner, _saved = run
    ran = stubRun(monkeypatch, existing=("victim/a.pdf",))
    attach(runner, "victim/a.pdf")
    with pytest.raises(Exception, match="not your file"):
        runner.execute()
    assert not ran

#Paths that aren't "user/file" (like a ../ trick) stop the run before anything is saved
@pytest.mark.parametrize("path", ["user_me/../victim/a.pdf", "a.pdf", "user_me/sub/a.pdf"])
def test_context_with_bad_path_is_rejected(run, monkeypatch, path):
    runner, _saved = run
    ran = stubRun(monkeypatch)
    attach(runner, path)
    with pytest.raises(Exception, match="not a valid file link"):
        runner.execute()
    assert not ran

#A file that isn't in storage stops the run before anything is saved
def test_missing_context_file_is_rejected(run, monkeypatch):
    runner, _saved = run
    ran = stubRun(monkeypatch, existing=())
    attach(runner, "user_me/a.pdf")
    with pytest.raises(Exception, match="doesn't even exist"):
        runner.execute()
    assert not ran

#The user's own file that exists lets the run go ahead
def test_own_context_file_is_accepted(run, monkeypatch):
    runner, _saved = run
    ran = stubRun(monkeypatch)
    attach(runner, "user_me/a.pdf")
    runner.execute()
    assert ran == ["prompt", "context", "run", "pipeline"]


#With defer_saves, nothing is written while the run goes on: the saves wait for flush(), which writes them in the
#order they happened, so every link (verdict -> draft, verdict -> Validator call, run -> final draft) is the same
def test_deferred_saves_wait_for_flush_and_keep_their_links(run, monkeypatch):
    runner, saved = run
    runner.defer_saves = True
    statuses = []
    monkeypatch.setattr(service, "update_orchestration_status", lambda db, runId, status: statuses.append(status))
    finishedRows = []
    monkeypatch.setattr(service, "update_orchestration", lambda db, runId, row: finishedRows.append(row) or [{}])
    runner.updateStage("optimizing")
    runner.saveOptimization(optimization())
    runner.saveLLMCall(VALIDATOR_CALL)
    runner.saveValidation(validation(passed=False))
    runner.saveOptimization(optimization("Write a sea poem."))
    runner.saveValidation(validation())
    runner.finishJob(finished())
    assert saved == [] and finishedRows == [] and len(runner.pending) == 6

    runner.flush()
    assert [table for table, _ in saved] == ["optimized_prompt", "llm_call", "validation", "optimized_prompt",
                                             "validation"]
    validations = [row for table, row in saved if table == "validation"]
    assert [(row.optimized_prompt_id, row.llm_call_id) for row in validations] == [(1, 2), (4, None)]
    #the second draft links back to the verdict that rejected the first, and the run to the draft that passed
    assert saved[3][1].feedback_validation_id == 3
    [finishedRow] = finishedRows
    assert finishedRow.final_optimized_prompt_id == 4
    #stages are only sent to the person; the final status is written by finishJob
    assert statuses == []
    assert runner.pending == []

#A run that fails part-way still saves what it did, and then the failure, at the stage it reached
def test_deferred_saves_are_written_when_the_run_fails(run, monkeypatch):
    runner, saved = run
    runner.defer_saves = True
    monkeypatch.setattr(service, "create_prompt", lambda db, row: [{"prompt_id": 1}])
    monkeypatch.setattr(service, "create_orchestration", lambda db, row: [{"run_id": 7}])
    failures = []
    monkeypatch.setattr(service, "update_orchestration", lambda db, runId, row: failures.append(row) or [{}])
    def pipeline(prompt, target, hook, **kwargs):
        hook.updateStage("validating")
        hook.saveLLMCall(VALIDATOR_CALL)
        raise ValueError("the run failed")
    monkeypatch.setattr(service, "runPipeline", pipeline)
    with pytest.raises(RuntimeError):
        runner.execute()
    assert [table for table, _ in saved] == ["llm_call"]
    assert [(row.status, row.error_stage) for row in failures] == [("failed", "validating")]

#The free result reaches the person through on_draft, and the pipeline is told whether it did
def test_showDraft(run):
    runner, _ = run
    assert runner.showDraft(finished()) is False
    shown = []
    runner.on_draft = shown.append
    assert runner.showDraft(finished()) is True and len(shown) == 1

#The pipeline decides whether the free result was shown (by the draft): the backend no longer claims it was
def test_execute_leaves_freeResultShown_to_the_pipeline(run, monkeypatch):
    runner, _ = run
    runner.llm = True
    monkeypatch.setattr(service, "create_prompt", lambda db, row: [{"prompt_id": 1}])
    monkeypatch.setattr(service, "create_orchestration", lambda db, row: [{"run_id": 7}])
    seen = {}
    monkeypatch.setattr(service, "runPipeline", lambda *args, **kwargs: seen.update(kwargs) or finished())
    runner.execute()
    assert "freeResultShown" not in seen and seen["llm"] is True


#The model the extension read off the page goes to the pipeline, which counts and prices with it
def test_execute_passes_the_model_to_the_pipeline(run, monkeypatch):
    runner, _ = run
    runner.model = "claude-opus-5-5"
    monkeypatch.setattr(service, "create_prompt", lambda db, row: [{"prompt_id": 1}])
    monkeypatch.setattr(service, "create_orchestration", lambda db, row: [{"run_id": 7}])
    seen = {}
    monkeypatch.setattr(service, "runPipeline", lambda *args, **kwargs: seen.update(kwargs) or finished())
    runner.execute()
    assert seen["model"] == "claude-opus-5-5"
