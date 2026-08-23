"""Regression tests: repository endpoint authorization.

/analyze-tree, /filter-tree and /analyze-ai/start previously proxied GitHub
data for ANY authenticated user because they skipped the ownership check
used by /tree and /file. All GitHub calls use one shared server token, so
the bypass exposed private repositories visible to that token.

These tests prove:
1. Owners can still access every endpoint.
2. Authenticated non-owners are rejected BEFORE any GitHub call.
3. Nonexistent/not-owned URLs return the existing 404 response with no
   repository metadata leaked (identical body in both cases).
4. The /file endpoint rejects path-traversal file paths.
"""

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.main import app


REPO_URL = "https://github.com/owner/repo"

OWNER_ID = str(ObjectId())
NONOWNER_ID = str(ObjectId())

OWNED_DOCUMENT = {
    "_id": ObjectId(),
    "user_id": ObjectId(OWNER_ID),
    "github_id": 123,
    "full_name": "owner/repo",
    "repo_url": REPO_URL,
    "name": "repo",
}

SAMPLE_TREE_RESULT = {
    "repository": {
        "id": 123,
        "name": "repo",
        "full_name": "owner/repo",
        "default_branch": "main",
        "private": True,
    },
    "tree": {
        "sha": "abc",
        "tree": [
            {"path": "src/main.py", "type": "blob", "size": 100},
            {"path": "README.md", "type": "blob", "size": 10},
        ],
    },
}


class FakeRepoCollection:
    """Stands in for the MongoDB repositories collection."""

    def __init__(self, document=None):
        self.document = document

    async def find_one(self, query, *args, **kwargs):
        return self.document


@pytest.fixture
def api(monkeypatch):
    """TestClient with GitHub side effects stubbed out."""
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


def _authenticate(user_id):
    async def _current_user():
        return {"_id": ObjectId(user_id), "name": "Test User", "email": "t@example.com"}

    app.dependency_overrides[get_current_user] = _current_user


@pytest.fixture
def github_spy(monkeypatch):
    """Record whether any GitHub fetch was attempted."""
    calls = {"tree": 0, "start_job": 0}

    async def fake_fetch_tree(repo_url):
        calls["tree"] += 1
        return SAMPLE_TREE_RESULT

    async def fake_start_job(repo_url, user_id, force=False):
        calls["start_job"] += 1
        return {
            "job": {"job_id": "job-1", "status": "queued"},
            "units": [],
        }

    monkeypatch.setattr(
        "app.routes.repositories.fetch_repository_tree", fake_fetch_tree
    )
    monkeypatch.setattr(
        "app.routes.repositories.start_repository_analysis_job", fake_start_job
    )
    return calls


class TestOwnerAccess:
    def test_owner_can_access_analyze_tree(self, api, monkeypatch, github_spy):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(OWNED_DOCUMENT),
        )
        _authenticate(OWNER_ID)

        response = api.post(
            "/api/repositories/analyze-tree", params={"repo_url": REPO_URL}
        )

        assert response.status_code == 200
        body = response.json()
        assert body["repository"]["full_name"] == "owner/repo"
        assert body["statistics"]["total_files"] == 2

    def test_owner_can_access_filter_tree(self, api, monkeypatch, github_spy):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(OWNED_DOCUMENT),
        )
        _authenticate(OWNER_ID)

        response = api.post(
            "/api/repositories/filter-tree", params={"repo_url": REPO_URL}
        )

        assert response.status_code == 200
        body = response.json()
        assert body["statistics"]["source_files"] >= 0
        assert isinstance(body["files"], list)

    def test_owner_can_start_ai_analysis(
        self, api, monkeypatch, github_spy, clean_limiters
    ):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(OWNED_DOCUMENT),
        )
        _authenticate(OWNER_ID)

        response = api.post(
            "/api/repositories/analyze-ai/start",
            params={"repo_url": REPO_URL},
        )

        assert response.status_code == 200
        assert response.json()["job"]["job_id"] == "job-1"
        assert github_spy["tree"] == 0  # job starter owns upstream fetching
        assert github_spy["start_job"] == 1


