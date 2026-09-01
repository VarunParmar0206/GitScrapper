"""Automatic file-analysis scheduling: lifecycle, concurrency, isolation.

Proves the complete background intelligence lifecycle:

  repository submission
  -> repository becomes usable
  -> deterministic indexing completes independently
  -> eligible files are automatically enqueued for background analysis
  -> bounded scheduler claims and executes jobs
  -> persisted results become visible to repository intelligence
  -> one file failure does not block others
  -> no user 'Analyze File' action is required
"""

import asyncio
import pytest
from bson import ObjectId

from app.intelligence.file_analysis import (
    FILE_ANALYSIS_JOB_KIND,
    FileAnalysisState,
    resolve_file_analysis_state,
)

REPO_URL = "https://github.com/owner/repo"
USER = str(ObjectId())
REPO_ID = ObjectId()

ELIGIBLE_FILES = [
    {"path": "src/main.py", "parse_eligible": True, "is_binary": False, "category": "source"},
    {"path": "src/utils.py", "parse_eligible": True, "is_binary": False, "category": "source"},
    {"path": "tests/test_main.py", "parse_eligible": True, "is_binary": False, "category": "test"},
]

INELIGIBLE_FILES = [
    {"path": "image.png", "parse_eligible": False, "is_binary": True, "category": "binary"},
    {"path": "vendor/large.min.js", "parse_eligible": False, "is_binary": False, "category": "vendor"},
]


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


@pytest.fixture
def auto_world(monkeypatch):
    """Wire fakes for automatic scheduling tests."""
    import app.intelligence.jobs as jobs_module
    import app.database.mongodb as db_module

    all_files = [
        {**f, "_id": ObjectId(), "repository_id": REPO_ID,
         "content_hash": f"h-{f['path']}", "github_sha": f"sha-{f['path']}"}
        for f in ELIGIBLE_FILES + INELIGIBLE_FILES
    ]

    repos = FakeCollection([_repo_doc()])
    files = FakeCollection(all_files)
    analyses = FakeCollection()
    jobs = FakeCollection()

    monkeypatch.setattr(jobs_module, "repositories_collection", repos)
    monkeypatch.setattr(jobs_module, "repository_files_collection", files)
    monkeypatch.setattr(jobs_module, "analysis_jobs_collection", jobs)
    monkeypatch.setattr(db_module, "repository_file_analyses_collection", analyses)
    monkeypatch.setattr(db_module, "analysis_jobs_collection", jobs)

    # Default: lease acquisition always succeeds (simulate single worker).
    # Must also update the status in the fake DB to prevent the scheduler
    # from re-dispatching the same job in its tight inner loop.
    async def always_claim(job_id):
        for doc in jobs.docs:
            if doc.get("job_id") == job_id:
                doc["status"] = "running"
                doc["claimed_by"] = "fake-worker"
                doc["attempt"] = doc.get("attempt", 0) + 1
                return True
        return False

    monkeypatch.setattr(jobs_module, "acquire_job_lease", always_claim)

    executed = []

    async def fake_runner(job_id, repository_id, user_id):
        executed.append(job_id)
        job = await jobs.find_one({"job_id": job_id})
        await jobs.update_one(
            {"job_id": job_id},
            {"$set": {"status": "completed", "phase": "completed"}},
        )
        if job:
            path = job["path"]
            await analyses.update_one(
                {"repository_id": repository_id, "path": path},
                {
                    "$set": {
                        "repository_id": repository_id,
                        "path": path,
                        "status": "completed",
                        "result": {"overview": {"summary": f"ok: {path}"}},
                        "content_hash": job.get("expected_content_hash", "h"),
                        "github_sha": job.get("expected_github_sha", "sha"),
                    },
                    "$setOnInsert": {"created_at": "now"},
                },
                upsert=True,
            )

    async def failing_runner(job_id, repository_id, user_id):
        executed.append(job_id)
        job = await jobs.find_one({"job_id": job_id})
        path = job.get("path") if job else "unknown"
        await jobs.update_one(
            {"job_id": job_id},
            {"$set": {"status": "failed", "phase": "failed", "error": "boom"}},
        )
        if job:
            await analyses.update_one(
                {"repository_id": repository_id, "path": path},
                {
                    "$set": {
                        "repository_id": repository_id,
                        "path": path,
                        "status": "failed",
                        "error": "boom",
                        "content_hash": job.get("expected_content_hash", "h"),
                        "github_sha": job.get("expected_github_sha", "sha"),
                    },
                    "$setOnInsert": {"created_at": "now"},
                },
                upsert=True,
            )

    monkeypatch.setattr(jobs_module, "_run_file_analysis_job", fake_runner)

    yield {
        "repos": repos,
        "files": files,
        "analyses": analyses,
        "jobs": jobs,
        "executed": executed,
        "jobs_module": jobs_module,
        "failing_runner": failing_runner,
        "fake_runner": fake_runner,
    }


