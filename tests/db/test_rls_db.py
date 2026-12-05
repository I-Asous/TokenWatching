"""
Row-level security for real: test user B's rows are saved in the test database, then user A calls the real API
with a real Clerk token. A must never see, or delete, B's rows, and B must still see them.
"""
import pytest

from repository import (audit as audit_repo, context as context_repo, optimized_prompts as optimized_repo,
                        orchestration as run_repo, prompts as prompt_repo, validation as validation_repo)
from schema.audit import AuditInsert
from schema.context import ContextInsert
from schema.optimized_prompts import OptimizedPromptInsert
from schema.orchestration import OrchestrationInsert
from schema.prompts import PromptInsert
from schema.validation import ValidationInsert

# pylint: disable=redefined-outer-name  # pytest fixtures

pytestmark = pytest.mark.db


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# One row in every table for user B, saved with the secret-key client; returns the ids
@pytest.fixture
def b_rows(test_db, users):
    user_id = users["b"][0]
    [prompt] = prompt_repo.create_prompt(test_db, PromptInsert(user_id=user_id, txt_prompt="B's secret prompt",
                                                               target="chatgpt"))
    prompt_id = prompt["prompt_id"]
    [run] = run_repo.create_orchestration(test_db, OrchestrationInsert(user_id=user_id, prompt_id=prompt_id))
    [draft] = optimized_repo.create_optimized_prompt(test_db, OptimizedPromptInsert(
        user_id=user_id, run_id=run["run_id"], txt_prompt="B's rewrite", tokens=3, tokens_saved=1, percent_saved=25))
    validation_repo.create_validation(test_db, ValidationInsert(
        user_id=user_id, optimized_prompt_id=draft["optimized_prompt_id"], score=9, passed=True, reasoning="ok"))
    audit_repo.create_audit(test_db, AuditInsert(user_id=user_id, run_id=run["run_id"], token_count=5,
                                                 estimated_cost=0.0001, severity="Low"))
    context_repo.create_contexts(test_db, [ContextInsert(user_id=user_id, prompt_id=prompt_id, type="file",
                                                         file_link=f"{user_id}/1.pdf")])
    return {"prompt_id": prompt_id, "optimized_prompt_id": draft["optimized_prompt_id"]}


# B's own token sees B's prompt, so the rows really exist and RLS isn't just hiding everything
def test_owner_sees_their_prompt(api, token_for, b_rows):
    response = api.get("/prompts", headers=bearer(token_for("b")))
    assert response.status_code == 200
    assert b_rows["prompt_id"] in [row["prompt_id"] for row in response.json()]


# A's prompt list and lookups never include B's prompt
def test_other_user_cannot_see_prompts(api, token_for, b_rows):
    headers = bearer(token_for("a"))
    listed = api.get("/prompts", headers=headers).json()
    assert b_rows["prompt_id"] not in [row["prompt_id"] for row in listed]
    assert api.get(f"/prompts/{b_rows['prompt_id']}", headers=headers).status_code == 404


# Every other data route also comes back without B's rows for A
@pytest.mark.parametrize("path", [
    "/optimized-prompts",
    "/prompt-w-optimized",
    "/contexts?prompt_id={prompt_id}",
    "/audits?prompt_id={prompt_id}",
    "/validations?optimized_prompt_id={optimized_prompt_id}",
])
def test_other_user_cannot_see_related_rows(api, token_for, users, b_rows, path):
    response = api.get(path.format(**b_rows), headers=bearer(token_for("a")))
    assert response.status_code == 200
    assert users["b"][0] not in response.text


# A deleting B's prompt changes nothing
def test_other_user_cannot_delete_a_prompt(api, token_for, test_db, b_rows):
    api.delete(f"/prompts/{b_rows['prompt_id']}", headers=bearer(token_for("a")))
    assert prompt_repo.get_user_input_prompt(test_db, b_rows["prompt_id"]) is not None


# A prompt A saves is A's, even when the body names B
def test_saved_prompt_belongs_to_the_token_user(api, token_for, users):
    body = {"txt_prompt": "Mine", "target": "chatgpt", "user_id": users["b"][0]}
    response = api.post("/prompts", json=body, headers=bearer(token_for("a")))
    assert response.status_code == 201
    assert response.json()[0]["user_id"] == users["a"][0]


# Without a valid token the data routes refuse before reaching the database
@pytest.mark.parametrize("headers", [{}, bearer("not-a-jwt")], ids=["none", "garbage"])
def test_bad_token_is_refused(api, headers):
    assert api.get("/prompts", headers=headers).status_code in (401, 403)
