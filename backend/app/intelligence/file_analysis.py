"""Persistent per-file AI analysis: identity, state machine, persistence.

A file analysis is durable intelligence bound to a stable provenance tuple:

    repository + path + content identity + analysis version + model

State vocabulary (the ONLY states the API exposes):

    AVAILABLE  persisted result whose provenance still matches the current
               inventory record and the current analysis version/model
    RUNNING    an active job exists for this exact work unit
    MISSING    no usable result exists (never analyzed, or the file is not
               eligible for AI analysis)
    FAILED     the most recent attempt for THIS content/version failed; the
               error is surfaced and retry is allowed
    STALE      a result exists but its provenance no longer proves it
               describes the current file content — it must never be shown
               as current analysis

Staleness is CONTENT-based, not revision-based on purpose: when a repository
moves to a new tree SHA but a file's bytes are unchanged, its existing
analysis remains valid (retention rule). Only changed content invalidates.

This module is deliberately free of I/O orchestration side effects except
the explicitly-marked persistence helpers, so the state logic is unit-testable.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from bson import ObjectId

from app.config.settings import FILE_ANALYSIS_VERSION, settings
from app.services.cache_manager import compute_aggregate_hash


class FileAnalysisState(str, Enum):
    AVAILABLE = "available"
    RUNNING = "running"
    MISSING = "missing"
    FAILED = "failed"
    STALE = "stale"


# Hard ceiling on source text sent for one file analysis. analyze_code()
# chunks internally, but unbounded fetches would be a memory/DoS hazard.
MAX_ANALYSIS_SOURCE_CHARS = 400_000

FILE_ANALYSIS_JOB_KIND = "file_analysis"


def file_analysis_dedupe_key(
    repository_id: ObjectId,
    path: str,
    analysis_identity: str,
) -> str:
    """Work-unit identity string enforced by the unique index on
    analysis_jobs.dedupe_key (duplicate-proof under concurrent requests,
    double-clicks, retries and worker restarts)."""
    return f"{FILE_ANALYSIS_JOB_KIND}:{repository_id}:{path}:{analysis_identity}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def compute_file_analysis_identity(
    github_id,
    path: str,
    content_hash: str,
) -> str:
    """Stable work-unit identity: repository + file + content + versions.

    Never timestamp-based: identical inputs collapse to one logical unit,
    so retries and duplicate requests cannot create duplicate work.
    """
    return compute_aggregate_hash(
        [
            str(github_id),
            path,
            content_hash or "",
            FILE_ANALYSIS_VERSION,
            settings.groq_model,
        ]
    )


def provenance_is_current(
    record: dict[str, Any] | None,
    analysis: dict[str, Any] | None,
) -> bool:
    """Does stored analysis provenance prove it describes this file NOW?

    Compares GitHub blob SHAs when both sides have them (exact,
    truncation-immune), otherwise falls back to content hashes. A missing
    match is treated conservatively as stale: re-analysis is always safe;
    presenting wrong-vintage output as current is not.
    """
    if not analysis:
        return False
    record_sha = (record or {}).get("github_sha")
    analysis_sha = analysis.get("github_sha")
    if record_sha and analysis_sha:
        return record_sha == analysis_sha
    record_hash = (record or {}).get("content_hash")
    analysis_hash = analysis.get("content_hash")
    if not record_hash or not analysis_hash:
        # No comparable provenance at all -> cannot prove currency.
        return False
    return record_hash == analysis_hash


def resolve_file_analysis_state(
    record: dict[str, Any] | None,
    analysis: dict[str, Any] | None,
    has_active_job: bool,
) -> FileAnalysisState:
    """Canonical state resolution. Pure function of persisted facts.

    `record` is the current canonical inventory document for the path
    (None when the path is unknown to the inventory). `analysis` is the
    persisted analysis document (may be None). `has_active_job` says
    whether an active (queued/running) job exists for this exact unit.
    """
    if has_active_job:
        return FileAnalysisState.RUNNING

    if record and not record.get("parse_eligible", False):
        # Binary/generated/vendor/oversized content never enters AI
        # analysis — an honest MISSING with a reason, not an error.
        return FileAnalysisState.MISSING

    if not analysis:
        return FileAnalysisState.MISSING

    if analysis.get("status") == "completed":
        if provenance_is_current(record, analysis):
            return FileAnalysisState.AVAILABLE
        return FileAnalysisState.STALE

    if analysis.get("status") == "failed":
        if provenance_is_current(record, analysis):
            return FileAnalysisState.FAILED
        # The failure described older content; treat like never analyzed.
        return FileAnalysisState.MISSING

    if analysis.get("status") == "running":
        # Persisted running stub without a live job (crashed worker whose
        # job lease expired). Not resolvable here — callers decide resume.
        return FileAnalysisState.RUNNING

    return FileAnalysisState.MISSING


def analysis_public_payload(
    state: FileAnalysisState,
    analysis: dict[str, Any] | None,
    job_id: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """API shape for file-analysis state. Internal job internals are NOT
    leaked — only the explicit state plus user-relevant fields."""
    payload: dict[str, Any] = {"state": state.value}
    if job_id:
        payload["job_id"] = job_id
    if reason:
        payload["reason"] = reason

    if state is FileAnalysisState.AVAILABLE and analysis:
        payload["analysis"] = analysis.get("result")
        payload["analyzed_at"] = analysis.get("updated_at")
    elif state is FileAnalysisState.FAILED and analysis:
        payload["error"] = analysis.get("error") or "File analysis failed."
        payload["failed_at"] = analysis.get("updated_at")
    elif state is FileAnalysisState.STALE and analysis:
        # Stale results are never presented as current analysis.
        payload["reason"] = reason or (
            "Stored analysis was generated from an older version of this file."
        )

    return payload


# =====================================================
# PERSISTENCE HELPERS
# =====================================================

async def get_file_analysis(repository_id: ObjectId, path: str) -> dict | None:
    from app.database.mongodb import repository_file_analyses_collection

    return await repository_file_analyses_collection.find_one(
        {"repository_id": repository_id, "path": path}
    )


async def mark_analysis_running(
    repository_id: ObjectId,
    user_id: ObjectId,
    path: str,
    *,
    job_id: str,
    analysis_identity: str,
    github_sha: str | None,
    content_hash: str | None,
    tree_sha: str | None,
) -> None:
    """Upsert the running stub BEFORE returning from the enqueue call so a
    GET immediately after POST observes RUNNING even if the worker task has
    not been scheduled yet."""
    from app.database.mongodb import repository_file_analyses_collection

    await repository_file_analyses_collection.update_one(
        {"repository_id": repository_id, "path": path},
        {
            "$set": {
                "user_id": user_id,
                "status": "running",
                "job_id": job_id,
                "analysis_identity": analysis_identity,
                "analysis_version": FILE_ANALYSIS_VERSION,
                "model": settings.groq_model,
                "github_sha": github_sha,
                "content_hash": content_hash,
                "tree_sha": tree_sha,
                "updated_at": _now(),
            },
            "$setOnInsert": {"created_at": _now()},
        },
        upsert=True,
    )


async def persist_completed_analysis(
    repository_id: ObjectId,
    user_id: ObjectId,
    path: str,
    *,
    job_id: str,
    analysis_identity: str,
    result: dict,
    github_sha: str | None,
    content_hash: str | None,
    tree_sha: str | None,
    truncated_source: bool,
) -> None:
    from app.database.mongodb import repository_file_analyses_collection

    await repository_file_analyses_collection.update_one(
        {"repository_id": repository_id, "path": path},
        {
            "$set": {
                "user_id": user_id,
                "status": "completed",
                "job_id": job_id,
                "analysis_identity": analysis_identity,
                "analysis_version": FILE_ANALYSIS_VERSION,
                "model": settings.groq_model,
                "result": result,
                "error": None,
                "github_sha": github_sha,
                "content_hash": content_hash,
                "tree_sha": tree_sha,
                "truncated_source": truncated_source,
                "updated_at": _now(),
            },
            "$setOnInsert": {"created_at": _now()},
        },
        upsert=True,
    )


async def persist_failed_analysis(
    repository_id: ObjectId,
    user_id: ObjectId,
    path: str,
    *,
    job_id: str,
    analysis_identity: str,
    error: str,
    github_sha: str | None,
    content_hash: str | None,
    tree_sha: str | None,
) -> None:
    from app.database.mongodb import repository_file_analyses_collection

    await repository_file_analyses_collection.update_one(
        {"repository_id": repository_id, "path": path},
        {
            "$set": {
                "user_id": user_id,
                "status": "failed",
                "job_id": job_id,
                "analysis_identity": analysis_identity,
                "analysis_version": FILE_ANALYSIS_VERSION,
                "model": settings.groq_model,
                "error": (error or "File analysis failed.")[:1000],
                "github_sha": github_sha,
                "content_hash": content_hash,
                "tree_sha": tree_sha,
                "updated_at": _now(),
            },
            "$setOnInsert": {"created_at": _now()},
        },
        upsert=True,
    )


async def count_file_analyses(repository_id: ObjectId) -> dict[str, int]:
    """Progressive-evidence counters for the repository intelligence surface."""
    from app.database.mongodb import repository_file_analyses_collection

    available = await repository_file_analyses_collection.count_documents(
        {"repository_id": repository_id, "status": "completed"}
    )
    failed = await repository_file_analyses_collection.count_documents(
        {"repository_id": repository_id, "status": "failed"}
    )
    running = await repository_file_analyses_collection.count_documents(
        {"repository_id": repository_id, "status": "running"}
    )
    return {
        "available": available,
        "failed": failed,
        "running": running,
    }