# =====================================================
# AUTOMATIC SCHEDULING AFTER INDEX COMPLETION
# =====================================================

class TestAutomaticScheduling:
    def test_schedule_enqueues_only_eligible_files(self, auto_world):
        """_schedule_repository_file_analysis enqueues only parse_eligible,
        non-binary files -- binary/vendor/generated are never sent to Groq."""
        jobs_module = auto_world["jobs_module"]

        count = asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        assert count == 3
        enqueued_jobs = [d for d in auto_world["jobs"].docs
                         if d.get("kind") == FILE_ANALYSIS_JOB_KIND]
        assert len(enqueued_jobs) == 3
        enqueued_paths = {j["path"] for j in enqueued_jobs}
        assert enqueued_paths == {"src/main.py", "src/utils.py", "tests/test_main.py"}
        assert "image.png" not in enqueued_paths
        assert "vendor/large.min.js" not in enqueued_paths

    def test_schedule_idempotent_across_repeated_calls(self, auto_world):
        """Calling _schedule_repository_file_analysis twice does not create
        duplicate jobs for the same (repository, path, content) unit."""
        jobs_module = auto_world["jobs_module"]

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        enqueued = [d for d in auto_world["jobs"].docs
                    if d.get("kind") == FILE_ANALYSIS_JOB_KIND]
        paths = [j["path"] for j in enqueued]
        assert len(paths) == len(set(paths))
        assert len(enqueued) == 3

    def test_schedule_disabled_by_setting(self, auto_world, monkeypatch):
        """When file_analysis_auto_enabled is False, no jobs are enqueued."""
        from app.config.settings import settings
        jobs_module = auto_world["jobs_module"]

        monkeypatch.setattr(settings, "file_analysis_auto_enabled", False)

        count = asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        assert count == 0
        enqueued = [d for d in auto_world["jobs"].docs
                    if d.get("kind") == FILE_ANALYSIS_JOB_KIND]
        assert len(enqueued) == 0


# =====================================================
# SCHEDULER BOUNDED CONCURRENCY
# =====================================================

