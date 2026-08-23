import hashlib
from datetime import datetime, timezone

from bson import ObjectId

from app.core.logging import get_logger
from app.database.mongodb import (
    repository_files_collection,
    repository_summaries_collection,
    repositories_collection,
)

logger = get_logger("cache")


# =====================================================
# CONTENT HASHING
# =====================================================

def compute_content_hash(content: str) -> str:
    """SHA-256 hash of a content string."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def compute_aggregate_hash(hashes: list[str]) -> str:
    """Single hash derived from a sorted list of content hashes.

    Used as the cache key for module-level and repo-level summaries:
    if any member file changes, the aggregate hash changes.
    """
    sorted_hashes = sorted(hashes)
    aggregate_string = "".join(sorted_hashes)
    return compute_content_hash(aggregate_string)


# =====================================================
# SUMMARY CACHE (MongoDB-backed, hash validated)
# =====================================================

async def get_cached_summary(
    repository_id: ObjectId,
    level: str,
    target: str,
    content_hash: str,
) -> str | None:
    """Return a cached summary when the stored content hash matches.

    level: "repository" | "module" | "file" | "architecture" | "flow"
    target: "/" for repo, module path, file path, or stage name.
    """
    try:
        doc = await repository_summaries_collection.find_one(
            {
                "repository_id": repository_id,
                "level": level,
                "target": target,
                "content_hash": content_hash,
            }
        )
        return doc.get("summary") if doc else None
    except Exception as error:
        # Infrastructure failure must be a LOUD cache miss, not a silent
        # one — otherwise broken reads masquerade as stale-free misses.
        logger.warning("cache_read_failed", extra={"error": str(error)[:200]})
        return None


async def set_cached_summary(
    repository_id: ObjectId,
    level: str,
    target: str,
    content_hash: str,
    summary,
    metadata: dict | None = None,
) -> None:
    """Upsert a summary. `summary` may be a string or JSON-serializable object."""
    try:
        now = datetime.now(timezone.utc)
        update_doc = {
            "$set": {
                "repository_id": repository_id,
                "level": level,
                "target": target,
                "content_hash": content_hash,
                "summary": summary,
                "updated_at": now,
            },
            "$setOnInsert": {
                "created_at": now,
            },
        }
        if metadata:
            update_doc["$set"]["metadata"] = metadata

        await repository_summaries_collection.update_one(
            {
                "repository_id": repository_id,
                "level": level,
                "target": target,
            },
            update_doc,
            upsert=True,
        )
    except Exception:
        pass


async def invalidate_summaries(
    repository_id: ObjectId,
    level: str | None = None,
    target_prefix: str | None = None,
) -> int:
    """Invalidate cached summaries, optionally scoped by level or path prefix."""
    try:
        query: dict = {"repository_id": repository_id}
        if level:
            query["level"] = level
        if target_prefix:
            query["target"] = {"$regex": f"^{target_prefix}"}

        result = await repository_summaries_collection.delete_many(query)
        return result.deleted_count
    except Exception:
        return 0


# =====================================================
# FILE-LEVEL CACHE CHECKS
# NOTE: files are keyed by the canonical "path" field.
# =====================================================

async def get_unchanged_files(
    repository_id: ObjectId,
    file_hashes: dict[str, str],
) -> set[str]:
    """Given {path: content_hash}, return paths whose stored hash matches."""
    try:
        if not file_hashes:
            return set()

        unchanged = set()
        paths = list(file_hashes.keys())
        cursor = repository_files_collection.find(
            {
                "repository_id": repository_id,
                "path": {"$in": paths},
            },
            {"path": 1, "content_hash": 1},
        )
        async for doc in cursor:
            path = doc.get("path")
            cached_hash = doc.get("content_hash")
            if path and cached_hash and file_hashes.get(path) == cached_hash:
                unchanged.add(path)
        return unchanged
    except Exception:
        return set()


async def get_cached_file_summary(
    repository_id: ObjectId,
    file_path: str,
    content_hash: str,
) -> str | None:
    """Cached per-file LLM summary, valid only while content_hash matches."""
    try:
        doc = await repository_files_collection.find_one(
            {
                "repository_id": repository_id,
                "path": file_path,
                "file_summary_hash": content_hash,
            },
            {"file_summary": 1},
        )
        return doc.get("file_summary") if doc else None
    except Exception:
        return None


async def set_cached_file_summary(
    repository_id: ObjectId,
    file_path: str,
    content_hash: str,
    summary,
) -> None:
    """Store a per-file LLM summary on the file document."""
    try:
        await repository_files_collection.update_one(
            {
                "repository_id": repository_id,
                "path": file_path,
            },
            {
                "$set": {
                    "file_summary": summary,
                    "file_summary_hash": content_hash,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
    except Exception:
        pass


# =====================================================
# REPOSITORY-LEVEL TREE CACHE
# NOTE: the tree SHA lives at repositories.index.tree_sha.
# =====================================================

async def is_tree_unchanged(
    repository_id: ObjectId,
    current_tree_sha: str,
) -> bool:
    try:
        doc = await repositories_collection.find_one(
            {"_id": repository_id},
            {"index.tree_sha": 1},
        )
        if not doc:
            return False
        index = doc.get("index") or {}
        return index.get("tree_sha") == current_tree_sha
    except Exception:
        return False


async def update_tree_sha(repository_id: ObjectId, tree_sha: str) -> None:
    try:
        await repositories_collection.update_one(
            {"_id": repository_id},
            {
                "$set": {
                    "index.tree_sha": tree_sha,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
    except Exception:
        pass


# =====================================================
# BULK OPERATIONS / CLEANUP
# =====================================================

async def get_all_cached_summaries(
    repository_id: ObjectId,
    level: str | None = None,
) -> list[dict]:
    try:
        query = {"repository_id": repository_id}
        if level:
            query["level"] = level

        cursor = repository_summaries_collection.find(query)
        results = []
        async for doc in cursor:
            results.append(doc)
        return results
    except Exception:
        return []


async def cleanup_stale_cache(
    repository_id: ObjectId,
    valid_targets: set[str],
) -> int:
    """Remove summaries whose target no longer exists in the repository.

    Only touches non-repository levels; the repo overview uses "/" which is
    always valid while the repository itself exists.
    """
    try:
        if not valid_targets:
            return 0

        query = {
            "repository_id": repository_id,
            "level": {"$ne": "repository"},
            "target": {"$nin": list(valid_targets)},
        }
        result = await repository_summaries_collection.delete_many(query)
        return result.deleted_count
    except Exception:
        return 0
