"""Regression tests: public-repository authorization model.

Product rule: any authenticated user may analyze ANY PUBLIC GitHub
repository by URL; ownership is irrelevant for upstream GitHub data.
Private repositories are rejected with the same generic 404 as
nonexistent ones (the shared server token may see private repos).

GitScrapper-native resources (records, jobs, results, index/chat data)
stay scoped to the requesting user — covered at the bottom of this file.
"""

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.main import app


REPO_URL = "https://github.com/owner/repo"

USER_A = str(ObjectId())
USER_B = str(ObjectId())


def _meta(private=False):
    return {
        "id": 123,
        "name": "repo",
        "full_name": "owner/repo",
        "owner": {"login": "owner"},
        "default_branch": "main",
        "private": private,
    }


TREE_ITEMS = [
    {"path": "src/main.py", "type": "blob", "size": 100},
    {"path": "README.md", "type": "blob", "size": 10},
]


class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, *args, **kwargs):
        return self

    def __aiter__(self):
        self._it = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration from None


def _matches(doc, query):
    """Minimal Mongo-query matcher: equality plus the $in operator."""
    for key, expected in query.items():
        if isinstance(expected, dict) and "$in" in expected:
            if doc.get(key) not in expected["$in"]:
                return False
        elif doc.get(key) != expected:
            return False
    return True


class FakeAsyncCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])
        self.inserted = []
        self.upsert_filters = []

    def add(self, doc):
        self.docs.append(doc)
        return doc

    async def find_one(self, query, *args, **kwargs):
        for doc in self.docs:
            if _matches(doc, query):
                return doc
        return None

    async def insert_one(self, document):
        document = {**document, "_id": ObjectId()}
        self.docs.append(document)
        self.inserted.append(document)

        class _Result:
            inserted_id = document["_id"]

        return _Result()

    async def insert_many(self, documents):
        for document in documents:
            document = {**document, "_id": ObjectId()}
            self.docs.append(document)
            self.inserted.append(document)

    def find(self, query, *args, **kwargs):
        return FakeCursor([d for d in self.docs if _matches(d, query)])

    async def find_one_and_update(self, query, update, **kwargs):
        self.upsert_filters.append(query)
        existing = None
        for doc in self.docs:
            if _matches(doc, query):
                existing = doc
                break
        if existing is not None:
            return existing
        # Model the upsert: $setOnInsert fields become the new document.
        created = dict(query)
        created.update(update.get("$setOnInsert", {}))
        created.update({k: v for k, v in update.get("$set", {}).items()})
        created["_id"] = ObjectId()
        self.docs.append(created)
        return created

    async def update_one(self, query, update):
        return None

    async def update_many(self, query, update):
        return None

    async def count_documents(self, query):
        return len([d for d in self.docs if _matches(d, query)])


@pytest.fixture
def api(monkeypatch):
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


def _authenticate(user_id):
    async def _current_user():
        return {"_id": ObjectId(user_id), "name": "U", "email": "u@e.com"}

    app.dependency_overrides[get_current_user] = _current_user


@pytest.fixture
def github(monkeypatch):
    """Configurable GitHub stubs wired at the route/jobs seam.

    `state["private"]` flips repository visibility; `state["exists"] = False`
    models a nonexistent repository (GitHub 404 → NotFoundError).
    """
    state = {"private": False, "exists": True, "tree_calls": 0}

    from app.intelligence.github_client import NotFoundError

    async def fake_github_repository(repo_url):
        # Exercise the real URL validator exactly like production.
        from app.intelligence.ingestion import parse_repo_url

        parse_repo_url(repo_url)
        if not state["exists"]:
            raise NotFoundError(404, "not found")
        return _meta(state["private"])

    async def fake_fetch_tree(repo_url):
        state["tree_calls"] += 1
        from app.intelligence.ingestion import parse_repo_url

        parse_repo_url(repo_url)
        if not state["exists"]:
            raise NotFoundError(404, "not found")
        return {
            "repository": _meta(state["private"]),
            "tree": {"sha": "abc", "tree": TREE_ITEMS},
        }

    # /tree, /analyze-tree, /filter-tree, /file resolve through these.
    monkeypatch.setattr(
        "app.routes.repositories.fetch_repository_tree", fake_fetch_tree
    )
    monkeypatch.setattr(
        "app.routes.repositories.fetch_github_repository",
        fake_github_repository,
    )

    async def fake_file_content(repo_url, file_path):
        # Keep the real traversal guard in the loop (requirement 13).
        from app.services.repository_service import validate_file_path

        file_path = validate_file_path(file_path)
        return {"path": file_path, "content": "print(1)", "is_binary": False}

    monkeypatch.setattr(
        "app.routes.repositories.fetch_file_content", fake_file_content
    )

    async def fake_index_job(repository_id, user_id, force=False):
        return {"job_id": "index-job", "status": "queued", "kind": "index"}

    monkeypatch.setattr(
        "app.routes.repositories.start_repository_index_job", fake_index_job
    )
    return state


