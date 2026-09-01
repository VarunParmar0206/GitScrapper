"""Persistent, resumable job runner for indexing and intelligence analysis.

Replaces the legacy brute-force job service. Keeps the same Mongo job/units
contract the dashboard already polls (job_id, status, phase, progress,
units with subchunk fields) so the existing frontend keeps working.
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config.settings import (
    ANALYSIS_PIPELINE_VERSION,
    ANALYSIS_SCHEMA_VERSION,
    FILE_ANALYSIS_VERSION,
    settings,
)
from app.core.logging import get_logger
from app.database.mongodb import (
    analysis_jobs_collection,
    analysis_units_collection,
    repositories_collection,
    repository_files_collection,
)
from app.intelligence.indexer import run_repository_index
from app.intelligence.ingestion import (
    canonical_repo_url,
    fetch_repository_metadata,
    fetch_repository_tree,
    parse_repo_url,
    repo_slug_from_url,
)
from app.intelligence.file_analysis import (
    FILE_ANALYSIS_JOB_KIND,
    MAX_ANALYSIS_SOURCE_CHARS,
    compute_file_analysis_identity,
    file_analysis_dedupe_key,
    mark_analysis_running,
    persist_completed_analysis,
    persist_failed_analysis,
)
from app.intelligence.index_state import (
    IndexState,
    evaluate_persisted_index,
)
from app.services.cache_manager import (
    compute_aggregate_hash,
    invalidate_summaries,
)
from app.services.repository_service import ensure_public_repository
from app.intelligence.llm_pipeline import (
    persist_final_analysis,
    run_intelligence_pipeline,
)

logger = get_logger("jobs")

ACTIVE_TASKS: dict[str, asyncio.Task] = {}
TASKS_LOCK = asyncio.Lock()

# Job lease: a running job must renew ownership or another worker may
# reclaim it after this window. Makes restarts/multi-worker deployments
# safe without an external queue.
JOB_LEASE_SECONDS = 180
HEARTBEAT_INTERVAL = 45

WORKER_ID = uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _json_safe(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


async def _update_job(job_id: str, **fields: Any) -> None:
    await analysis_jobs_collection.update_one(
        {"job_id": job_id},
        {"$set": {**fields, "updated_at": _now()}},
    )


async def _update_unit(unit_id: str, **fields: Any) -> None:
    await analysis_units_collection.update_one(
        {"unit_id": unit_id},
        {"$set": {**fields, "updated_at": _now()}},
    )


async def acquire_job_lease(job_id: str) -> bool:
    """Atomically claim (or renew) execution ownership of a job.

    A queued job becomes running under this worker; a running job whose
    lease expired (crashed worker) is reclaimable by anyone. Returns False
    when another live worker owns the job.
    """
    now = _now()
    result = await analysis_jobs_collection.find_one_and_update(
        {
            "job_id": job_id,
            "status": {"$in": ["queued", "running"]},
            "$or": [
                {"lease_expires_at": {"$exists": False}},
                {"lease_expires_at": None},
                {"lease_expires_at": {"$lte": now}},
            ],
        },
        {
            "$set": {
                "claimed_by": WORKER_ID,
                "lease_expires_at": now + timedelta(seconds=JOB_LEASE_SECONDS),
            },
            "$inc": {"attempt": 1},
        },
        return_document=ReturnDocument.AFTER,
    )
    return result is not None


async def renew_job_lease(job_id: str) -> bool:
    result = await analysis_jobs_collection.update_one(
        {"job_id": job_id, "claimed_by": WORKER_ID, "status": "running"},
        {
            "$set": {
                "lease_expires_at": _now()
                + timedelta(seconds=JOB_LEASE_SECONDS)
            }
        },
    )
    return result.modified_count > 0


async def release_job_lease(job_id: str) -> None:
    await analysis_jobs_collection.update_one(
        {"job_id": job_id},
        {"$set": {"lease_expires_at": None, "claimed_by": None}},
    )


async def _with_heartbeat(job_id: str, coro_factory):
    """Run a job coroutine while keeping its lease alive."""
    async def _beat():
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            renewed = await renew_job_lease(job_id)
            if not renewed:
                logger.warning("job_lost_lease", extra={"job_id": job_id})
                return

    beat_task = asyncio.create_task(_beat())
    try:
        return await coro_factory()
    finally:
        beat_task.cancel()
        try:
            await beat_task
        except (asyncio.CancelledError, Exception):
            pass
        await release_job_lease(job_id)


# =====================================================
# INDEX JOBS
# =====================================================

async def start_repository_index_job(
    repository_id: ObjectId,
    user_id: ObjectId,
    force: bool = False,
) -> dict[str, Any]:
    """Fire-and-forget index job with persistent progress tracking."""
    existing = await analysis_jobs_collection.find_one(
        {
            "repository_id": repository_id,
            "kind": "index",
            "status": {"$in": ["queued", "running"]},
        }
    )
    if existing:
        return _job_payload(existing)

    job_id = uuid.uuid4().hex
    repo_doc = await repositories_collection.find_one(
        {"_id": repository_id}, {"repo_url": 1}
    )
    stored_repo_url = (repo_doc or {}).get("repo_url")
    try:
        identity_slug = repo_slug_from_url(stored_repo_url) if stored_repo_url else None
    except ValueError:
        identity_slug = None
    await analysis_jobs_collection.insert_one(
        {
            "job_id": job_id,
            "kind": "index",
            "user_id": user_id,
            "repository_id": repository_id,
            "repo_url": stored_repo_url,
            # Canonical identity binding: the job may only operate on the
            # repository this slug resolved to at creation time.
            "repository_slug": identity_slug,
            "canonical_url": (
                canonical_repo_url(*identity_slug.split("/"))
                if identity_slug
                else None
            ),
            "status": "queued",
            "phase": "queued",
            "progress": 0,
            "created_at": _now(),
            "updated_at": _now(),
        }
    )
    await repositories_collection.update_one(
        {"_id": repository_id},
        {"$set": {"index.job_id": job_id, "index.status": "queued"}},
    )

    task = asyncio.create_task(_run_index_job(job_id, repository_id, user_id, force))
    async with TASKS_LOCK:
        ACTIVE_TASKS[job_id] = task

    return {"job_id": job_id, "status": "queued", "kind": "index"}


async def _validate_index_job_binding(job_id: str, repository_id: ObjectId) -> None:
    """A job may only run against the identity it was created for.

    Loads the job's recorded canonical slug and the repository record's
    CURRENT slug; any mismatch (URL re-registered to a different repo,
    renamed upstream, corrupted record) fails the job loudly instead of
    indexing repository B's code under repository A's identity.
    """
    job = await analysis_jobs_collection.find_one(
        {"job_id": job_id},
        {"repository_slug": 1, "repository_id": 1},
    )
    if not job:
        raise ValueError("Index job record is missing.")

    bound_repository_id = job.get("repository_id")
    if bound_repository_id and ObjectId(bound_repository_id) != repository_id:
        raise ValueError(
            "Index job is bound to a different repository record; "
            "refusing to run."
        )

    recorded_slug = job.get("repository_slug")
    if not recorded_slug:
        return  # Legacy job predating identity fields � nothing to check.

    doc = await repositories_collection.find_one(
        {"_id": repository_id}, {"repo_url": 1, "owner": 1, "name": 1}
    )
    if not doc:
        raise ValueError("Repository was deleted before indexing could run.")

    current_slug = repo_slug_from_url(doc["repo_url"])
    if current_slug != recorded_slug:
        raise ValueError(
            "Repository identity changed since this job was created "
            f"('{recorded_slug}' -> '{current_slug}'). Re-register the "
            "repository to start a new index."
        )


async def _run_index_job(
    job_id: str,
    repository_id: ObjectId,
    user_id: ObjectId,
    force: bool,
) -> None:
    if not await acquire_job_lease(job_id):
        # Another live worker owns this job � do not double-run.
        logger.info("index_job_skip_owned", extra={"job_id": job_id})
        return

    async def _execute() -> None:
        try:
            await _validate_index_job_binding(job_id, repository_id)
            await _update_job(job_id, status="running", phase="indexing", started_at=_now())

            async def progress_cb(phase: str, pct: float, detail: str | None = None) -> None:
                await _update_job(job_id, phase=phase, progress=round(pct, 1), current_operation=detail)

            result = await run_repository_index(
                repository_id=repository_id,
                user_id=user_id,
                force=force,
                progress_cb=progress_cb,
            )
            index_status = result.get("status", "ready")
            job_failed = index_status == "failed"
            await _update_job(
                job_id,
                status="failed" if job_failed else "completed",
                phase=index_status,
                progress=100,
                result=result,
                error=(
                    "Index completed with failures: "
                    + "; ".join((result.get("quality") or {}).get("warnings", []))
                    if job_failed
                    else None
                ),
                completed_at=_now(),
            )

            if not job_failed:
                try:
                    enqueued = await _schedule_repository_file_analysis(
                        repository_id, user_id
                    )
                    if enqueued:
                        logger.info(
                            "auto_file_analysis_scheduled",
                            extra={
                                "job_id": job_id,
                                "repository_id": str(repository_id),
                                "files_enqueued": enqueued,
                            },
                        )
                        try:
                            from app.intelligence.file_analysis_scheduler import (
                                scheduler as _scheduler,
                            )
                            _scheduler.notify()
                        except Exception:  # noqa: BLE001
                            pass
                except Exception:  # noqa: BLE001 � scheduling must never fail indexing
                    logger.warning(
                        "auto_file_analysis_schedule_error",
                        extra={"job_id": job_id},
                    )
        except Exception as error:  # noqa: BLE001
            logger.error("index_job_failed", extra={"job_id": job_id}, exc_info=error)
            await _update_job(
                job_id,
                status="failed",
                phase="failed",
                error=str(error)[:1000],
                completed_at=_now(),
            )

    await _with_heartbeat(job_id, _execute)

    async with TASKS_LOCK:
        ACTIVE_TASKS.pop(job_id, None)


# =====================================================
# INTELLIGENCE (ANALYSIS) JOBS
# =====================================================

async def _ensure_indexed(
    repository_id: ObjectId,
    user_id: ObjectId,
    expected_tree_sha: str | None = None,
) -> dict:
    """Guarantee the repository has a ready index.

    - ready + tree matches -> nothing to do (the indexer short-circuits).
    - ready + the job's bound revision already matches the stored index
      -> return immediately WITHOUT any GitHub call (otherwise the
      indexer's fast path would spend two upstream calls rediscovering
      what is already persisted).
    - another index run already in flight -> wait for it to finish.
    - otherwise -> run a fresh incremental index.
    """
    import asyncio

    async def _status() -> tuple[str | None, ObjectId | None]:
        doc = await repositories_collection.find_one(
            {"_id": repository_id},
            {"index.status": 1, "index.job_id": 1},
        )
        index = (doc or {}).get("index") or {}
        return index.get("status"), index.get("job_id")

    status, active_job_id = await _status()

    # A previously failed index must not be silently retried forever nor
    # used as the basis for analysis � surface it to the caller.
    if status == "failed":
        raise ValueError(
            "Repository indexing previously failed. Re-run indexing "
            "(POST /repositories/{id}/reindex) before requesting analysis."
        )

    # Wait for an in-flight run started elsewhere (e.g. POST /analyze).
    waited = 0.0
    while status in {"queued", "indexing"} and waited < 600:
        await asyncio.sleep(2)
        waited += 2
        status, active_job_id = await _status()

    # Only a READY claim may short-circuit. partial/stale/corrupt all fall
    # through to an incremental run below, which is the existing healing
    # behavior � and the indexer's own health guard refuses the fast path
    # when counters contradict the claim.
    if status == "ready":
        doc = await repositories_collection.find_one(
            {"_id": repository_id},
            {"index.file_count": 1, "index.chunk_count": 1,
             "index.symbol_count": 1, "index.quality": 1,
             "index.status": 1, "index.tree_sha": 1,
             "index.schema_version": 1},
        )
        index = (doc or {}).get("index") or {}
        quality = index.get("quality") or {}

        # CANONICAL health gate: a success claim is verified against its
        # own persisted counters. Zero inventory records under a success
        # claim, or parsed files with zero chunks AND zero symbols, mean
        # the index is corrupt � rebuild it instead of analyzing nothing.
        health = evaluate_persisted_index(index)
        if health.state is IndexState.CORRUPT_INDEX:
            return await run_repository_index(
                repository_id=repository_id,
                user_id=user_id,
                force=True,
            )

        # Schema verification: artifacts written by an older indexer mean
        # different things. Rebuild rather than mix generations.
        from app.config.settings import INDEX_SCHEMA_VERSION

        schema_current = index.get("schema_version") == INDEX_SCHEMA_VERSION

        # REVISION DRIFT: the caller bound this run to a specific tree and
        # the persisted index reflects an OLDER one � verify upstream via
        # an incremental run (the indexer's own fast-path decides whether
        # anything actually changed) instead of analyzing stale evidence.
        if (
            expected_tree_sha
            and index.get("tree_sha") != expected_tree_sha
        ):
            return await run_repository_index(
                repository_id=repository_id,
                user_id=user_id,
            )

        # ZERO-CALL reuse: when the caller knows the revision this job is
        # bound to and the persisted index already reflects exactly that
        # revision at the current schema, skip both the upstream snapshot
        # and the indexer's unchanged-detection entirely.
        if (
            expected_tree_sha
            and schema_current
            and health.state is IndexState.READY
        ):
            return {
                "status": "unchanged",
                "files": index.get("file_count", 0),
                "chunks": index.get("chunk_count", 0),
                "symbols": index.get("symbol_count", 0),
                "coverage_pct": quality.get("coverage_pct"),
                "index_status": quality.get("status") or status,
                "github_calls_used": 0,
            }

        if not schema_current:
            return await run_repository_index(
                repository_id=repository_id,
                user_id=user_id,
                force=True,
            )

        return {
            "status": "unchanged",
            "files": index.get("file_count", 0),
            "chunks": index.get("chunk_count", 0),
            "symbols": index.get("symbol_count", 0),
            "coverage_pct": quality.get("coverage_pct"),
            "index_status": quality.get("status") or status,
        }

    return await run_repository_index(
        repository_id=repository_id,
        user_id=user_id,
    )


async def start_repository_analysis_job(
    repo_url: str,
    user_id: ObjectId,
    force: bool = False,
) -> dict[str, Any]:
    repo = parse_repo_url(repo_url)
    # ONE metadata fetch feeds the public gate, identity and revision
    # binding; the tree fetch reuses it instead of re-fetching /repos.
    metadata = await fetch_repository_metadata(repo)
    # Public-only product gate: private repositories never create jobs or
    # persistent GitScrapper records. Raises RepositoryNotAccessible, which
    # routes map to the generic 404 shared with nonexistent repositories.
    ensure_public_repository(metadata)
    github_id = metadata["id"]

    # Source identity is the ACTUAL Git tree SHA from the tree ingestion
    # layer � never a timestamp. A timestamp says when; a tree SHA says what.
    tree_info = await fetch_repository_tree(repo, metadata=metadata)
    tree_sha = tree_info.get("tree_sha") or ""
    source_revision = {
        "tree_sha": tree_sha,
        "default_branch": metadata.get("default_branch"),
    }

    # Analysis identity: same revision AND compatible pipeline/schema/model
    # versions may reuse the previous completed analysis. Anything else �
    # new code, new prompt, new model, or an explicit force request � must
    # run fresh.
    analysis_identity = compute_aggregate_hash([
        str(github_id),
        tree_sha,
        ANALYSIS_PIPELINE_VERSION,
        ANALYSIS_SCHEMA_VERSION,
        settings.groq_model,
    ])

    if not force:
        latest_completed = await analysis_jobs_collection.find_one(
            {
                "user_id": user_id,
                "github_id": github_id,
                "analysis_identity": analysis_identity,
                "kind": "intelligence",
                "status": "completed",
            },
            sort=[("completed_at", -1)],
        )
        if latest_completed:
            return await get_analysis_job(latest_completed["job_id"], user_id, include_units=True)

    active = await analysis_jobs_collection.find_one(
        {
            "user_id": user_id,
            "github_id": github_id,
            "kind": "intelligence",
            "status": {"$in": ["queued", "running"]},
        },
        sort=[("created_at", -1)],
    )
    if active:
        return await get_analysis_job(active["job_id"], user_id, include_units=True)

    repository_doc = await repositories_collection.find_one_and_update(
        {"user_id": user_id, "github_id": github_id},
        {
            "$set": {
                "repo_url": repo_url,
                # Canonical identity fields � derived from the ACTUAL
                # GitHub metadata, not the user-supplied URL spelling.
                "canonical_url": f"https://github.com/{str(metadata.get('full_name') or '').lower()}",
                "identity_slug": str(metadata.get("full_name") or "").lower(),
                "name": metadata.get("name"),
                "full_name": metadata.get("full_name"),
                "owner": metadata.get("owner", {}).get("login"),
                "description": metadata.get("description"),
                "language": metadata.get("language"),
                "stars": metadata.get("stargazers_count", 0),
                "forks": metadata.get("forks_count", 0),
                "default_branch": metadata.get("default_branch", "main"),
                "html_url": metadata.get("html_url"),
                "updated_at": _now(),
            },
            "$setOnInsert": {
                "private": metadata.get("private", False),
                "status": "completed",
                "created_at": _now(),
                "index": {
                    "status": "not_started", "tree_sha": None, "started_at": None,
                    "completed_at": None, "error": None, "file_count": 0,
                    "chunk_count": 0, "symbol_count": 0,
                },
            },
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    repository_id = repository_doc["_id"]

    job_id = uuid.uuid4().hex
    await analysis_jobs_collection.insert_one(
        {
            "job_id": job_id,
            "kind": "intelligence",
            "user_id": user_id,
            "repository_id": repository_id,
            "repo_url": repo_url,
            # Canonical identity binding for this analysis run.
            "canonical_url": f"https://github.com/{str(metadata.get('full_name') or '').lower()}",
            "repository_slug": str(metadata.get("full_name") or "").lower(),
            "github_id": github_id,
            "name": metadata.get("name"),
            "full_name": metadata.get("full_name"),
            "owner": metadata.get("owner", {}).get("login"),
            "default_branch": metadata.get("default_branch", "main"),
            # Source revision: real Git tree SHA + explicit identity fields.
            "repository_sha": tree_sha,
            "source_revision": source_revision,
            "analysis_identity": analysis_identity,
            "pipeline_version": ANALYSIS_PIPELINE_VERSION,
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "force": bool(force),
            "description": metadata.get("description"),
            "language": metadata.get("language"),
            "status": "queued",
            "phase": "queued",
            "progress": 0,
            "total_units": 3,
            "completed_units": 0,
            "failed_units": 0,
            "diagnostics": {},
            "created_at": _now(),
            "updated_at": _now(),
        }
    )

    unit_specs = [
        ("Repository Index", 0),
        ("Staged Analysis (overview / modules / files / synthesis)", 1),
        ("Final Report", 2),
    ]
    unit_docs = []
    for display_name, order in unit_specs:
        unit_docs.append(
            {
                "unit_id": f"{job_id}:{order}",
                "job_id": job_id,
                "order": order,
                "path": display_name.lower().replace(" ", "_"),
                "display_name": display_name,
                "files": [],
                "status": "queued",
                "subchunk_progress": 0,
                "current_file": None,
                "created_at": _now(),
                "updated_at": _now(),
            }
        )
    await analysis_units_collection.insert_many(unit_docs)

    task = asyncio.create_task(
        _run_intelligence_job(job_id, repository_id, user_id, force=force)
    )
    async with TASKS_LOCK:
        ACTIVE_TASKS[job_id] = task

    return await get_analysis_job(job_id, user_id, include_units=True)


async def _execute_intelligence_job(
    job_id: str,
    repository_id: ObjectId,
    user_id: ObjectId,
    force: bool = False,
) -> None:
    try:
        await _update_job(job_id, status="running", phase="preparing", started_at=_now())

        # IDENTITY BINDING: this job may only analyze the repository (and,
        # where still true, the exact revision) it was created for. A
        # mismatch fails the run loudly instead of analyzing the wrong
        # codebase under the old identity.
        job_doc = await analysis_jobs_collection.find_one(
            {"job_id": job_id},
            {
                "github_id": 1,
                "repository_id": 1,
                "source_revision": 1,
                "analysis_identity": 1,
            },
        )
        repository = await repositories_collection.find_one({"_id": repository_id})
        if not repository:
            raise ValueError(
                "Repository record disappeared before analysis could run."
            )
        bound_github_id = (job_doc or {}).get("github_id")
        if (
            bound_github_id is not None
            and repository.get("github_id") is not None
            and repository["github_id"] != bound_github_id
        ):
            raise ValueError(
                "Repository identity mismatch: the job was created for "
                f"github_id {bound_github_id} but the record now holds "
                f"{repository.get('github_id')}. Start a new analysis."
            )

        # Unit 0 � ensure the index is current. If an index run is already
        # in flight (e.g. started by POST /analyze), wait for it instead of
        # starting a second concurrent run.
        unit_0 = f"{job_id}:0"
        await _update_unit(unit_0, status="running", subchunk_progress=10)

        index_result = await _ensure_indexed(
            repository_id,
            user_id,
            expected_tree_sha=((job_doc or {}).get("source_revision") or {}).get("tree_sha"),
        )
        coverage_note = (
            f", coverage {index_result['coverage_pct']}%"
            if index_result.get("coverage_pct") is not None
            else ""
        )
        index_reused = index_result.get("status") == "unchanged"
        await _update_unit(
            unit_0,
            status="completed",
            subchunk_progress=100,
            result={
                "summary": (
                    f"Index {'already up to date' if index_reused else 'completed'}: "
                    f"{index_result.get('files', 0)} files, "
                    f"{index_result.get('chunks', 0)} chunks, "
                    f"{index_result.get('symbols', 0)} symbols{coverage_note}."
                ),
                "file_count": index_result.get("files", 0),
                "index_status": index_result.get("index_status"),
                "coverage_pct": index_result.get("coverage_pct"),
                "index_reused": index_reused,
            },
        )
        await _update_job(job_id, completed_units=1, progress=25,
                          phase="index ready")

        # Unit 1 � staged LLM pipeline with progress fan-in.
        unit_1 = f"{job_id}:1"
        await _update_unit(unit_1, status="running", subchunk_status="waiting_for_ai")
        completed_stage_names: set[str] = set()

        async def stage_progress(stage: str, pct: float) -> None:
            if stage not in completed_stage_names and pct >= 99:
                completed_stage_names.add(stage)
            await _update_unit(
                unit_1,
                subchunk_progress=round(pct, 1),
                current_file=stage,
                subchunk_status=f"stage: {stage}",
            )
            # Job-level progress must reflect the staged work between unit 0
            # (25%) and unit 2 (85%); a flat 25% for minutes read as a hang.
            await _update_job(
                job_id,
                progress=round(25 + min(100.0, max(0.0, pct)) * 0.6, 1),
                phase=f"analysis: {stage}",
            )

        pipeline_result = await run_intelligence_pipeline(
            repository_id=repository_id,
            user_id=user_id,
            job_id=job_id,
            progress_cb=stage_progress,
            force_refresh=bool(force),
        )
        module_count = len(pipeline_result.get("module_summaries") or {})
        api_count = len((pipeline_result["analysis"].get("backend_apis") or []))
        await _update_unit(
            unit_1,
            status="completed",
            subchunk_progress=100,
            result={
                "summary": (
                    f"Staged analysis complete: overview, {module_count} modules, "
                    f"important files and architecture synthesis."
                ),
                "important_points": [
                    f"{api['method']} {api['path']}".strip()
                    for api in (pipeline_result["analysis"].get("backend_apis") or [])[:5]
                ],
            },
        )
        await _update_job(job_id, completed_units=2, progress=85,
                          phase="building final report")

        # Unit 2 � persist final analysis document.
        unit_2 = f"{job_id}:2"
        await _update_unit(unit_2, status="running")

        # ACTUAL revision: the analysis must be stamped with the tree the
        # index REALLY reflects after unit 0 � never blindly with the
        # revision captured at job creation (the repository may have
        # moved in between; unit 0 would have indexed the newer tree).
        refreshed = await repositories_collection.find_one(
            {"_id": repository_id},
            {"source_revision": 1, "index.tree_sha": 1},
        )
        actual_revision = dict((refreshed or {}).get("source_revision") or {})
        if not actual_revision.get("tree_sha"):
            refreshed_index_tree = (
                ((refreshed or {}).get("index") or {}).get("tree_sha")
            )
            if refreshed_index_tree:
                actual_revision["tree_sha"] = refreshed_index_tree
        bound_revision = (job_doc or {}).get("source_revision") or {}
        bound_tree_sha = bound_revision.get("tree_sha")
        revision_drifted = bool(
            actual_revision.get("tree_sha")
            and bound_tree_sha
            and actual_revision["tree_sha"] != bound_tree_sha
        )

        result_id = await persist_final_analysis(
            repository_id=repository_id,
            user_id=user_id,
            repository={
                "github_id": repository["github_id"],
                "repo_url": repository["repo_url"],
                "name": repository.get("name"),
                "full_name": repository.get("full_name"),
                "owner": repository.get("owner"),
                "default_branch": repository.get("default_branch", "main"),
            },
            pipeline_result=pipeline_result,
            job_id=job_id,
            source_revision=actual_revision or bound_revision,
            analysis_identity=(job_doc or {}).get("analysis_identity"),
        )
        important_count = len(pipeline_result["analysis"].get("important_files") or [])
        await _update_unit(
            unit_2,
            status="completed",
            subchunk_progress=100,
            result={
                "summary": (
                    f"Report persisted: {api_count} backend APIs detected, "
                    f"{important_count} important files."
                ),
                "issues": pipeline_result["analysis"].get("issues", []),
            },
        )

        # Machine-readable diagnostics for this run (persisted + API-visible).
        quality = pipeline_result.get("quality") or {}
        analysis_counts = quality.get("files") or {}
        diagnostics = {
            "source_revision": actual_revision or bound_revision,
            "revision_drifted": revision_drifted,
            "index": {
                "status": index_result.get("index_status")
                or quality.get("index_status"),
                "files": index_result.get("files", 0),
                "chunks": index_result.get("chunks", 0),
                "symbols": index_result.get("symbols", 0),
            },
            "analysis": {
                # llm_pipeline exposes this as files_selected; the old
                # "_selected_paths" key never existed in its result.
                "files_selected": pipeline_result.get("files_selected"),
                "files_failed": quality.get("llm_file_summaries_failed", 0),
            },
            "quality": {
                "state": quality.get("status"),
                "coverage_pct": quality.get("coverage_pct"),
            },
            "cache": {
                "index_reused": index_reused,
                "analysis_reused": False,
                "force_refresh": bool(force),
            },
        }
        # Enrich with persisted repository-wide counts when available.
        try:
            from app.intelligence.indexer import get_index_statistics

            stats = await get_index_statistics(repository_id)
            diagnostics["index"].update({
                "files": stats["files"],
                "chunks": stats["chunks"],
                "symbols": stats["symbols"],
                "edges": stats["edges"],
            })
        except Exception:  # noqa: BLE001 � diagnostics must never fail the job
            pass

        await _update_job(
            job_id,
            # "partial" analyses still complete as jobs � the honest status
            # travels inside the analysis document for the UI to expose.
            status="completed",
            phase="completed",
            progress=100,
            completed_units=3,
            statistics=pipeline_result["statistics"],
            analysis_status=quality.get("status"),
            quality=quality,
            validation_report=pipeline_result.get("validation_report"),
            result_id=str(result_id) if result_id else None,
            diagnostics=_json_safe(diagnostics),
            # The dashboard's report page reads `analysis` from the job
            # document itself � embed the full result for compatibility.
            analysis=pipeline_result["analysis"],
            completed_at=_now(),
        )
    except Exception as error:  # noqa: BLE001
        logger.error("intelligence_job_failed", extra={"job_id": job_id}, exc_info=error)
        await _update_job(
            job_id,
            status="failed",
            phase="failed",
            error=str(error)[:1000],
            completed_at=_now(),
        )
        for suffix in (0, 1, 2):
            await analysis_units_collection.update_many(
                {"job_id": job_id, "order": {"$lte": suffix}, "status": {"$in": ["queued", "running"]}},
                {"$set": {"status": "failed"}},
            )
    finally:
        async with TASKS_LOCK:
            ACTIVE_TASKS.pop(job_id, None)


async def _run_intelligence_job(
    job_id: str,
    repository_id: ObjectId,
    user_id: ObjectId,
    force: bool = False,
) -> None:
    """Lease-owning wrapper around the intelligence executor."""
    if not await acquire_job_lease(job_id):
        # Another live worker owns this job � never double-run.
        logger.info("intelligence_job_skip_owned", extra={"job_id": job_id})
        return

    async def _execute():
        await _execute_intelligence_job(job_id, repository_id, user_id, force=force)

    try:
        await _with_heartbeat(job_id, _execute)
    finally:
        async with TASKS_LOCK:
            ACTIVE_TASKS.pop(job_id, None)


# =====================================================
# FILE ANALYSIS JOBS (file-granular persistent intelligence)
# =====================================================
#
# One independently-progressing work unit per (repository, path, content,
# analysis version). Reuses THIS module's persistence, lease/heartbeat and
# startup-resume machinery � there is no second job system. Failure of one
# file's analysis never affects other files or repository availability.

FILE_ANALYSIS_KIND = FILE_ANALYSIS_JOB_KIND


async def start_file_analysis_job(
    repository_id: ObjectId,
    user_id: ObjectId,
    path: str,
    force: bool = False,
    enqueue_only: bool = False,
) -> dict[str, Any] | None:
    """Enqueue AI analysis for ONE file. Idempotent by construction:

    - an active job for this exact unit -> RUNNING (no duplicate created)
    - a current persisted result and not forced -> AVAILABLE (no Groq call)
    - otherwise -> (re)queue exactly one job for the unit.
    """
    from app.database.mongodb import repository_file_analyses_collection
    from app.intelligence.file_analysis import (
        FileAnalysisState,
        analysis_public_payload,
        get_file_analysis,
    )

    repository = await repositories_collection.find_one(
        {"_id": repository_id},
        {"repo_url": 1, "github_id": 1, "owner": 1, "name": 1},
    )
    if not repository:
        raise ValueError("Repository was not found.")

    record = await repository_files_collection.find_one(
        {"repository_id": repository_id, "path": path}
    )
    if not record:
        raise ValueError("File is not part of the indexed repository inventory.")

    if not record.get("parse_eligible", False) or record.get("is_binary"):
        return analysis_public_payload(
            FileAnalysisState.MISSING,
            None,
            reason=(
                "This file is not eligible for AI analysis "
                f"(category: {record.get('category') or 'unknown'})."
            ),
        )

    content_hash = record.get("content_hash") or ""
    github_sha = record.get("github_sha")
    repo_meta = await repositories_collection.find_one(
        {"_id": repository_id}, {"source_revision.tree_sha": 1}
    )
    tree_sha = ((repo_meta or {}).get("source_revision") or {}).get("tree_sha")

    analysis_identity = compute_file_analysis_identity(
        repository.get("github_id"), path, content_hash
    )
    dedupe_key = file_analysis_dedupe_key(repository_id, path, analysis_identity)

    existing = await get_file_analysis(repository_id, path)
    state = resolve_state_for_enqueue(existing, record)
    if state is FileAnalysisState.AVAILABLE and not force:
        if enqueue_only:
            return None
        return analysis_public_payload(FileAnalysisState.AVAILABLE, existing)

    active = await analysis_jobs_collection.find_one(
        {
            "dedupe_key": dedupe_key,
            "status": {"$in": ["queued", "running"]},
        }
    )
    if active:
        if enqueue_only:
            return None
        return analysis_public_payload(
            FileAnalysisState.RUNNING, existing, job_id=active["job_id"]
        )

    job_doc = {
        "job_id": uuid.uuid4().hex,
        "kind": FILE_ANALYSIS_KIND,
        # Work-unit uniqueness (partial unique index on dedupe_key).
        "dedupe_key": dedupe_key,
        "user_id": user_id,
        "repository_id": repository_id,
        "path": path,
        "canonical_url": (
            canonical_repo_url(
                (repository.get("owner") or "").lower(),
                (repository.get("name") or "").lower(),
            )
            if repository.get("owner") and repository.get("name")
            else None
        ),
        # Canonical identity binding consumed by _validate_index_job_binding.
        "repository_slug": (
            f"{(repository.get('owner') or '').lower()}/{(repository.get('name') or '').lower()}"
            if repository.get("owner") and repository.get("name")
            else None
        ),
        # Revision/content provenance bound at ENQUEUE time; the runner
        # verifies the fetched bytes still match before spending Groq.
        "expected_content_hash": content_hash,
        "expected_github_sha": github_sha,
        "tree_sha": tree_sha,
        "analysis_identity": analysis_identity,
        "analysis_version": FILE_ANALYSIS_VERSION,
        "model": settings.groq_model,
        "force": bool(force),
        "status": "queued",
        "phase": "queued",
        "progress": 0,
        "attempt": 1,
        "error": None,
        "created_at": _now(),
        "updated_at": _now(),
    }

    replaced_terminal = False
    if existing is not None:
        # Retry path: atomically replace ONLY a terminal predecessor so a
        # concurrently-revived active job can never be clobbered.
        terminal_states = {"completed", "failed"}
        previous_attempt = await analysis_jobs_collection.find_one(
            {"dedupe_key": dedupe_key, "status": {"$in": sorted(terminal_states)}}
        )
        if previous_attempt:
            job_doc["attempt"] = int(previous_attempt.get("attempt") or 0) + 1
            result = await analysis_jobs_collection.replace_one(
                {
                    "dedupe_key": dedupe_key,
                    "status": {"$in": sorted(terminal_states)},
                },
                job_doc,
            )
            replaced_terminal = result.modified_count > 0

    if not replaced_terminal:
        try:
            await analysis_jobs_collection.insert_one(job_doc)
        except DuplicateKeyError:
            # A concurrent request enqueued the same unit first � that job
            # IS this request's outcome; never create a second one.
            winner = await analysis_jobs_collection.find_one({"dedupe_key": dedupe_key})
            if winner:
                logger.info(
                    "file_analysis_job_duplicate_rejected",
                    extra={
                        "job_id": job_doc["job_id"],
                        "winner_job_id": winner.get("job_id"),
                        "repository_id": str(repository_id),
                        "path": path,
                    },
                )
                if enqueue_only:
                    return None
                return analysis_public_payload(
                    FileAnalysisState.RUNNING, existing, job_id=winner["job_id"]
                )
            raise

    if enqueue_only:
        logger.info(
            "file_analysis_job_enqueued",
            extra={
                "job_id": job_doc["job_id"],
                "repository_id": str(repository_id),
                "path": path,
            },
        )
        return None

    # Persisted running stub: a GET issued immediately after this POST must
    # observe RUNNING without depending on task scheduling.
    await mark_analysis_running(
        repository_id,
        user_id,
        path,
        job_id=job_doc["job_id"],
        analysis_identity=analysis_identity,
        github_sha=github_sha,
        content_hash=content_hash,
        tree_sha=tree_sha,
    )

    task = asyncio.create_task(_run_file_analysis_job(job_doc["job_id"], repository_id, user_id))
    async with TASKS_LOCK:
        ACTIVE_TASKS[job_doc["job_id"]] = task

    logger.info(
        "file_analysis_job_created",
        extra={
            "job_id": job_doc["job_id"],
            "repository_id": str(repository_id),
            "path": path,
            "attempt": job_doc["attempt"],
            "forced": bool(force),
        },
    )
    return analysis_public_payload(
        FileAnalysisState.RUNNING, existing, job_id=job_doc["job_id"]
    )


async def _schedule_repository_file_analysis(
    repository_id: ObjectId,
    user_id: ObjectId,
) -> int:
    """Enqueue file-analysis jobs for all eligible files in a repository.

    Called automatically after deterministic indexing completes. Uses the
    canonical inventory classification (parse_eligible, is_binary) � no
    repository-specific or language-specific logic. Returns the number of
    jobs enqueued. Failures are isolated per file and never propagate.
    """
    from app.config.settings import settings

    if not settings.file_analysis_auto_enabled:
        return 0

    cursor = repository_files_collection.find({"repository_id": repository_id})
    count = 0
    async for record in cursor:
        if not record.get("parse_eligible") or record.get("is_binary"):
            continue
        try:
            await start_file_analysis_job(
                repository_id,
                user_id,
                record["path"],
                force=False,
                enqueue_only=True,
            )
            count += 1
        except Exception:  # noqa: BLE001 � one file must not block others
            logger.warning(
                "auto_schedule_file_failed",
                extra={
                    "repository_id": str(repository_id),
                    "path": record.get("path"),
                },
            )
    return count


def resolve_state_for_enqueue(existing: dict | None, record: dict):
    """Enqueue-side state view (same rules as resolve_file_analysis_state,
    minus the active-job branch which is checked separately)."""
    from app.intelligence.file_analysis import (
        FileAnalysisState,
        provenance_is_current,
    )

    if not existing:
        return FileAnalysisState.MISSING
    if existing.get("status") == "completed":
        return (
            FileAnalysisState.AVAILABLE
            if provenance_is_current(record, existing)
            else FileAnalysisState.STALE
        )
    if existing.get("status") == "failed":
        return (
            FileAnalysisState.FAILED
            if provenance_is_current(record, existing)
            else FileAnalysisState.MISSING
        )
    return FileAnalysisState.MISSING


async def _run_file_analysis_job(
    job_id: str,
    repository_id: ObjectId,
    user_id: ObjectId,
) -> None:
    import time as _time

    t0 = _time.monotonic()

    if not await acquire_job_lease(job_id):
        logger.info("file_analysis_job_skip_owned", extra={"job_id": job_id})
        return

    job_doc = await analysis_jobs_collection.find_one(
        {"job_id": job_id}, {"attempt": 1, "path": 1}
    )
    attempt = (job_doc or {}).get("attempt", 1)
    path_hint = (job_doc or {}).get("path", "?")
    _repo = str(repository_id)

    logger.info(
        "file_analysis_claimed",
        extra={
            "job_id": job_id, "repository_id": _repo,
            "path": path_hint, "attempt": attempt,
            "elapsed_ms": round((_time.monotonic() - t0) * 1000),
        },
    )

    async def _execute() -> None:
        from app.services.ai_service import analyze_code
        from app.services.repository_service import fetch_file_content
        from app.services.cache_manager import compute_content_hash

        t_exec = _time.monotonic()

        try:
            await _validate_index_job_binding(job_id, repository_id)
            await _update_job(job_id, status="running", phase="fetching", started_at=_now())

            job = await analysis_jobs_collection.find_one({"job_id": job_id})
            if not job:
                raise ValueError("File analysis job record is missing.")

            repository = await repositories_collection.find_one(
                {"_id": repository_id}, {"repo_url": 1, "github_id": 1}
            )
            if not repository:
                raise ValueError("Repository was deleted before analysis could run.")

            path = job["path"]

            # ---- Fetch -------------------------------------------------
            logger.info(
                "file_analysis_fetch_started",
                extra={
                    "job_id": job_id, "repository_id": _repo,
                    "path": path, "attempt": attempt,
                    "elapsed_ms": round((_time.monotonic() - t_exec) * 1000),
                },
            )
            file_data = await fetch_file_content(
                repo_url=repository["repo_url"], file_path=path
            )
            if file_data.get("is_binary"):
                raise ValueError("Refusing AI analysis of binary content.")

            full_text = file_data.get("content") or ""
            fetched_hash = compute_content_hash(full_text)
            expected_hash = job.get("expected_content_hash")
            expected_sha = job.get("expected_github_sha")
            fetched_sha = file_data.get("sha")

            logger.info(
                "file_analysis_fetch_completed",
                extra={
                    "job_id": job_id, "repository_id": _repo,
                    "path": path, "attempt": attempt,
                    "content_length": len(full_text),
                    "elapsed_ms": round((_time.monotonic() - t_exec) * 1000),
                },
            )

            # REVISION GUARD: the file changed between enqueue and execution.
            # Never silently analyze different bytes than the caller asked
            # about — fail loudly; retry binds the fresh identity.
            content_drifted = expected_hash is not None and fetched_hash != expected_hash
            sha_drifted = (
                expected_sha and fetched_sha and expected_sha != fetched_sha
            )
            if content_drifted or sha_drifted:
                raise ValueError(
                    "The file changed after analysis was requested; the queued "
                    "analysis is stale. Retry to analyze the current version."
                )

            logger.info(
                "file_analysis_revision_validated",
                extra={
                    "job_id": job_id, "repository_id": _repo,
                    "path": path, "attempt": attempt,
                    "elapsed_ms": round((_time.monotonic() - t_exec) * 1000),
                },
            )

            truncated = len(full_text) > MAX_ANALYSIS_SOURCE_CHARS
            analysis_text = full_text[:MAX_ANALYSIS_SOURCE_CHARS] if truncated else full_text

            # ---- Analyze -----------------------------------------------
            await _update_job(job_id, phase="analyzing", progress=40)
            logger.info(
                "file_analysis_started",
                extra={
                    "job_id": job_id, "repository_id": _repo,
                    "path": path, "attempt": attempt,
                    "elapsed_ms": round((_time.monotonic() - t_exec) * 1000),
                },
            )
            result = await analyze_code(code=analysis_text, file_path=path)

            tree_sha = job.get("tree_sha")
            await persist_completed_analysis(
                repository_id,
                user_id,
                path,
                job_id=job_id,
                analysis_identity=job.get("analysis_identity"),
                result=result,
                github_sha=fetched_sha or expected_sha,
                content_hash=fetched_hash,
                tree_sha=tree_sha,
                truncated_source=truncated,
            )
            logger.info(
                "file_analysis_persisted",
                extra={
                    "job_id": job_id, "repository_id": _repo,
                    "path": path, "attempt": attempt,
                    "elapsed_ms": round((_time.monotonic() - t_exec) * 1000),
                },
            )
            await _update_job(
                job_id,
                status="completed",
                phase="completed",
                progress=100,
                completed_at=_now(),
            )
            logger.info(
                "file_analysis_completed",
                extra={
                    "job_id": job_id, "repository_id": _repo,
                    "path": path, "attempt": attempt,
                    "elapsed_ms": round((_time.monotonic() - t_exec) * 1000),
                },
            )

        except Exception as error:  # noqa: BLE001 — failure isolation per file
            error_message = str(error)[:1000]
            logger.error(
                "file_analysis_failed",
                extra={
                    "job_id": job_id, "repository_id": _repo,
                    "path": path_hint, "attempt": attempt,
                    "error": error_message,
                    "elapsed_ms": round((_time.monotonic() - t_exec) * 1000),
                },
                exc_info=error,
            )
            await _update_job(
                job_id,
                status="failed",
                phase="failed",
                error=error_message,
                completed_at=_now(),
            )
            # Persist the localized failure on the analysis document so the
            # API can expose FAILED + retry without consulting job internals.
            try:
                job = await analysis_jobs_collection.find_one(
                    {"job_id": job_id}, {"path": 1, "analysis_identity": 1,
                                         "expected_content_hash": 1,
                                         "expected_github_sha": 1, "tree_sha": 1}
                )
                if job:
                    await persist_failed_analysis(
                        repository_id,
                        user_id,
                        job["path"],
                        job_id=job_id,
                        analysis_identity=job.get("analysis_identity"),
                        error=error_message,
                        github_sha=job.get("expected_github_sha"),
                        content_hash=job.get("expected_content_hash"),
                        tree_sha=job.get("tree_sha"),
                    )
            except Exception:  # noqa: BLE001 — never mask the original error
                pass

    try:
        await _with_heartbeat(job_id, _execute)
    finally:
        logger.info(
            "file_analysis_lease_released",
            extra={
                "job_id": job_id, "repository_id": _repo,
                "path": path_hint, "attempt": attempt,
                "elapsed_ms": round((_time.monotonic() - t0) * 1000),
            },
        )


async def get_analysis_job(
    job_id: str,
    user_id: ObjectId,
    include_units: bool = True,
) -> dict[str, Any]:
    job = await analysis_jobs_collection.find_one({"job_id": job_id, "user_id": user_id})
    if not job:
        raise ValueError("Analysis job not found.")

    result: dict[str, Any] = {"job": _json_safe(job)}
    if include_units:
        units_cursor = analysis_units_collection.find({"job_id": job_id}).sort("order", 1)
        units = [unit async for unit in units_cursor]
        result["units"] = _json_safe(units)

        # Attach the persisted final analysis. A job maps to EXACTLY ONE
        # result: prefer the job_id-keyed document; only fall back to the
        # legacy user+repo pointer for jobs that predate result identity.
        if job.get("status") == "completed" and job.get("kind") == "intelligence":
            from app.database.mongodb import repository_analyses_collection

            analysis_doc = None
            if job.get("result_id"):
                try:
                    analysis_doc = await repository_analyses_collection.find_one(
                        {"_id": ObjectId(job["result_id"]), "user_id": user_id}
                    )
                except Exception:  # noqa: BLE001 -- malformed id -> fallback
                    analysis_doc = None
            if analysis_doc is None:
                analysis_doc = await repository_analyses_collection.find_one(
                    {"user_id": user_id, "github_id": job.get("github_id")}
                )
            if analysis_doc:
                result["analysis"] = _json_safe(analysis_doc.get("analysis"))
                result["statistics"] = _json_safe(analysis_doc.get("statistics"))

    return result


def _job_payload(job: dict) -> dict[str, Any]:
    return {
        "job_id": job["job_id"],
        "status": job.get("status"),
        "kind": job.get("kind"),
        "progress": job.get("progress", 0),
    }


# =====================================================
# STARTUP RESUME
# =====================================================

async def resume_pending_jobs() -> None:
    cursor = analysis_jobs_collection.find({"status": {"$in": ["queued", "running"]}})
    jobs = [job async for job in cursor]

    for job in jobs:
        job_id = job["job_id"]
        kind = job.get("kind", "intelligence")
        async with TASKS_LOCK:
            if job_id in ACTIVE_TASKS:
                continue

        if kind == "index":
            task = asyncio.create_task(
                _run_index_job(
                    job_id,
                    job["repository_id"],
                    job["user_id"],
                    force=False,
                )
            )
        elif kind == FILE_ANALYSIS_KIND:
            # File-analysis jobs are claimed by the bounded
            # FileAnalysisScheduler, not by resume_pending_jobs. Skipping
            # here prevents unbounded task creation on restart.
            continue
        else:
            task = asyncio.create_task(
                _run_intelligence_job(job_id, job["repository_id"], job["user_id"])
            )

        async with TASKS_LOCK:
            ACTIVE_TASKS[job_id] = task
