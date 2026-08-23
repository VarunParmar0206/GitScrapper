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

from app.config.settings import (
    ANALYSIS_PIPELINE_VERSION,
    ANALYSIS_SCHEMA_VERSION,
    settings,
)
from app.core.logging import get_logger
from app.database.mongodb import (
    analysis_jobs_collection,
    analysis_units_collection,
    repositories_collection,
)
from app.intelligence.indexer import run_repository_index
from app.intelligence.ingestion import (
    fetch_repository_metadata,
    fetch_repository_tree,
    parse_repo_url,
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
    await analysis_jobs_collection.insert_one(
        {
            "job_id": job_id,
            "kind": "index",
            "user_id": user_id,
            "repository_id": repository_id,
            "repo_url": (await repositories_collection.find_one(
                {"_id": repository_id}, {"repo_url": 1}
            ) or {}).get("repo_url"),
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


async def _run_index_job(
    job_id: str,
    repository_id: ObjectId,
    user_id: ObjectId,
    force: bool,
) -> None:
    if not await acquire_job_lease(job_id):
        # Another live worker owns this job — do not double-run.
        logger.info("index_job_skip_owned", extra={"job_id": job_id})
        return

    async def _execute() -> None:
        try:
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

async def _ensure_indexed(repository_id: ObjectId, user_id: ObjectId) -> dict:
    """Guarantee the repository has a ready index.

    - ready + tree matches -> nothing to do (the indexer short-circuits).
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
    # used as the basis for analysis — surface it to the caller.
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

    if status == "ready":
        doc = await repositories_collection.find_one(
            {"_id": repository_id},
            {"index.file_count": 1, "index.chunk_count": 1,
             "index.symbol_count": 1, "index.quality": 1,
             "index.schema_version": 1},
        )
        index = (doc or {}).get("index") or {}
        quality = index.get("quality") or {}

        # Completeness verification: an index that claims to be ready but
        # holds no files is stale/corrupt — rebuild it instead of trusting it.
        if not index.get("file_count"):
            return await run_repository_index(
                repository_id=repository_id,
                user_id=user_id,
                force=True,
            )

        # Schema verification: artifacts written by an older indexer mean
        # different things. Rebuild rather than mix generations.
        from app.config.settings import INDEX_SCHEMA_VERSION

        if index.get("schema_version") != INDEX_SCHEMA_VERSION:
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
            "index_status": quality.get("status") or "ready",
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
    metadata = await fetch_repository_metadata(repo)
    # Public-only product gate: private repositories never create jobs or
    # persistent GitScrapper records. Raises RepositoryNotAccessible, which
    # routes map to the generic 404 shared with nonexistent repositories.
    ensure_public_repository(metadata)
    github_id = metadata["id"]

    # Source identity is the ACTUAL Git tree SHA from the tree ingestion
    # layer — never a timestamp. A timestamp says when; a tree SHA says what.
    tree_info = await fetch_repository_tree(repo)
    tree_sha = tree_info.get("tree_sha") or ""
    source_revision = {
        "tree_sha": tree_sha,
        "default_branch": metadata.get("default_branch"),
    }

    # Analysis identity: same revision AND compatible pipeline/schema/model
    # versions may reuse the previous completed analysis. Anything else —
    # new code, new prompt, new model, or an explicit force request — must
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

        # Unit 0 — ensure the index is current. If an index run is already
        # in flight (e.g. started by POST /analyze), wait for it instead of
        # starting a second concurrent run.
        unit_0 = f"{job_id}:0"
        await _update_unit(unit_0, status="running", subchunk_progress=10)

        index_result = await _ensure_indexed(repository_id, user_id)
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

        # Unit 1 — staged LLM pipeline with progress fan-in.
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

        # Unit 2 — persist final analysis document.
        unit_2 = f"{job_id}:2"
        await _update_unit(unit_2, status="running")
        repository = await repositories_collection.find_one({"_id": repository_id})
        job_doc = await analysis_jobs_collection.find_one(
            {"job_id": job_id},
            {"source_revision": 1, "analysis_identity": 1},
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
            source_revision=(job_doc or {}).get("source_revision") or {},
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
        # The revision lives on the job document, not in this function's
        # scope — referencing the bare name here was a NameError that
        # failed otherwise-successful jobs.
        diagnostics = {
            "source_revision": (job_doc or {}).get("source_revision") or {},
            "index": {
                "status": index_result.get("index_status")
                or quality.get("index_status"),
                "files": index_result.get("files", 0),
                "chunks": index_result.get("chunks", 0),
                "symbols": index_result.get("symbols", 0),
            },
            "analysis": {
                "files_selected": len(pipeline_result.get("_selected_paths", [])) or None,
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
        except Exception:  # noqa: BLE001 — diagnostics must never fail the job
            pass

        await _update_job(
            job_id,
            # "partial" analyses still complete as jobs — the honest status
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
            # document itself — embed the full result for compatibility.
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
        # Another live worker owns this job — never double-run.
        logger.info("intelligence_job_skip_owned", extra={"job_id": job_id})
        return

    async def _execute():
        await _execute_intelligence_job(job_id, repository_id, user_id, force=force)

    try:
        await _with_heartbeat(job_id, _execute)
    finally:
        async with TASKS_LOCK:
            ACTIVE_TASKS.pop(job_id, None)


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
                except Exception:  # noqa: BLE001 — malformed id → fallback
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
        else:
            task = asyncio.create_task(
                _run_intelligence_job(job_id, job["repository_id"], job["user_id"])
            )

        async with TASKS_LOCK:
            ACTIVE_TASKS[job_id] = task