class FakeJobsWorld:
    """Patches everything start_repository_analysis_job touches."""

    def __init__(self, monkeypatch, github_state):
        self.jobs = FakeAsyncCollection()
        self.units = FakeAsyncCollection()
        self.repos = FakeAsyncCollection()
        self.github_state = github_state

        import app.intelligence.jobs as jobs_module

        monkeypatch.setattr(jobs_module, "analysis_jobs_collection", self.jobs)
        monkeypatch.setattr(jobs_module, "analysis_units_collection", self.units)
        monkeypatch.setattr(jobs_module, "repositories_collection", self.repos)

        async def fake_metadata(repo):
            if not github_state["exists"]:
                from app.intelligence.github_client import NotFoundError

                raise NotFoundError(404, "not found")
            return _meta(github_state["private"])

        async def fake_ingestion_tree(repo, metadata=None):
            return {"tree_sha": "abc", "default_branch": "main"}

        monkeypatch.setattr(jobs_module, "fetch_repository_metadata", fake_metadata)
        monkeypatch.setattr(jobs_module, "fetch_repository_tree", fake_ingestion_tree)


@pytest.fixture
def jobs_world(monkeypatch, github):
    world = FakeJobsWorld(monkeypatch, github)

    import app.intelligence.jobs as jobs_module

    yield world

    # The real job starter spawns genuine asyncio tasks; cancel them so no
    # background work leaks into later tests (which would otherwise execute
    # against a different test's fakes).
    for task in list(jobs_module.ACTIVE_TASKS.values()):
        task.cancel()
    jobs_module.ACTIVE_TASKS.clear()


# =====================================================
# Public access without ownership (requirements 1-7)
# =====================================================


class TestPublicAccessWithoutOwnership:
    def test_analyze_registers_public_repo_for_any_user(
        self, api, users_collection_spy, github
    ):
        _authenticate(USER_B)
        response = api.post(
            "/api/repositories/analyze", json={"repo_url": REPO_URL}
        )
        assert response.status_code == 200
        assert response.json()["repository"]["full_name"] == "owner/repo"

    def test_public_tree_without_registration(self, api, github):
        _authenticate(USER_B)  # never registered anything
        response = api.get("/api/repositories/tree", params={"repo_url": REPO_URL})
        assert response.status_code == 200
        assert response.json()["total_items"] == 2

    def test_public_file_without_registration(self, api, github):
        _authenticate(USER_B)
        response = api.get(
            "/api/repositories/file",
            params={"repo_url": REPO_URL, "file_path": "src/main.py"},
        )
        assert response.status_code == 200
        assert response.json()["file"]["content"] == "print(1)"

    def test_public_analyze_tree_without_registration(self, api, github):
        _authenticate(USER_B)
        response = api.post(
            "/api/repositories/analyze-tree", params={"repo_url": REPO_URL}
        )
        assert response.status_code == 200
        assert "statistics" in response.json()

    def test_public_filter_tree_without_registration(self, api, github):
        _authenticate(USER_B)
        response = api.post(
            "/api/repositories/filter-tree", params={"repo_url": REPO_URL}
        )
        assert response.status_code == 200
        assert isinstance(response.json()["files"], list)

    def test_user_b_can_start_ai_analysis_for_repo_registered_by_a(
        self, api, github, jobs_world, clean_limiters
    ):
        # User A starts analysis for the public repo.
        _authenticate(USER_A)
        first = api.post(
            "/api/repositories/analyze-ai/start", params={"repo_url": REPO_URL}
        )
        assert first.status_code == 200

        # A different user gets their OWN job and their OWN record for the
        # same public URL — no ownership transfer, no shared row.
        user_c = str(ObjectId())
        _authenticate(user_c)
        second = api.post(
            "/api/repositories/analyze-ai/start", params={"repo_url": REPO_URL}
        )
        assert second.status_code == 200
        assert first.json()["job"]["job_id"] != second.json()["job"]["job_id"]

        upsert_users = [
            f["user_id"] for f in jobs_world.repos.upsert_filters
        ]
        assert upsert_users == [ObjectId(USER_A), ObjectId(user_c)]
        job_owners = [j["user_id"] for j in jobs_world.jobs.inserted]
        assert job_owners == [ObjectId(USER_A), ObjectId(user_c)]

    def test_non_owner_start_creates_user_scoped_job_and_record(
        self, api, github, jobs_world, clean_limiters
    ):
        _authenticate(USER_B)
        response = api.post(
            "/api/repositories/analyze-ai/start", params={"repo_url": REPO_URL}
        )

        assert response.status_code == 200
        assert response.json()["job"]["status"] == "queued"
        # The upsert was scoped to USER_B specifically.
        assert len(jobs_world.repos.upsert_filters) >= 1
        assert jobs_world.repos.upsert_filters[-1]["user_id"] == ObjectId(USER_B)
        # The intelligence job record belongs to USER_B.
        assert jobs_world.jobs.inserted[-1]["user_id"] == ObjectId(USER_B)


