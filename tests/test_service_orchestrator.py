"""
Offline tests for how the backend's RunOrchestrator saves LLM calls and links each validation to its Validator call.
conftest.py puts backend/ on the path.
"""
import pytest
import repository.client
from service import orchestrator as service
from agents.llm_calls import LLMCall, runApiKey
from agents.optimizer import OptimizationResult
from agents.validator import ValidationResult
from schema.context import ContextCreate

VALIDATOR_CALL = LLMCall(agent="validator", model="claude-haiku-5-5", inputTokens=300, outputTokens=40,
                         cost=0.00005, latencyMs=900)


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

#An LLM call is saved under the run and the user, with its tokens, cost and latency
def test_saveLLMCall_inserts_row(run):
    runner, saved = run
    runner.saveLLMCall(VALIDATOR_CALL)
    [(table, row)] = saved
    assert table == "llm_call"
    assert row.model_dump() == {
        "run_id": 7, "user_id": "user_me", "agent": "validator", "model": "claude-haiku-5-5",
        "input_tokens": 300, "output_tokens": 40, "cost": 0.00005, "latency_ms": 900,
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
    monkeypatch.setattr(service, "context_file_exists", lambda db, path: path in existing)
    monkeypatch.setattr(service, "create_prompt", lambda db, row: ran.append("prompt") or [{"prompt_id": 1}])
    monkeypatch.setattr(service, "create_contexts", lambda db, rows: ran.append("context"))
    monkeypatch.setattr(service, "create_orchestration", lambda db, row: ran.append("run") or [{"run_id": 7}])
    monkeypatch.setattr(service, "runPipeline", lambda *args, **kwargs: ran.append("pipeline"))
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
