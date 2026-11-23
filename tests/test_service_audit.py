"""
Tests for saving an audit (backend/service/audit.py): the audit row first,
then one row per issue linked to it.
"""
from agents.audit.auditor import AuditResult
from service import audit as service

# pylint: disable=redefined-outer-name,unused-argument  # pytest fixtures


def record_saves(monkeypatch):
    """Stubs the audit and issue inserts and returns the issue rows saved."""
    issues = []
    monkeypatch.setattr(service, "create_audit", lambda db, row: [{"audit_id": 5}])
    monkeypatch.setattr(service, "create_audit_issues", lambda db, rows: issues.extend(rows))
    return issues


# Each issue is saved with the id of the audit it belongs to
def test_audit_issues_are_saved_with_their_audit(monkeypatch):
    issues = record_saves(monkeypatch)
    audit = AuditResult(token_count=10, localTokenCount=10, estimatedCost=0.01, issues=["filler", "vague"])
    assert service.save_audit(None, "user_me", 7, audit) == {"audit_id": 5}
    assert [(row.audit_id, row.issue_type, row.user_id) for row in issues] == [
        (5, "filler", "user_me"), (5, "vague", "user_me")]


# An audit with no issues saves no issue rows
def test_audit_without_issues_saves_no_issues(monkeypatch):
    issues = record_saves(monkeypatch)
    service.save_audit(None, "user_me", 7, AuditResult(token_count=10, localTokenCount=10, estimatedCost=0.01))
    assert not issues
