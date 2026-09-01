"""File-level persistent AI analysis: state machine, idempotency, API.

Covers the progressive-intelligence contract:

- repository availability independent of AI completion (Phase 2)
- explicit per-file states: available | running | missing | failed | stale
- idempotent enqueue: duplicates never create duplicate work
- revision-aware identity: changed content -> stale, unchanged -> retained
- failure isolation: a failed file never blocks anything else
"""

import asyncio
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.main import app

REPO_URL = "https://github.com/owner/repo"
USER = str(ObjectId())
REPO_ID = ObjectId()
PATH = "src/main.py"

RECORD_BASE = {
    "_id": ObjectId(),
    "repository_id": REPO_ID,
    "path": PATH,
    "filename": "main.py",
    "language": "Python",
    "category": "source",
    "parse_eligible": True,
    "is_binary": False,
    "content_hash": "hash-current",
    "github_sha": "sha-current",
}

ANALYSIS_COMPLETED = {
    "_id": ObjectId(),
    "repository_id": REPO_ID,
    "path": PATH,
    "status": "completed",
    "result": {"overview": {"summary": "ok"}},
    "content_hash": "hash-current",
    "github_sha": "sha-current",
    "error": None,
}


def _meta():
    return {
        "id": 123,
        "name": "repo",
        "full_name": "owner/repo",
        "owner": {"login": "owner"},
        "default_branch": "main",
        "private": False,
    }


# =====================================================
# PURE STATE LOGIC
# =====================================================

from app.intelligence.file_analysis import (  # noqa: E402
    FileAnalysisState,
    compute_file_analysis_identity,
    provenance_is_current,
    resolve_file_analysis_state,
)


class TestProvenanceCurrency:
    def test_matching_sha_is_current(self):
        record = {"github_sha": "s1", "content_hash": "h1"}
        analysis = {"github_sha": "s1", "content_hash": "h-other"}
        assert provenance_is_current(record, analysis) is True

    def test_changed_sha_is_stale(self):
        record = {"github_sha": "s2", "content_hash": "h2"}
        analysis = {"github_sha": "s1", "content_hash": "h1"}
        assert provenance_is_current(record, analysis) is False

    def test_content_hash_fallback_when_no_shas(self):
        record = {"content_hash": "h1"}
        analysis = {"content_hash": "h1"}
        assert provenance_is_current(record, analysis) is True

    def test_uncomparable_provenance_is_never_current(self):
        record = {"content_hash": "h1"}
        analysis = {}
        assert provenance_is_current(record, analysis) is False


class TestStateResolution:
    def test_nothing_means_missing(self):
        record = dict(RECORD_BASE)
        assert (
            resolve_file_analysis_state(record, None, has_active_job=False)
            is FileAnalysisState.MISSING
        )

    def test_active_job_wins_as_running(self):
        record = dict(RECORD_BASE)
        stale_doc = {**ANALYSIS_COMPLETED, "content_hash": "old"}
        assert (
            resolve_file_analysis_state(record, stale_doc, has_active_job=True)
            is FileAnalysisState.RUNNING
        )

    def test_completed_with_current_provenance_available(self):
        record = dict(RECORD_BASE)
        assert (
            resolve_file_analysis_state(record, dict(ANALYSIS_COMPLETED), False)
            is FileAnalysisState.AVAILABLE
        )

    def test_completed_but_changed_content_is_stale(self):
        record = {**RECORD_BASE, "content_hash": "hash-new", "github_sha": "sha-new"}
        assert (
            resolve_file_analysis_state(record, dict(ANALYSIS_COMPLETED), False)
            is FileAnalysisState.STALE
        )

    def test_failed_with_current_provenance_failed(self):
        record = dict(RECORD_BASE)
        failed = {**ANALYSIS_COMPLETED, "status": "failed", "error": "boom"}
        assert (
            resolve_file_analysis_state(record, failed, False)
            is FileAnalysisState.FAILED
        )

    def test_failed_for_old_content_reads_missing(self):
        record = {**RECORD_BASE, "content_hash": "hash-new", "github_sha": "sha-new"}
        failed = {**ANALYSIS_COMPLETED, "status": "failed", "content_hash": "old"}
        assert (
            resolve_file_analysis_state(record, failed, False)
            is FileAnalysisState.MISSING
        )

    def test_ineligible_file_never_available(self):
        record = {**RECORD_BASE, "parse_eligible": False}
        assert (
            resolve_file_analysis_state(record, dict(ANALYSIS_COMPLETED), False)
            is FileAnalysisState.MISSING
        )