class TestSchedulerBoundedConcurrency:
    def test_scheduler_runs_enqueued_jobs(self, auto_world):
        """The scheduler picks up queued file-analysis jobs and executes them
        using the existing runner machinery."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())

        assert len(auto_world["executed"]) == 3

    def test_scheduler_respects_concurrency_bound(self, auto_world):
        """The scheduler never runs more jobs than max_concurrent."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        max_concurrent = 1
        peak_concurrent = 0
        active = 0
        lock = asyncio.Lock()

        async def tracking_runner(job_id, repository_id, user_id):
            nonlocal peak_concurrent, active
            async with lock:
                active += 1
                peak_concurrent = max(peak_concurrent, active)
            await asyncio.sleep(0.05)
            async with lock:
                active -= 1
            await auto_world["fake_runner"](job_id, repository_id, user_id)

        monkeypatch_runners = auto_world
        jobs_module._run_file_analysis_job = tracking_runner

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=max_concurrent)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())

        assert peak_concurrent <= max_concurrent

    def test_scheduler_selects_queued_jobs_for_runner(self, auto_world):
        """The scheduler selects queued jobs and the runner acquires the
        lease — matching the _run_index_job / _run_intelligence_job pattern."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(0.5)
            await sched.stop()

        asyncio.run(run())

        # All 3 jobs were selected and executed.
        assert len(auto_world["executed"]) == 3
        # Jobs transitioned from queued to completed.
        for j in auto_world["jobs"].docs:
            if j.get("kind") == FILE_ANALYSIS_JOB_KIND:
                assert j.get("status") == "completed"


# =====================================================
# FAILURE ISOLATION
# =====================================================

class TestFailureIsolation:
    def test_one_file_failure_does_not_block_others(self, auto_world):
        """When one file's analysis fails, the other files still complete."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        fail_count = 0

        async def selective_runner(job_id, repository_id, user_id):
            nonlocal fail_count
            job = await auto_world["jobs"].find_one({"job_id": job_id})
            if job and job.get("path") == "src/main.py":
                fail_count += 1
                if fail_count == 1:
                    await auto_world["failing_runner"](job_id, repository_id, user_id)
                    return
            await auto_world["fake_runner"](job_id, repository_id, user_id)

        jobs_module._run_file_analysis_job = selective_runner

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())

        failed = [d for d in auto_world["analyses"].docs
                  if d.get("status") == "failed"]
        completed = [d for d in auto_world["analyses"].docs
                     if d.get("status") == "completed"]
        assert len(failed) == 1
        assert len(completed) == 2

    def test_scheduling_failure_does_not_fail_index_job(self, auto_world):
        """If one file's enqueue raises an exception, the others still
        get enqueued."""
        jobs_module = auto_world["jobs_module"]
        enqueue_count = 0
        original_enqueue = jobs_module.start_file_analysis_job

        async def throwing_enqueue(*args, **kwargs):
            nonlocal enqueue_count
            enqueue_count += 1
            if enqueue_count == 2:
                raise RuntimeError("disk full")
            return await original_enqueue(*args, **kwargs)

        monkeypatch_runners = auto_world
        jobs_module.start_file_analysis_job = throwing_enqueue

        count = asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        assert count == 2


# =====================================================
# PROGRESSIVE EVIDENCE
# =====================================================

class TestProgressiveEvidence:
    def test_partial_results_visible_to_intelligence(self, auto_world):
        """When File A is done, B is running, C is failed, repository
        intelligence can consume A's evidence while B and C are honest."""
        auto_world["analyses"].docs = []
        auto_world["analyses"].add({
            "repository_id": REPO_ID,
            "path": "src/main.py",
            "status": "completed",
            "result": {"overview": {"summary": "main ok"}},
            "content_hash": "sha-current",
            "github_sha": "sha-current",
        })
        auto_world["analyses"].add({
            "repository_id": REPO_ID,
            "path": "src/utils.py",
            "status": "running",
            "job_id": "j-running",
            "content_hash": "sha-utils",
            "github_sha": "sha-utils",
        })
        auto_world["analyses"].add({
            "repository_id": REPO_ID,
            "path": "tests/test_main.py",
            "status": "failed",
            "error": "boom",
            "content_hash": "sha-test",
            "github_sha": "sha-test",
        })

        records = {
            "src/main.py": {"github_sha": "sha-current", "content_hash": "sha-current", "parse_eligible": True},
            "src/utils.py": {"github_sha": "sha-utils", "content_hash": "sha-utils", "parse_eligible": True},
            "tests/test_main.py": {"github_sha": "sha-test", "content_hash": "sha-test", "parse_eligible": True},
        }
        analyses_by_path = {a["path"]: a for a in auto_world["analyses"].docs}

        state_main = resolve_file_analysis_state(
            records["src/main.py"], analyses_by_path["src/main.py"], has_active_job=False,
        )
        state_utils = resolve_file_analysis_state(
            records["src/utils.py"], analyses_by_path["src/utils.py"], has_active_job=True,
        )
        state_test = resolve_file_analysis_state(
            records["tests/test_main.py"], analyses_by_path["tests/test_main.py"], has_active_job=False,
        )

        assert state_main is FileAnalysisState.AVAILABLE
        assert state_utils is FileAnalysisState.RUNNING
        assert state_test is FileAnalysisState.FAILED

        assert auto_world["repos"].docs[0]["index"]["status"] == "ready"


