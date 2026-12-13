"""
Fixtures for the real-database tests: the backend pointed at the Supabase test project, two real Clerk test users,
and a cleanup that deletes their rows after every test.
"""
import os
import secrets

import httpx
import pytest
from fastapi.testclient import TestClient

import main as backend_main
from repository.client import get_supabase

# pylint: disable=redefined-outer-name  # pytest fixtures

CLERK_API = "https://api.clerk.com/v1"
TEST_EMAILS = {"a": "tw-test-a+clerk_test@example.com", "b": "tw-test-b+clerk_test@example.com"}
NEEDED = ("TEST_SUPABASE_URL", "TEST_SUPABASE_KEY", "TEST_SUPABASE_PUB_KEY", "CLERK_SECRET_KEY")


# Points the backend at the test project for the whole run, and refuses to run against the shared database
@pytest.fixture(scope="session")
def test_db():
    missing = [name for name in NEEDED if not os.getenv(name)]
    if missing:
        pytest.skip(f"real-database tests need {', '.join(missing)} in .env")
    if os.environ["TEST_SUPABASE_URL"] == os.getenv("SUPABASE_URL"):
        pytest.exit("TEST_SUPABASE_URL is the shared database: the db tests only run against the test project")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SUPABASE_URL", os.environ["TEST_SUPABASE_URL"])
        patch.setenv("SUPABASE_KEY", os.environ["TEST_SUPABASE_KEY"])
        patch.setenv("SUPABASE_PUB_KEY", os.environ["TEST_SUPABASE_PUB_KEY"])
        get_supabase.cache_clear()
        yield get_supabase()
    get_supabase.cache_clear()


@pytest.fixture(scope="session")
def clerk():
    return httpx.Client(base_url=CLERK_API, headers={"Authorization": f"Bearer {os.environ['CLERK_SECRET_KEY']}"})


# Finds the Clerk test user with this email, or creates it the first time
def find_or_create_user(clerk, email):
    found = clerk.get("/users", params={"email_address": email}).raise_for_status().json()
    if found:
        return found[0]["id"]
    created = clerk.post("/users", json={"email_address": [email], "password": secrets.token_urlsafe(24),
                                         "skip_password_checks": True}).raise_for_status().json()
    return created["id"]


# The two test users as {"a": (user_id, session_id), "b": ...}, with a Clerk session each, revoked at the end
@pytest.fixture(scope="session")
def users(test_db, clerk):
    result = {}
    for name, email in TEST_EMAILS.items():
        user_id = find_or_create_user(clerk, email)
        session = clerk.post("/sessions", json={"user_id": user_id}).raise_for_status().json()
        test_db.table("users").upsert({"user_id": user_id, "email": email}).execute()
        result[name] = (user_id, session["id"])
    yield result
    for _user_id, session_id in result.values():
        clerk.post(f"/sessions/{session_id}/revoke", json={})


# A fresh real Clerk session token for a test user (they only last a minute)
@pytest.fixture
def token_for(users, clerk):
    def token(name):
        _user_id, session_id = users[name]
        return clerk.post(f"/sessions/{session_id}/tokens", json={}).raise_for_status().json()["jwt"]
    return token


@pytest.fixture
def api(test_db):  # pylint: disable=unused-argument
    return TestClient(backend_main.app)


# Deletes the test users' prompts after each test; every other row hangs off a prompt and is deleted with it
@pytest.fixture(autouse=True)
def cleanup(test_db, users):
    yield
    test_db.table("prompt").delete().in_("user_id", [user_id for user_id, _session in users.values()]).execute()