class TestIdentityStability:
    def test_same_inputs_same_identity(self):
        a = compute_file_analysis_identity(123, "a.py", "h")
        b = compute_file_analysis_identity(123, "a.py", "h")
        assert a == b

    def test_content_change_changes_identity(self):
        a = compute_file_analysis_identity(123, "a.py", "h1")
        b = compute_file_analysis_identity(123, "a.py", "h2")
        assert a != b

    def test_timestamp_not_involved(self):
        # Two calls seconds apart remain identical (no clock in identity).
        a = compute_file_analysis_identity(9, "p", "h")
        b = compute_file_analysis_identity(9, "p", "h")
        assert a == b


# =====================================================
# FAKES
# =====================================================

def _matches(doc, query):
    for key, expected in query.items():
        if key == "$or":
            if not any(_matches(doc, sub) for sub in expected):
                return False
            continue
        if isinstance(expected, dict):
            if "$in" in expected:
                if doc.get(key) not in expected["$in"]:
                    return False
            elif "$ne" in expected:
                if doc.get(key) == expected["$ne"]:
                    return False
            else:
                return False
        elif doc.get(key) != expected:
            return False
    return True


class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, *a, **k):
        return self

    def __aiter__(self):
        self._it = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration from None


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def add(self, doc):
        doc = {**doc, "_id": ObjectId()}
        self.docs.append(doc)
        return doc

    async def find_one(self, query, *args, **kwargs):
        for doc in self.docs:
            if _matches(doc, query):
                return doc
        return None

    def find(self, query, *args, **kwargs):
        return FakeCursor([d for d in self.docs if _matches(d, query)])

    async def insert_one(self, document):
        document = {**document, "_id": ObjectId()}
        self.docs.append(document)

        class R:
            inserted_id = document["_id"]

        return R()

    async def insert_many(self, documents):
        for d in documents:
            self.add(d)

    async def update_one(self, query, update, upsert=False):
        for doc in self.docs:
            if _matches(doc, query):
                doc.update(update.get("$set", {}))
                class R:
                    modified_count = 1
                    upserted_id = None
                return R()
        if upsert:
            created = {}
            for key, value in query.items():
                if not isinstance(value, dict):
                    created[key] = value
            created.update(update.get("$set", {}))
            created.update(update.get("$setOnInsert", {}))
            created["_id"] = ObjectId()
            self.docs.append(created)
            class R:
                modified_count = 0
                upserted_id = created["_id"]
            return R()
        class R:
            modified_count = 0
            upserted_id = None
        return R()

    async def replace_one(self, query, replacement, upsert=False):
        for i, doc in enumerate(self.docs):
            if _matches(doc, query):
                self.docs[i] = {**replacement, "_id": doc["_id"]}
                class R:
                    modified_count = 1
                return R()
        class R:
            modified_count = 0
        return R()

    async def find_one_and_update(self, query, update, **kwargs):
        for doc in self.docs:
            if _matches(doc, query):
                doc.update(update.get("$set", {}))
                doc["attempt"] = doc.get("attempt", 0) + update.get("$inc", {}).get("attempt", 0)
                return doc
        return None

    async def count_documents(self, query):
        return len([d for d in self.docs if _matches(d, query)])

    async def delete_many(self, query):
        self.docs = [d for d in self.docs if not _matches(d, query)]
        class R:
            deleted_count = 0
        return R()


def _repo_doc(**extra):
    base = {
        "_id": REPO_ID,
        "user_id": ObjectId(USER),
        "repo_url": REPO_URL,
        "github_id": 123,
        "owner": "owner",
        "name": "repo",
        "full_name": "owner/repo",
        "source_revision": {"tree_sha": "tree-1"},
        "index": {"status": "ready", "tree_sha": "tree-1"},
    }
    base.update(extra)
    return base