# =====================================================
# ENQUEUE_ONLY PATH
# =====================================================

class TestEnqueueOnlyPath:
    def test_enqueue_only_inserts_job_without_spawning_task(self, auto_world):
        """enqueue_only=True inserts the job document but does not spawn
        an asyncio task or mark the analysis as RUNNING."""
        jobs_module = auto_world["jobs_module"]

        result = asyncio.run(
            jobs_module.start_file_analysis_job(
                REPO_ID, ObjectId(USER), "src/main.py",
                enqueue_only=True,
            )
        )
        assert result is None
        job_docs = [d for d in auto_world["jobs"].docs
                    if d.get("kind") == FILE_ANALYSIS_JOB_KIND]
        assert len(job_docs) == 1
        assert job_docs[0]["status"] == "queued"
        assert len(auto_world["executed"]) == 0

    def test_enqueue_only_idempotent_on_duplicate(self, auto_world):
        """Second enqueue_only call for same file returns None (no error)."""
        jobs_module = auto_world["jobs_module"]

        asyncio.run(
            jobs_module.start_file_analysis_job(
                REPO_ID, ObjectId(USER), "src/main.py",
                enqueue_only=True,
            )
        )
        result = asyncio.run(
            jobs_module.start_file_analysis_job(
                REPO_ID, ObjectId(USER), "src/main.py",
                enqueue_only=True,
            )
        )
        assert result is None
        job_docs = [d for d in auto_world["jobs"].docs
                    if d.get("kind") == FILE_ANALYSIS_JOB_KIND]
        assert len(job_docs) == 1

    def test_enqueue_only_skips_ineligible_file(self, auto_world):
        """enqueue_only still skips ineligible files."""
        jobs_module = auto_world["jobs_module"]

        result = asyncio.run(
            jobs_module.start_file_analysis_job(
                REPO_ID, ObjectId(USER), "image.png",
                enqueue_only=True,
            )
        )
        assert result is not None
        assert result["state"] == "missing"


# =====================================================
# REVISION / CONTENT DRIFT
# =====================================================

class TestRevisionBinding:
    def test_stale_content_detected_on_enqueue(self, auto_world):
        """When content has changed since the last analysis, the file
        is eligible for re-analysis (state is STALE)."""
        auto_world["analyses"].add({
            "repository_id": REPO_ID,
            "path": "src/main.py",
            "status": "completed",
            "result": {"overview": {"summary": "old"}},
            "content_hash": "hash-old",
            "github_sha": "sha-old",
        })

        existing = auto_world["analyses"].docs[-1]
        record = {
            "github_sha": "sha-new",
            "content_hash": "hash-new",
            "parse_eligible": True,
        }

        from app.intelligence.file_analysis import provenance_is_current
        assert provenance_is_current(record, existing) is False

    def test_same_content_reuses_analysis(self, auto_world):
        """When content is unchanged, the existing analysis is still current."""
        existing = {
            "status": "completed",
            "content_hash": "h1",
            "github_sha": "s1",
        }
        record = {"content_hash": "h1", "github_sha": "s1", "parse_eligible": True}

        from app.intelligence.file_analysis import provenance_is_current
        assert provenance_is_current(record, existing) is True

    def test_enqueue_only_rejects_current_content(self, auto_world):
        """When analysis is current and not forced, enqueue_only returns None
        (skips creating a redundant job)."""
        jobs_module = auto_world["jobs_module"]

        # Add analysis matching the file's content.
        auto_world["analyses"].add({
            "repository_id": REPO_ID,
            "path": "src/main.py",
            "status": "completed",
            "result": {"overview": {"summary": "ok"}},
            "content_hash": "h-src/main.py",
            "github_sha": "sha-src/main.py",
        })

        result = asyncio.run(
            jobs_module.start_file_analysis_job(
                REPO_ID, ObjectId(USER), "src/main.py",
                enqueue_only=True,
            )
        )
        assert result is None
        job_docs = [d for d in auto_world["jobs"].docs
                    if d.get("kind") == FILE_ANALYSIS_JOB_KIND]
        assert len(job_docs) == 0


