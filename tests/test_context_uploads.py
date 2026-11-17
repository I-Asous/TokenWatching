"""
Tests for /contexts/upload-urls: files land in the caller's own folder, big files are refused,
and storage errors aren't shown to the user.
"""
from types import SimpleNamespace

import pytest

import routes.context
from conftest import bearer, make_token

# pylint: disable=redefined-outer-name,unused-argument  # pytest fixtures

URL = "/contexts/upload-urls"
MB = 1024 * 1024


@pytest.fixture
def storage(monkeypatch):
    """Fake storage that records the paths it was asked for, or fails when fail is set."""
    fake = SimpleNamespace(paths=[], fail=False)
    def create_url(db, path):
        if fake.fail:
            raise RuntimeError("Storage error: secret internal detail")
        fake.paths.append(path)
        return {"path": path, "signed_url": f"https://signed/{path}"}
    monkeypatch.setattr(routes.context, "get_supabase", lambda: None)
    monkeypatch.setattr(routes.context, "create_context_upload_url", create_url)
    return fake


def upload(client, filename, size=100):
    body = {"files": [{"filename": filename, "mime": "application/pdf", "size": size}]}
    return client.post(URL, json=body, headers=bearer(make_token()))


# The path comes from the token's user, so a filename can't point at another folder
@pytest.mark.parametrize("filename", ["notes.pdf", "../../victim/x.pdf", "victim/x.pdf"])
def test_upload_path_uses_the_token_user(client, storage, filename):
    response = upload(client, filename)
    assert response.status_code == 200
    [path] = storage.paths
    folder, name = path.split("/")
    assert folder == "user_me" and name.endswith(".pdf")


# A file over 10 MB gets an error and no upload URL is made
def test_file_over_10mb_is_refused(client, storage):
    [result] = upload(client, "big.pdf", size=10 * MB + 1).json()
    assert result["error"] and not result["signed_url"]
    assert not storage.paths


# A storage failure gives a friendly message, not the internal error
def test_storage_error_is_friendly(client, storage):
    storage.fail = True
    [result] = upload(client, "notes.pdf").json()
    assert "try again" in result["error"]
    assert "secret" not in str(result)