@pytest.fixture
def world(monkeypatch):
    """Wire fakes into every module the file-analysis flow touches."""
    import app.intelligence.jobs as jobs_module
    import app.routes.repository_intelligence as intel_module
    import app.database.mongodb as db_module

    repos = FakeCollection([_repo_doc()])
    files = FakeCollection([dict(RECORD_BASE)])
    analyses = FakeCollection()
    jobs = FakeCollection()
    chunks = FakeCollection()
    edges = FakeCollection()
    modules = FakeCollection()
    symbols = FakeCollection()

    monkeypatch.setattr(intel_module, "repositories_collection", repos)
    monkeypatch.setattr(intel_module, "repository_files_collection", files)
    monkeypatch.setattr(intel_module, "analysis_jobs_collection", jobs)
    monkeypatch.setattr(jobs_module, "repositories_collection", repos)
    monkeypatch.setattr(jobs_module, "repository_files_collection", files)
    monkeypatch.setattr(jobs_module, "analysis_jobs_collection", jobs)
    monkeypatch.setattr(db_module, "repository_file_analyses_collection", analyses)

    # The deterministic statistics surface reads through the indexer's own
    # collection bindings — point those at the same fakes.
    import app.intelligence.indexer as indexer_module

    monkeypatch.setattr(indexer_module, "repositories_collection", repos)
    monkeypatch.setattr(indexer_module, "repository_files_collection", files)
    monkeypatch.setattr(indexer_module, "repository_chunks_collection", chunks)
    monkeypatch.setattr(indexer_module, "repository_edges_collection", edges)
    monkeypatch.setattr(indexer_module, "repository_modules_collection", modules)
    monkeypatch.setattr(indexer_module, "repository_symbols_collection", symbols)

    # Enqueue tests must not execute workers against fakes.
    async def no_claim(job_id):
        return False

    monkeypatch.setattr(jobs_module, "acquire_job_lease", no_claim)

    client = TestClient(app)

    async def _current_user():
        return {"_id": ObjectId(USER), "name": "U", "email": "u@e.com"}

    app.dependency_overrides[get_current_user] = _current_user

    yield {
        "client": client,
        "repos": repos,
        "files": files,
        "analyses": analyses,
        "jobs": jobs,
    }

    app.dependency_overrides.clear()
    for task in list(jobs_module.ACTIVE_TASKS.values()):
        task.cancel()
    jobs_module.ACTIVE_TASKS.clear()


# =====================================================
# API CONTRACT
# =====================================================