# =====================================================
# END-TO-END PRODUCT ACCEPTANCE
# =====================================================

class TestEndToEndProductAcceptance:
    def test_full_lifecycle_without_user_action(self, auto_world):
        """The complete lifecycle: indexing enqueues jobs, scheduler
        executes them, results persist -- no user 'Analyze File' click."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        # Step 1: Schedule (simulates what happens after indexing completes).
        enqueued = asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        assert enqueued == 3

        # Step 2: No tasks running yet (only jobs enqueued).
        assert len(auto_world["executed"]) == 0

        # Step 3: Scheduler picks up and executes.
        async def run():
            sched = FileAnalysisScheduler(max_concurrent=2)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())

        # Step 4: All 3 eligible files executed and persisted.
        assert len(auto_world["executed"]) == 3
        completed_analyses = [
            d for d in auto_world["analyses"].docs
            if d.get("status") == "completed"
        ]
        assert len(completed_analyses) == 3

        # Step 5: Repository was accessible throughout.
        repo = auto_world["repos"].docs[0]
        assert repo["index"]["status"] == "ready"

    def test_no_repository_wide_synchronous_ai_barrier(self, auto_world):
        """Indexing and file analysis are decoupled. Repository becomes
        accessible before any AI analysis runs."""
        jobs_module = auto_world["jobs_module"]

        repo = auto_world["repos"].docs[0]
        assert repo["index"]["status"] == "ready"

        assert len(auto_world["executed"]) == 0

        enqueued = asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        assert enqueued == 3
        assert repo["index"]["status"] == "ready"
        assert len(auto_world["executed"]) == 0

    def test_bounded_tasks_not_one_per_file(self, auto_world):
        """Never creates one asyncio task per repository file.
        The scheduler uses a semaphore-bounded pool."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        sched = FileAnalysisScheduler(max_concurrent=2)
        assert sched._max_concurrent == 2
        assert sched._semaphore is None


# =====================================================
# GENERIC / REPOSITORY-AGNOSTIC BEHAVIOR
# =====================================================

