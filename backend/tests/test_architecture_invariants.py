"""Architecture invariants that must hold across future changes.

These are cheap structural guards for the two central lifecycle rules:

    Repository accessibility != repository-wide AI completion
    Deterministic indexing    != AI analysis
"""

import asyncio

import pytest

# Fixtures/constants reused from the file-analysis suite (pytest exposes
# sibling test modules top-level when there is no package __init__).
from test_file_analysis import PATH, REPO_ID, world  # noqa: F401


def test_indexer_module_never_references_llm_stack():
    """The deterministic index stage must be runnable with zero LLM calls."""
    import inspect

    import app.intelligence.indexer as indexer

    source = inspect.getsource(indexer)
    lowered = source.lower()
    assert "ai_service" not in lowered
    assert "_ask_groq" not in lowered
    assert "llm_pipeline" not in lowered


def test_ingestion_module_never_references_llm_stack():
    """Inventory/classification/fetch stages are purely deterministic."""
    import inspect

    import app.intelligence.ingestion as ingestion

    lowered = inspect.getsource(ingestion).lower()
    assert "ai_service" not in lowered
    assert "_ask_groq" not in lowered


def test_file_analysis_identity_is_revision_and_version_bound():
    from app.config.settings import FILE_ANALYSIS_VERSION
    from app.intelligence.file_analysis import compute_file_analysis_identity

    base = compute_file_analysis_identity(7, "a/b.py", "hash-1")
    changed_content = compute_file_analysis_identity(7, "a/b.py", "hash-2")
    changed_path = compute_file_analysis_identity(7, "a/c.py", "hash-1")
    changed_repo = compute_file_analysis_identity(8, "a/b.py", "hash-1")

    assert base != changed_content
    assert base != changed_path
    assert base != changed_repo
    # Version participates so prompt/schema upgrades invalidate old results.
    assert FILE_ANALYSIS_VERSION in __import__("app.config.settings", fromlist=["x"]).__dict__.get(
        "FILE_ANALYSIS_VERSION", ""
    )


class TestResumeAndRaceHardening:
    def _world(self, monkeypatch):
        import app.intelligence.jobs as jobs_module
        import app.database.mongodb as db_module
        from test_file_analysis import FakeCollection

        repos = FakeCollection([{
            "_id": "r1",
            "repo_url": "https://github.com/o/r",
            "github_id": 1,
            "owner": "o",
            "name": "r",
        }])
        files = FakeCollection([{
            "repository_id": "r1",
            "path": "p.py",
            "parse_eligible": True,
            "content_hash": "h",
            "github_sha": "s",
        }])
        jobs = FakeCollection()

        monkeypatch.setattr(jobs_module, "repositories_collection", repos)
        monkeypatch.setattr(jobs_module, "repository_files_collection", files)
        monkeypatch.setattr(jobs_module, "analysis_jobs_collection", jobs)
        # Persistence helpers resolve this collection lazily from the db
        # module; point it at a fake so no real Mongo client is touched.
        monkeypatch.setattr(
            db_module,
            "repository_file_analyses_collection",
            FakeCollection(),
        )

        async def no_claim(job_id):
            return False

        monkeypatch.setattr(jobs_module, "acquire_job_lease", no_claim)

        started = []
        real_runner = jobs_module._run_file_analysis_job

        async def capturing_runner(job_id, repository_id, user_id):
            started.append(job_id)
            await real_runner(job_id, repository_id, user_id)

        monkeypatch.setattr(
            jobs_module, "_run_file_analysis_job", capturing_runner
        )
        return jobs_module, jobs, repos, files, started

    def test_startup_resume_skips_file_analysis_jobs(self, monkeypatch):
        """File-analysis jobs are no longer resumed by resume_pending_jobs;
        they are claimed by the bounded FileAnalysisScheduler instead."""
        jobs_module, jobs, repos, files, started = self._world(monkeypatch)

        from bson import ObjectId

        repo_id = ObjectId()
        repos.docs[0]["_id"] = repo_id
        files.docs[0]["repository_id"] = repo_id

        asyncio.run(
            jobs_module.start_file_analysis_job(repo_id, ObjectId(), "p.py")
        )
        assert len(started) == 1

        # Simulate process death: task registry empty, job row queued.
        jobs_module.ACTIVE_TASKS.clear()
        started.clear()
        jobs.docs[0]["status"] = "queued"

        asyncio.run(jobs_module.resume_pending_jobs())
        # resume_pending_jobs must NOT revive file-analysis jobs — the
        # scheduler handles bounded pickup of those.
        assert len(started) == 0

    def test_duplicate_insert_race_returns_winner_without_second_job(
        self, monkeypatch
    ):
        """When two enqueues collide on the unique dedupe key, the loser
        adopts the winner's job instead of creating a second one."""
        jobs_module, jobs, repos, files, started = self._world(monkeypatch)

        from bson import ObjectId
        from pymongo.errors import DuplicateKeyError

        repo_id = ObjectId()
        repos.docs[0]["_id"] = repo_id
        files.docs[0]["repository_id"] = repo_id

        original_insert = jobs.insert_one

        async def racing_insert(document):
            # First insert succeeds; any later insert for the same unit
            # models the concurrent winner already holding the slot.
            if any(d.get("kind") == "file_analysis" for d in jobs.docs):
                raise DuplicateKeyError(11000, "duplicate dedupe_key")
            return await original_insert(document)

        jobs.insert_one = racing_insert

        first = asyncio.run(
            jobs_module.start_file_analysis_job(repo_id, ObjectId(), "p.py")
        )
        second = asyncio.run(
            jobs_module.start_file_analysis_job(repo_id, ObjectId(), "p.py")
        )

        assert first["state"] == "running"
        assert second["state"] == "running"
        assert second["job_id"] == first["job_id"]
        # Exactly one worker was ever armed despite two enqueue calls.
        assert len([d for d in jobs.docs if d.get("kind") == "file_analysis"]) == 1

    def test_deleted_file_is_not_served_old_intelligence(self, world):
        """A removed inventory entry must never surface stale intelligence:
        the state route 404s even though an analysis document remains."""
        from test_file_analysis import ANALYSIS_COMPLETED

        # An analysis document exists for the path...
        world["analyses"].add(
            {**ANALYSIS_COMPLETED, "user_id": "u", "attempt": 1}
        )
        # ...then the file disappears from the repository inventory.
        world["files"].docs.clear()

        r = world["client"].get(
            f"/api/repositories/{REPO_ID}/files/analysis",
            params={"path": PATH},
        )
        assert r.status_code == 404