class TestFileAnalysisStatesAPI:
    def test_missing_state_when_never_analyzed(self, world):
        r = world["client"].get(
            f"/api/repositories/{REPO_ID}/files/analysis", params={"path": PATH}
        )
        assert r.status_code == 200
        body = r.json()
        assert body["state"] == "missing"
        assert "analysis" not in body

    def test_unknown_path_404(self, world):
        r = world["client"].get(
            f"/api/repositories/{REPO_ID}/files/analysis",
            params={"path": "nope/missing.py"},
        )
        assert r.status_code == 404

    def test_analyze_enqueues_exactly_one_job(self, world, clean_limiters):
        r = world["client"].post(
            f"/api/repositories/{REPO_ID}/files/analyze", json={"path": PATH}
        )
        assert r.status_code == 200
        assert r.json()["state"] == "running"
        assert len(world["jobs"].docs) == 1
        job = world["jobs"].docs[0]
        assert job["kind"] == "file_analysis"
        assert job["path"] == PATH
        assert job["expected_content_hash"] == "hash-current"
        # Running stub visible immediately.
        assert world["analyses"].docs[0]["status"] == "running"

        # GET during run reports localized RUNNING, never repo-global data.
        g = world["client"].get(
            f"/api/repositories/{REPO_ID}/files/analysis", params={"path": PATH}
        )
        assert g.json()["state"] == "running"
        assert g.json()["job_id"] == job["job_id"]

    def test_duplicate_click_does_not_duplicate_job(self, world, clean_limiters):
        url = f"/api/repositories/{REPO_ID}/files/analyze"
        first = world["client"].post(url, json={"path": PATH})
        second = world["client"].post(url, json={"path": PATH})
        assert first.status_code == 200 and second.status_code == 200
        assert len(world["jobs"].docs) == 1
        assert second.json()["job_id"] == first.json()["job_id"]

    def test_available_result_reused_without_new_groq_work(self, world):
        world["analyses"].add(
            {**ANALYSIS_COMPLETED, "user_id": USER, "attempt": 1}
        )
        g = world["client"].get(
            f"/api/repositories/{REPO_ID}/files/analysis", params={"path": PATH}
        )
        body = g.json()
        assert body["state"] == "available"
        assert body["analysis"]["overview"]["summary"] == "ok"

        p = world["client"].post(
            f"/api/repositories/{REPO_ID}/files/analyze", json={"path": PATH}
        )
        assert p.status_code == 200
        assert p.json()["state"] == "available"
        assert len(world["jobs"].docs) == 0  # no Groq spend

    def test_failed_state_and_retry_replaces_terminal_job(self, world, clean_limiters):
        from app.intelligence.file_analysis import (
            compute_file_analysis_identity,
            file_analysis_dedupe_key,
        )

        identity = compute_file_analysis_identity(123, PATH, "hash-current")
        # Terminal predecessor from the failed first attempt.
        world["jobs"].add({
            "job_id": "old-attempt",
            "kind": "file_analysis",
            "dedupe_key": file_analysis_dedupe_key(REPO_ID, PATH, identity),
            "path": PATH,
            "status": "failed",
            "attempt": 1,
        })
        world["analyses"].add(
            {
                **ANALYSIS_COMPLETED,
                "user_id": USER,
                "status": "failed",
                "result": None,
                "error": "groq down",
            }
        )
        g = world["client"].get(
            f"/api/repositories/{REPO_ID}/files/analysis", params={"path": PATH}
        )
        body = g.json()
        assert body["state"] == "failed"
        assert "groq down" in body["error"]

        p = world["client"].post(
            f"/api/repositories/{REPO_ID}/files/analyze", json={"path": PATH}
        )
        assert p.status_code == 200
        assert p.json()["state"] == "running"
        # Terminal predecessor replaced — still exactly ONE job row.
        assert len(world["jobs"].docs) == 1
        assert world["jobs"].docs[0]["job_id"] != "old-attempt"
        assert world["jobs"].docs[0]["attempt"] == 2
        assert world["jobs"].docs[0]["status"] == "queued"

    def test_stale_analysis_never_served_as_current(self, world):
        world["analyses"].add(
            {
                **ANALYSIS_COMPLETED,
                "user_id": USER,
                "content_hash": "hash-old",
                "github_sha": "sha-old",
            }
        )
        g = world["client"].get(
            f"/api/repositories/{REPO_ID}/files/analysis", params={"path": PATH}
        )
        body = g.json()
        assert body["state"] == "stale"
        assert "analysis" not in body  # old output never presented as current

        p = world["client"].post(
            f"/api/repositories/{REPO_ID}/files/analyze", json={"path": PATH}
        )
        assert p.status_code == 200
        assert p.json()["state"] == "running"

    def test_ineligible_binary_file_rejected_without_job(self, world, clean_limiters):
        binary = {**RECORD_BASE, "path": "assets/logo.png", "parse_eligible": False,
                  "category": "image", "is_binary": True}
        world["files"].add(binary)
        p = world["client"].post(
            f"/api/repositories/{REPO_ID}/files/analyze",
            json={"path": "assets/logo.png"},
        )
        assert p.status_code == 200
        assert p.json()["state"] == "missing"
        assert "not eligible" in p.json()["reason"]
        assert len(world["jobs"].docs) == 0

    def test_traversal_path_rejected(self, world):
        r = world["client"].post(
            f"/api/repositories/{REPO_ID}/files/analyze",
            json={"path": "../secrets"},
        )
        assert r.status_code == 400


# =====================================================
# PHASE 2 INVARIANT: availability independent of AI
# =====================================================

class TestAvailabilityIndependence:
    def test_workspace_endpoints_work_while_file_analysis_running(
        self, world, monkeypatch, clean_limiters
    ):
        """Tree/file browsing must be fully functional while a file-level
        AI job is queued — no coupling anywhere."""
        p = world["client"].post(
            f"/api/repositories/{REPO_ID}/files/analyze", json={"path": PATH}
        )
        assert p.json()["state"] == "running"

        # Deterministic intelligence surface still answers instantly.
        s = world["client"].get(f"/api/repositories/{REPO_ID}/statistics")
        assert s.status_code == 200
        assert s.json()["total_files"] == 1

    def test_repository_statistics_do_not_depend_on_ai(self, world):
        r = world["client"].get(f"/api/repositories/{REPO_ID}/statistics")
        assert r.status_code == 200
        body = r.json()
        assert body["index_status"] == "ready"
        # Zero AI artifacts exist; deterministic counters still truthful.
        assert body["parsed_files"] == 0