class TestNonOwnerDenied:
    def test_analyze_tree_denied_without_github_call(
        self, api, monkeypatch, github_spy
    ):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(None),  # not owned by this user
        )
        _authenticate(NONOWNER_ID)

        response = api.post(
            "/api/repositories/analyze-tree", params={"repo_url": REPO_URL}
        )

        assert response.status_code == 404
        # The GitHub proxy must never have run for a non-owner.
        assert github_spy["tree"] == 0
        assert github_spy["start_job"] == 0

    def test_filter_tree_denied_without_github_call(
        self, api, monkeypatch, github_spy
    ):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(None),
        )
        _authenticate(NONOWNER_ID)

        response = api.post(
            "/api/repositories/filter-tree", params={"repo_url": REPO_URL}
        )

        assert response.status_code == 404
        assert github_spy["tree"] == 0

    def test_ai_analysis_start_denied_without_github_call(
        self, api, monkeypatch, github_spy, clean_limiters
    ):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(None),
        )
        _authenticate(NONOWNER_ID)

        response = api.post(
            "/api/repositories/analyze-ai/start",
            params={"repo_url": REPO_URL},
        )

        assert response.status_code == 404
        assert github_spy["start_job"] == 0
        assert github_spy["tree"] == 0


class TestNoMetadataLeak:
    def test_nonexistent_and_not_owned_share_identical_response(
        self, api, monkeypatch, github_spy
    ):
        """A non-owner must not be able to distinguish 'exists but is not
        yours' from 'does not exist' — neither may leak metadata."""
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(None),
        )
        _authenticate(NONOWNER_ID)

        not_owned = api.post(
            "/api/repositories/analyze-tree", params={"repo_url": REPO_URL}
        )
        nonexistent = api.post(
            "/api/repositories/analyze-tree",
            params={"repo_url": "https://github.com/nobody/missing"},
        )

        assert not_owned.status_code == 404
        assert nonexistent.status_code == 404
        assert not_owned.json() == nonexistent.json()

        for body in (not_owned.json(), nonexistent.json()):
            assert set(body.keys()) == {"detail"}
            # No name/description/tree fragments anywhere in the payload.
            assert "owner/repo" not in body["detail"]

    def test_private_repository_data_not_exposed_to_non_owner(
        self, api, monkeypatch, github_spy
    ):
        """Even when the shared token CAN see the private repo, its data
        never reaches a non-owner's response."""
        private_tree = SAMPLE_TREE_RESULT
        private_tree["repository"]["private"] = True

        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(None),
        )
        _authenticate(NONOWNER_ID)

        response = api.post(
            "/api/repositories/filter-tree", params={"repo_url": REPO_URL}
        )

        assert response.status_code == 404
        serialized = response.text
        assert "src/main.py" not in serialized
        assert "total_files" not in serialized
        assert github_spy["tree"] == 0


class TestExistingEndpointsStillGuarded:
    """Regression guard: /tree and /file keep their original behavior."""

    def test_owner_still_gets_tree(self, api, monkeypatch, github_spy):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(OWNED_DOCUMENT),
        )
        _authenticate(OWNER_ID)

        response = api.get("/api/repositories/tree", params={"repo_url": REPO_URL})

        assert response.status_code == 200
        assert response.json()["total_items"] == 2
        assert github_spy["tree"] == 1

    def test_nonowner_tree_still_404(self, api, monkeypatch, github_spy):
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(None),
        )
        _authenticate(NONOWNER_ID)

        response = api.get("/api/repositories/tree", params={"repo_url": REPO_URL})

        assert response.status_code == 404
        assert github_spy["tree"] == 0

    def test_file_endpoint_rejects_traversal_path(
        self, api, monkeypatch, github_spy
    ):
        """Newly hardened: file paths are validated before reaching GitHub,
        so traversal cannot escape the repo contents prefix. Uses the real
        fetch_file_content validation (no network: parse + validate happen
        before any HTTP call)."""
        monkeypatch.setattr(
            "app.routes.repositories.repositories_collection",
            FakeRepoCollection(OWNED_DOCUMENT),
        )
        _authenticate(OWNER_ID)

        response = api.get(
            "/api/repositories/file",
            params={"repo_url": REPO_URL, "file_path": "../../other/repo/secrets.env"},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid file path."


class TestFilePathValidationUnit:
    """Direct coverage of the shared validator used by fetch_file_content."""

    @pytest.mark.parametrize(
        "path",
        [
            "../../other/repo/file.py",
            "src/../../../etc/passwd",
            "..\\windows\\escape.py",
            "/absolute/path.py",
            "src//double-slash.py",
            "./current.py",
            "src/\x00null.py",
            "",
            "x" * 501,
        ],
    )
    def test_rejects_unsafe_paths(self, path):
        from app.services.repository_service import validate_file_path

        with pytest.raises(ValueError):
            validate_file_path(path)

    @pytest.mark.parametrize(
        "path",
        ["src/main.py", "README.md", "deep/nested/module/file.ts", "a b/c.py"],
    )
    def test_accepts_normal_paths(self, path):
        from app.services.repository_service import validate_file_path

        assert validate_file_path(path) == path