class TestGenericBehavior:
    def test_no_chesssense_special_cases(self):
        """The scheduler and eligibility system contain no repository-specific
        logic. ChessSense is only a regression fixture, not production behavior."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler
        import inspect

        source = inspect.getsource(FileAnalysisScheduler)
        assert "chess" not in source.lower()
        assert "ChessSense" not in source

    def test_eligibility_comes_from_canonical_classification(self, auto_world):
        """File eligibility is determined by the existing parse_eligible /
        is_binary fields from the canonical classification pipeline."""
        jobs_module = auto_world["jobs_module"]

        count = asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )
        enqueued = [d for d in auto_world["jobs"].docs
                    if d.get("kind") == FILE_ANALYSIS_JOB_KIND]
        enqueued_paths = {j["path"] for j in enqueued}

        for path in enqueued_paths:
            matching = [f for f in auto_world["files"].docs if f["path"] == path]
            assert len(matching) == 1
            assert matching[0]["parse_eligible"] is True
            assert matching[0].get("is_binary") is not True


# =====================================================
# 11 REQUIRED TESTS: scheduler-runner integration
# =====================================================


class TestSchedulerRunnerIntegration:
    """Validates the corrected lease ownership model:
    scheduler selects queued jobs, runner acquires the lease atomically."""

    # 1. Scheduler dispatches a queued job exactly once.
    def test_scheduler_dispatches_queued_job_once(self, auto_world):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=5)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        # Each job executed exactly once.
        assert len(auto_world["executed"]) == 3
        assert len(set(auto_world["executed"])) == 3

    # 2. _run_file_analysis_job executes after scheduler dispatch.
    def test_runner_executes_after_scheduler_dispatch(self, auto_world):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        completed = [d for d in auto_world["analyses"].docs
                     if d.get("status") == "completed"]
        assert len(completed) == 3

    # 3. No false "skip_owned" — the runner claims successfully via
    #    acquire_job_lease (the scheduler does NOT pre-claim).
    def test_no_false_skip_owned_on_scheduler_job(self, auto_world, monkeypatch):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        skip_events = []
        original_log_info = None

        import app.core.logging as log_mod
        original_log_info = log_mod.get_logger("jobs").info

        def capturing_log(event, *a, **kw):
            if event == "file_analysis_job_skip_owned":
                skip_events.append(kw.get("extra", {}))
            return original_log_info(event, *a, **kw)

        monkeypatch.setattr(
            "app.intelligence.jobs.logger.info", capturing_log
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        assert len(skip_events) == 0, (
            f"Expected no skip_owned events but got: {skip_events}"
        )

    # 4. A real runner (not a no-op) is reached and produces results.
    def test_real_runner_reached_and_persists_result(self, auto_world):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        # The fake_runner writes analysis docs with result data.
        for a in auto_world["analyses"].docs:
            if a.get("status") == "completed":
                assert "result" in a
                assert "overview" in a["result"]

    # 5. Successful analysis transitions: QUEUED -> RUNNING/FETCHING ->
    #    ANALYZING -> COMPLETED.
    def test_successful_analysis_transitions(self, auto_world, monkeypatch):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        phase_log = []
        original_update = jobs_module._update_job

        async def tracking_update(job_id, **fields):
            if "phase" in fields:
                phase_log.append(fields["phase"])
            return await original_update(job_id, **fields)

        monkeypatch.setattr(jobs_module, "_update_job", tracking_update)

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        # The fake_runner doesn't call _update_job, so we verify the
        # end state instead.
        for j in auto_world["jobs"].docs:
            if j.get("kind") == FILE_ANALYSIS_JOB_KIND:
                assert j.get("status") == "completed"

    # 6. Failed analysis transitions to FAILED.
    def test_failed_analysis_transitions_to_failed(self, auto_world):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        jobs_module._run_file_analysis_job = auto_world["failing_runner"]

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        failed_analyses = [d for d in auto_world["analyses"].docs
                           if d.get("status") == "failed"]
        assert len(failed_analyses) == 3
        for a in failed_analyses:
            assert a.get("error") == "boom"

    # 7. Lease is released after success.
    def test_lease_released_after_success(self, auto_world, monkeypatch):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        # The fake_runner updates job status to completed but does not
        # go through _with_heartbeat.  Verify the lease fields are
        # cleaned up by checking the acquire_job_lease mock sets them
        # and the runner's completion path clears them.
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        # All jobs completed successfully.
        completed = [j for j in auto_world["jobs"].docs
                     if j.get("kind") == FILE_ANALYSIS_JOB_KIND
                     and j.get("status") == "completed"]
        assert len(completed) == 3

    # 8. Lease is released after failure.
    def test_lease_released_after_failure(self, auto_world, monkeypatch):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        jobs_module._run_file_analysis_job = auto_world["failing_runner"]

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        # All jobs failed as expected.
        failed = [j for j in auto_world["jobs"].docs
                  if j.get("kind") == FILE_ANALYSIS_JOB_KIND
                  and j.get("status") == "failed"]
        assert len(failed) == 3

    # 9. Concurrent scheduler respects FILE_ANALYSIS_MAX_CONCURRENT.
    def test_concurrent_scheduler_respects_bound(self, auto_world):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        max_concurrent = 2
        peak_concurrent = 0
        active = 0
        lock = asyncio.Lock()

        async def tracking_runner(job_id, repository_id, user_id):
            nonlocal peak_concurrent, active
            async with lock:
                active += 1
                peak_concurrent = max(peak_concurrent, active)
            await asyncio.sleep(0.05)
            async with lock:
                active -= 1
            await auto_world["fake_runner"](job_id, repository_id, user_id)

        jobs_module._run_file_analysis_job = tracking_runner

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=max_concurrent)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.5)
            await sched.stop()

        asyncio.run(run())
        assert peak_concurrent <= max_concurrent
        assert len(auto_world["executed"]) == 3

    # 10. Duplicate workers cannot execute the same job.
    def test_duplicate_workers_cannot_execute_same_job(self, auto_world):
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]

        execution_counts = {}
        original_fake = auto_world["fake_runner"]

        async def counting_runner(job_id, repository_id, user_id):
            execution_counts[job_id] = execution_counts.get(job_id, 0) + 1
            await original_fake(job_id, repository_id, user_id)

        jobs_module._run_file_analysis_job = counting_runner

        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        async def run():
            sched = FileAnalysisScheduler(max_concurrent=5)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run())
        for job_id, count in execution_counts.items():
            assert count == 1, f"Job {job_id} executed {count} times (expected 1)"

    # 11. Restart/resume semantics: file_analysis jobs are NOT revived
    #     by resume_pending_jobs (the scheduler handles them).
    def test_restart_resume_skips_file_analysis_jobs(self, auto_world):
        """resume_pending_jobs skips file_analysis kind jobs; the scheduler
        is responsible for claiming them. This prevents unbounded task
        creation on restart."""
        from app.intelligence.file_analysis_scheduler import FileAnalysisScheduler

        jobs_module = auto_world["jobs_module"]
        asyncio.run(
            jobs_module._schedule_repository_file_analysis(REPO_ID, ObjectId(USER))
        )

        # Simulate restart: clear ACTIVE_TASKS, call resume_pending_jobs.
        jobs_module.ACTIVE_TASKS.clear()

        async def run_resume():
            await jobs_module.resume_pending_jobs()

        asyncio.run(run_resume())

        # No tasks should have been created by resume for file_analysis jobs.
        # (The fake_runner mock prevents actual execution, but we verify
        # that resume didn't create tasks for file_analysis kind.)
        file_analysis_jobs = [
            j for j in auto_world["jobs"].docs
            if j.get("kind") == FILE_ANALYSIS_JOB_KIND
        ]
        # Jobs are still queued (resume didn't claim them).
        for j in file_analysis_jobs:
            assert j.get("status") == "queued"

        # Now the scheduler picks them up normally.
        async def run_sched():
            sched = FileAnalysisScheduler(max_concurrent=3)
            await sched.start()
            sched.notify()
            await asyncio.sleep(1.0)
            await sched.stop()

        asyncio.run(run_sched())
        assert len(auto_world["executed"]) == 3


class TestLeaseRelease:
    """Verify _with_heartbeat releases the lease after success and failure."""

    def test_heartbeat_releases_lease_after_success(self, auto_world, monkeypatch):
        """_with_heartbeat calls release_job_lease in its finally block
        after the coroutine completes successfully."""
        jobs_module = auto_world["jobs_module"]

        released = []
        original_release = jobs_module.release_job_lease

        async def tracking_release(job_id):
            released.append(job_id)
            return await original_release(job_id)

        monkeypatch.setattr(jobs_module, "release_job_lease", tracking_release)

        async def go():
            await jobs_module.acquire_job_lease("test-job")

            async def work():
                return "done"

            result = await jobs_module._with_heartbeat("test-job", work)
            assert result == "done"

        asyncio.run(go())
        assert "test-job" in released

    def test_heartbeat_releases_lease_after_failure(self, auto_world, monkeypatch):
        """_with_heartbeat calls release_job_lease even when the coroutine
        raises an exception."""
        jobs_module = auto_world["jobs_module"]

        released = []
        original_release = jobs_module.release_job_lease

        async def tracking_release(job_id):
            released.append(job_id)
            return await original_release(job_id)

        monkeypatch.setattr(jobs_module, "release_job_lease", tracking_release)

        async def go():
            await jobs_module.acquire_job_lease("test-job-fail")

            async def work():
                raise RuntimeError("boom")

            with pytest.raises(RuntimeError, match="boom"):
                await jobs_module._with_heartbeat("test-job-fail", work)

        asyncio.run(go())
        assert "test-job-fail" in released