# =====================================================
# RUNNER EXECUTION (failure isolation + revision guard)
# =====================================================

class TestRunnerExecution:
    def _wire_runner(self, monkeypatch, world, *, groq_error=None, drift=None):
        import app.intelligence.jobs as jobs_module
        import app.services.repository_service as repo_service
        import app.services.ai_service as ai_service
        from app.services.cache_manager import compute_content_hash

        fetched_text = "print('v')"
        fetched_hash = compute_content_hash(fetched_text)

        job = world["jobs"].add({
            "job_id": "fj1",
            "kind": "file_analysis",
            "dedupe_key": f"file_analysis:{REPO_ID}:{PATH}:ident",
            "user_id": ObjectId(USER),
            "repository_id": REPO_ID,
            "path": PATH,
            "expected_content_hash": fetched_hash,
            "expected_github_sha": "sha-fetched",
            "tree_sha": "tree-1",
            "analysis_identity": "ident",
            "status": "queued",
            "phase": "queued",
            "attempt": 1,
        })

        async def claim(job_id):
            return True

        async def noop_binding(job_id, repository_id):
            return None

        async def fake_fetch(repo_url, file_path):
            calls["fetch"] = calls.get("fetch", 0) + 1
            if drift:
                return {"content": drift, "is_binary": False, "sha": "sha-moved"}
            return {"content": fetched_text, "is_binary": False, "sha": "sha-fetched"}

        calls = {"groq": 0}

        async def fake_analyze(code, file_path):
            if groq_error:
                raise groq_error
            calls["groq"] += 1
            return {"overview": {"summary": "deep"}}

        monkeypatch.setattr(jobs_module, "acquire_job_lease", claim)
        monkeypatch.setattr(jobs_module, "_validate_index_job_binding", noop_binding)
        monkeypatch.setattr(repo_service, "fetch_file_content", fake_fetch)
        monkeypatch.setattr(ai_service, "analyze_code", fake_analyze)
        return job, calls

    def test_success_persists_revision_stamped_result(self, world, monkeypatch):
        from app.services.cache_manager import compute_content_hash

        job, calls = self._wire_runner(monkeypatch, world)
        asyncio.run(jobs_run(job["job_id"], REPO_ID, ObjectId(USER)))

        doc = world["analyses"].docs[0]
        assert doc["status"] == "completed"
        assert doc["result"]["overview"]["summary"] == "deep"
        assert doc["github_sha"] == "sha-fetched"
        assert doc["content_hash"] == compute_content_hash("print('v')")
        assert doc["tree_sha"] == "tree-1"
        assert calls["groq"] == 1
        # PERFORMANCE CONTRACT: exactly ONE upstream fetch per analysis —
        # no tree downloads, no re-index, no duplicate contents calls.
        assert calls.get("fetch", 0) == 1

        jrow = world["jobs"].docs[0]
        assert jrow["status"] == "completed"

    def test_groq_failure_is_localized_not_fatal(self, world, monkeypatch):
        job, calls = self._wire_runner(
            monkeypatch, world, groq_error=RuntimeError("rate limited")
        )
        asyncio.run(jobs_run(job["job_id"], REPO_ID, ObjectId(USER)))

        doc = world["analyses"].docs[0]
        assert doc["status"] == "failed"
        assert "rate limited" in doc["error"]
        assert world["repos"].docs[0]["index"]["status"] == "ready"  # untouched
        assert calls["groq"] == 0

    def test_content_drift_fails_instead_of_wrong_vintage_analysis(
        self, world, monkeypatch
    ):
        job, calls = self._wire_runner(monkeypatch, world, drift="NEW CONTENT")
        asyncio.run(jobs_run(job["job_id"], REPO_ID, ObjectId(USER)))

        doc = world["analyses"].docs[0]
        assert doc["status"] == "failed"
        assert "changed" in doc["error"]
        assert calls["groq"] == 0  # never spent Groq on wrong bytes


async def jobs_run(job_id, repository_id, user_id):
    from app.intelligence.jobs import _run_file_analysis_job

    await _run_file_analysis_job(job_id, repository_id, user_id)