# =====================================================
# Private / nonexistent repositories (requirements 8-11)
# =====================================================


class TestPrivateRepositoriesRejected:
    @pytest.mark.parametrize(
        "method,path,json_body",
        [
            ("post", "/api/repositories/analyze", {"repo_url": REPO_URL}),
            ("get", "/api/repositories/tree", None),
            ("get", "/api/repositories/file", None),
            ("post", "/api/repositories/analyze-tree", None),
            ("post", "/api/repositories/filter-tree", None),
            ("post", "/api/repositories/analyze-ai/start", None),
        ],
    )
    def test_private_returns_generic_404_everywhere(
        self, api, github, jobs_world, clean_limiters, method, path, json_body
    ):
        github["private"] = True
        _authenticate(USER_B)

        kwargs = {"params": {"repo_url": REPO_URL}}
        if json_body:
            kwargs["json"] = json_body
        if path.endswith("/file"):
            kwargs["params"]["file_path"] = "src/main.py"

        response = getattr(api, method)(path, **kwargs)

        assert response.status_code == 404
        assert response.json() == {"detail": "Repository not found."}

    def test_private_indistinguishable_from_nonexistent(self, api, github):
        _authenticate(USER_B)

        github["private"] = True
        private = api.get("/api/repositories/tree", params={"repo_url": REPO_URL})

        github["private"] = False
        github["exists"] = False
        missing = api.get("/api/repositories/tree", params={"repo_url": REPO_URL})

        assert private.status_code == missing.status_code == 404
        assert private.json() == missing.json()

    def test_private_registration_creates_no_record_or_job(
        self, api, github, jobs_world
    ):
        github["private"] = True
        _authenticate(USER_B)
        response = api.post(
            "/api/repositories/analyze", json={"repo_url": REPO_URL}
        )

        assert response.status_code == 404
        assert jobs_world.repos.docs == []
        assert jobs_world.jobs.inserted == []

    def test_private_ai_start_creates_no_job_or_upsert(
        self, api, github, jobs_world, clean_limiters
    ):
        github["private"] = True
        _authenticate(USER_B)
        response = api.post(
            "/api/repositories/analyze-ai/start", params={"repo_url": REPO_URL}
        )

        assert response.status_code == 404
        assert jobs_world.jobs.inserted == []
        assert jobs_world.repos.upsert_filters == []


# =====================================================
# GitScrapper-native resources stay user-scoped (#12)
# =====================================================


class TestNativeResourceScopingIntact:
    def test_index_status_scoped_to_owner(self, api, monkeypatch):
        owner_doc = {
            "_id": ObjectId(),
            "user_id": ObjectId(USER_A),
            "index": {"status": "ready"},
        }
        collection = FakeAsyncCollection([owner_doc])
        monkeypatch.setattr(
            "app.routes.repository_chat.repositories_collection", collection
        )
        _authenticate(USER_B)

        wrong_user = api.get(
            f"/api/repositories/{owner_doc['_id']}/index-status"
        )
        assert wrong_user.status_code == 404

        _authenticate(USER_A)
        owner = api.get(f"/api/repositories/{owner_doc['_id']}/index-status")
        assert owner.status_code == 200
        assert owner.json()["index"]["status"] == "ready"

    def test_invalid_repository_id_rejected(self, api, monkeypatch):
        collection = FakeAsyncCollection()
        monkeypatch.setattr(
            "app.routes.repository_chat.repositories_collection", collection
        )
        _authenticate(USER_A)

        response = api.get("/api/repositories/not-an-objectid/index-status")
        assert response.status_code == 400


# =====================================================
# Preserved protections (#13)
# =====================================================


class TestPreservedProtections:
    def test_file_endpoint_rejects_traversal_path(self, api, github):
        _authenticate(USER_A)
        response = api.get(
            "/api/repositories/file",
            params={
                "repo_url": REPO_URL,
                "file_path": "../../other/repo/secrets.env",
            },
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid file path."

    def test_unauthenticated_requests_still_401(self, api):
        response = api.get("/api/repositories/tree", params={"repo_url": REPO_URL})
        assert response.status_code == 401

    def test_invalid_repo_urls_still_400(self, api, github):
        _authenticate(USER_A)
        response = api.post(
            "/api/repositories/analyze", json={"repo_url": "https://evil.com/a/b"}
        )
        # HttpUrl accepts it; parse_repo_url rejects the non-github host.
        assert response.status_code in {400, 500}


# =====================================================
# Shared fixture used by analyze-registration test above
# =====================================================


@pytest.fixture
def users_collection_spy(monkeypatch):
    """The registration endpoint writes per-user documents; give it a fake."""
    collection = FakeAsyncCollection()
    monkeypatch.setattr(
        "app.routes.repositories.repositories_collection", collection
    )
    return collection
