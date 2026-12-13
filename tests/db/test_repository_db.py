"""
The backend's repository functions against the real test database (secret-key client, so no RLS here):
every insert must fit the real tables' columns, types and foreign keys.
"""
import pytest

from repository import (audit as audit_repo, audit_issue as issue_repo, context as context_repo,
                        llm_call as call_repo, optimized_prompts as optimized_repo, orchestration as run_repo,
                        prompt_w_optimized as joined_repo, prompts as prompt_repo, validation as validation_repo)
from schema.audit import AuditInsert
from schema.audit_issue import AuditIssueInsert
from schema.context import ContextInsert
from schema.llm_call import LlmCallInsert
from schema.optimized_prompts import OptimizedPromptInsert
from schema.orchestration import OrchestrationInsert, OrchestrationUpdate
from schema.prompts import PromptInsert
from schema.validation import ValidationInsert

# pylint: disable=redefined-outer-name  # pytest fixtures

pytestmark = pytest.mark.db


# A saved prompt and run for test user A, as (user_id, prompt_id, run_id)
@pytest.fixture
def run(test_db, users):
    user_id = users["a"][0]
    [prompt] = prompt_repo.create_prompt(test_db, PromptInsert(user_id=user_id, txt_prompt="Write a poem.",
                                                               target="chatgpt"))
    [saved] = run_repo.create_orchestration(test_db, OrchestrationInsert(user_id=user_id,
                                                                         prompt_id=prompt["prompt_id"]))
    return user_id, prompt["prompt_id"], saved["run_id"]


# A saved prompt reads back the same, and is gone after it's deleted
def test_prompt_round_trip(test_db, users):
    user_id = users["a"][0]
    [saved] = prompt_repo.create_prompt(test_db, PromptInsert(user_id=user_id, txt_prompt="Hi", target="claude"))
    read = prompt_repo.get_user_input_prompt(test_db, saved["prompt_id"])
    assert (read["user_id"], read["txt_prompt"], read["target"]) == (user_id, "Hi", "claude")
    prompt_repo.delete_prompt(test_db, saved["prompt_id"])
    assert prompt_repo.get_user_input_prompt(test_db, saved["prompt_id"]) is None


# A run starts pending, takes status updates, and saves how it finished
def test_orchestration_status_and_finish(test_db, run):
    _user_id, _prompt_id, run_id = run
    run_repo.update_orchestration_status(test_db, run_id, "auditing")
    assert run_repo.get_orchestration(test_db, run_id)["status"] == "auditing"
    run_repo.update_orchestration(test_db, run_id, OrchestrationUpdate(status="failed", error_stage="optimizing",
                                                                       error_message="timeout"))
    saved = run_repo.get_orchestration(test_db, run_id)
    assert (saved["status"], saved["error_stage"], saved["error_message"]) == ("failed", "optimizing", "timeout")


# An LLM call, the rewrite it made, and the verdict on it save with their links
def test_llm_call_optimization_and_validation_link_up(test_db, run):
    user_id, _prompt_id, run_id = run
    [call] = call_repo.create_llm_call(test_db, LlmCallInsert(user_id=user_id, run_id=run_id, agent="validator",
                                                              model="claude-haiku-5-5", input_tokens=300,
                                                              output_tokens=40, cost=0.00005, succeeded=True))
    [draft] = optimized_repo.create_optimized_prompt(test_db, OptimizedPromptInsert(
        user_id=user_id, run_id=run_id, txt_prompt="Write a poem.", tokens=4, tokens_saved=2, percent_saved=33.3,
        changes=["cut filler"]))
    validation_repo.create_validation(test_db, ValidationInsert(
        user_id=user_id, optimized_prompt_id=draft["optimized_prompt_id"], llm_call_id=call["call_id"], score=9,
        passed=True, reasoning="same request"))
    [verdict] = validation_repo.get_optimized_prompt_validations(test_db, draft["optimized_prompt_id"])
    assert (verdict["llm_call_id"], verdict["passed"]) == (call["call_id"], True)
    assert draft["changes"] == ["cut filler"]


# An audit and its issues save under the run
def test_audit_with_issues(test_db, run):
    user_id, _prompt_id, run_id = run
    [audit] = audit_repo.create_audit(test_db, AuditInsert(user_id=user_id, run_id=run_id, token_count=20,
                                                           estimated_cost=0.0001, severity="Medium"))
    issue_repo.create_audit_issues(test_db, [AuditIssueInsert(user_id=user_id, audit_id=audit["audit_id"],
                                                              issue_type=kind) for kind in ("filler", "politeness")])
    issues = issue_repo.get_audit_issues(test_db, audit["audit_id"])
    assert sorted(issue["issue_type"] for issue in issues) == ["filler", "politeness"]


# Attached files save under their prompt
def test_contexts_save_under_the_prompt(test_db, run):
    user_id, prompt_id, _run_id = run
    context_repo.create_contexts(test_db, [ContextInsert(user_id=user_id, prompt_id=prompt_id, type="file",
                                                         file_link=f"{user_id}/1.pdf", metadata={"name": "a.pdf"})])
    [saved] = context_repo.get_user_prompt_contexts(test_db, prompt_id)
    assert (saved["file_link"], saved["metadata"]) == (f"{user_id}/1.pdf", {"name": "a.pdf"})


# The prompt_with_optimized view joins a prompt to its rewrite
def test_prompt_with_optimized_view(test_db, run):
    user_id, prompt_id, run_id = run
    [draft] = optimized_repo.create_optimized_prompt(test_db, OptimizedPromptInsert(
        user_id=user_id, run_id=run_id, txt_prompt="Poem.", tokens=2, tokens_saved=2, percent_saved=50))
    run_repo.update_orchestration(test_db, run_id, OrchestrationUpdate(
        status="done", final_optimized_prompt_id=draft["optimized_prompt_id"]))
    rows = joined_repo.get_user_prompt_w_optimized(test_db, prompt_id)
    assert [(row["org_prompt_txt"], row["optimized_prompt_txt"]) for row in rows] == [("Write a poem.", "Poem.")]
