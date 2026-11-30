"""Audit-only requests must stop after the Auditor and never write to Supabase."""

import pytest

import routes.audit_only as audit_routes
import routes.orchestrator as orchestrator_routes
from agents.analysis.prompt_types import combineProfiles
from agents.audit.auditor import AuditResult
from conftest import bearer, make_token

URL = "/orchestrator/audit"


@pytest.fixture
def auditor(monkeypatch):
    calls = []

    def audit(prompt, target, skipChecks):
        calls.append((prompt, target, skipChecks))
        return AuditResult(token_count=25, localTokenCount=25, estimatedCost=0.000075,
                           severity="Medium", issues=["Removable filler"])

    def must_not_run(**_kwargs):
        pytest.fail("An audit-only request started the orchestration pipeline")

    monkeypatch.setattr(audit_routes, "auditPrompt", audit)
    monkeypatch.setattr(orchestrator_routes, "RunOrchestrator", must_not_run)
    return calls


@pytest.mark.parametrize("target", ["chatgpt", "claude"])
def test_runs_only_the_auditor_with_the_pipeline_type_profile(client, db, user_clients, auditor, target):
    prompt = "Write a Python function that validates JSON."
    response = client.post(URL, headers=bearer(make_token()), json={"prompt": prompt, "target": target})
    assert response.status_code == 200
    result = response.json()
    assert result["auditResult"] == {
        "token_count": 25, "localTokenCount": 25, "estimatedCost": 0.000075,
        "severity": "Medium", "issues": ["Removable filler"], "findings": [], "removableTokens": 0,
    }
    assert "code" in result["promptTypes"]
    assert auditor == [(prompt, target, combineProfiles(result["promptTypes"]).skipChecks)]
    assert set(result) == {"auditResult", "promptTypes"}
    assert not db.calls
    assert not user_clients


@pytest.mark.parametrize("token", [None, "not-a-token", make_token(exp=0)])
def test_requires_a_valid_clerk_session_before_auditing(client, db, auditor, token):
    headers = bearer(token) if token is not None else {}
    response = client.post(URL, headers=headers, json={"prompt": "Hello", "target": "chatgpt"})
    assert response.status_code == 401
    assert not auditor
    assert not db.calls


@pytest.mark.parametrize("body", [
    {"prompt": "", "target": "chatgpt"},
    {"prompt": " \n\t", "target": "chatgpt"},
    {"prompt": "a" * 20_001, "target": "chatgpt"},
    {"prompt": "Hello", "target": "unknown"},
    {"prompt": "Hello", "target": "chatgpt", "optimizeFurther": True},
])
def test_rejects_invalid_requests_without_starting_any_agent(client, db, auditor, body):
    response = client.post(URL, headers=bearer(make_token()), json=body)
    assert response.status_code == 422
    assert not auditor
    assert not db.calls


def test_failure_returns_no_partial_or_fabricated_result(client, db, monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(audit_routes, "auditPrompt", fail)
    response = client.post(URL, headers=bearer(make_token()), json={"prompt": "Hello", "target": "chatgpt"})
    assert response.status_code == 500
    assert "secret internal detail" not in response.text
    assert "auditResult" not in response.json()
    assert not db.calls
