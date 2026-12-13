"""
The full free run (no Claude calls, target chatgpt) saving its history into the real test database.
"""
import pytest

from service.orchestrator import RunOrchestrator

pytestmark = pytest.mark.db

PADDED = "Hi there! Could you please kindly write me a short poem about cats? Thank you so much!"


# A free run through the real API saves A's prompt, a finished run and its audit
def test_free_run_saves_its_history(api, token_for, test_db, users):
    user_id = users["a"][0]
    response = api.post("/orchestrator", json={"prompt": PADDED, "target": "chatgpt"},
                        headers={"Authorization": f"Bearer {token_for('a')}"})
    assert response.status_code == 200
    [prompt] = test_db.table("prompt").select("*").eq("user_id", user_id).execute().data
    [run] = test_db.table("orchestration").select("*").eq("prompt_id", prompt["prompt_id"]).execute().data
    audits = test_db.table("audit").select("*").eq("run_id", run["run_id"]).execute().data
    assert prompt["txt_prompt"] == PADDED
    assert run["status"] not in ("pending", "failed") and run["user_id"] == user_id
    assert len(audits) == 1


# Every history row of a free run fits the real tables (a failed save is only logged, so check the count)
def test_free_run_has_no_failed_saves(test_db, users):  # pylint: disable=unused-argument
    runner = RunOrchestrator(user_id=users["a"][0], prompt=PADDED, target="chatgpt")
    runner.execute()
    assert runner.failed_saves == 0
