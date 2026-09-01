from pymongo import AsyncMongoClient, TEXT, ASCENDING

from app.config.settings import settings
from app.core.logging import get_logger


logger = get_logger("db")

client = AsyncMongoClient(settings.mongo_uri)

database = client[settings.database_name]


# =====================================================
# CORE COLLECTIONS
# =====================================================

users_collection = database["users"]

repositories_collection = database["repositories"]

repository_analyses_collection = database["repository_analyses"]

analysis_jobs_collection = database["analysis_jobs"]

analysis_units_collection = database["analysis_units"]


# =====================================================
# REPOSITORY INTELLIGENCE / INDEX COLLECTIONS
# =====================================================

repository_files_collection = database["repository_files"]

# Persistent per-file AI analysis (one current result per repository+path,
# revision/provenance-stamped). Distinct from repository_summaries, which is
# a regenerable content-hash cache without status/provenance semantics.
repository_file_analyses_collection = database["repository_file_analyses"]

repository_chunks_collection = database["repository_chunks"]

repository_symbols_collection = database["repository_symbols"]

repository_edges_collection = database["repository_edges"]

repository_modules_collection = database["repository_modules"]

repository_chat_sessions_collection = database["repository_chat_sessions"]

repository_chat_messages_collection = database["repository_chat_messages"]

repository_summaries_collection = database["repository_summaries"]

repository_tech_detections_collection = database["repository_tech_detections"]


# =====================================================
# INDEXES
# Created once at startup. Idempotent.
# =====================================================

def _index_spec(collection, keys, **kwargs):
    return collection, keys, kwargs


INDEX_SPECS = [
    # Auth / core
    _index_spec(users_collection, [("email", ASCENDING)], unique=True),

    _index_spec(
        repositories_collection,
        [("user_id", ASCENDING), ("github_id", ASCENDING)],
        unique=True,
    ),

    _index_spec(
        repository_analyses_collection,
        [("user_id", ASCENDING), ("github_id", ASCENDING)],
    ),

    # Jobs
    _index_spec(analysis_jobs_collection, [("job_id", ASCENDING)], unique=True),
    _index_spec(
        analysis_jobs_collection,
        [("user_id", ASCENDING), ("github_id", ASCENDING), ("status", ASCENDING)],
    ),
    _index_spec(analysis_jobs_collection, [("repository_id", ASCENDING), ("kind", ASCENDING)]),
    # Lease claiming: find claimable jobs (queued/running with expired lease).
    _index_spec(
        analysis_jobs_collection,
        [
            ("status", ASCENDING),
            ("lease_expires_at", ASCENDING),
            ("kind", ASCENDING),
        ],
    ),
    # Work-unit uniqueness for file-granular jobs: at most ONE job document
    # per logical unit (repository+path+revision+analysis version). Only
    # documents carrying a dedupe_key participate (legacy jobs unaffected).
    _index_spec(
        analysis_jobs_collection,
        [("dedupe_key", ASCENDING)],
        unique=True,
        partialFilterExpression={"dedupe_key": {"$exists": True}},
    ),
    _index_spec(analysis_units_collection, [("unit_id", ASCENDING)], unique=True),
    _index_spec(analysis_units_collection, [("job_id", ASCENDING), ("order", ASCENDING)]),

    # File index
    _index_spec(
        repository_files_collection,
        [("repository_id", ASCENDING), ("path", ASCENDING)],
        unique=True,
    ),
    _index_spec(repository_files_collection, [("repository_id", ASCENDING), ("github_sha", ASCENDING)]),
    _index_spec(repository_files_collection, [("repository_id", ASCENDING), ("content_hash", ASCENDING)]),
    _index_spec(repository_files_collection, [("repository_id", ASCENDING), ("importance_score", ASCENDING)]),

    # File analyses: the canonical lookup is "current analysis for this
    # repository+path"; uniqueness there is what makes Analyze File
    # idempotent (one current result per file).
    _index_spec(
        repository_file_analyses_collection,
        [("repository_id", ASCENDING), ("path", ASCENDING)],
        unique=True,
    ),
    _index_spec(
        repository_file_analyses_collection,
        [("repository_id", ASCENDING), ("status", ASCENDING)],
    ),

    # Chunks
    _index_spec(
        repository_chunks_collection,
        [("repository_id", ASCENDING), ("path", ASCENDING), ("start_line", ASCENDING)],
    ),
    _index_spec(repository_chunks_collection, [("repository_id", ASCENDING), ("kind", ASCENDING)]),
    # language_override points at a field that never exists, so MongoDB never
    # treats the chunks' real "language" field ("Python", "JavaScript", ...)
    # as a text-index language override (which would fail the index build).
    _index_spec(
        repository_chunks_collection,
        [("search_text", TEXT)],
        default_language="none",
        language_override="text_language_unused",
    ),

    # Symbols
    _index_spec(repository_symbols_collection, [("repository_id", ASCENDING), ("name_lower", ASCENDING)]),
    _index_spec(repository_symbols_collection, [("repository_id", ASCENDING), ("path", ASCENDING)]),
    _index_spec(repository_symbols_collection, [("repository_id", ASCENDING), ("type", ASCENDING)]),

    # Edges (resolved dependency graph)
    _index_spec(repository_edges_collection, [("repository_id", ASCENDING), ("from_path", ASCENDING)]),
    _index_spec(repository_edges_collection, [("repository_id", ASCENDING), ("to_path", ASCENDING)]),
    _index_spec(repository_edges_collection, [("repository_id", ASCENDING), ("type", ASCENDING)]),

    # Modules
    _index_spec(
        repository_modules_collection,
        [("repository_id", ASCENDING), ("path", ASCENDING)],
        unique=True,
    ),

    # Summary cache
    _index_spec(
        repository_summaries_collection,
        [("repository_id", ASCENDING), ("level", ASCENDING), ("target", ASCENDING)],
        unique=True,
    ),
]


async def ensure_indexes() -> None:
    """Create all indexes. Unique-constraint failures on CRITICAL indexes
    are logged at ERROR (they indicate legacy duplicate data that will
    break application assumptions) but do not block startup."""
    for collection, keys, kwargs in INDEX_SPECS:
        try:
            await collection.create_index(list(keys), **kwargs)
        except Exception as error:
            is_unique = bool(kwargs.get("unique"))
            level = logger.error if is_unique else logger.warning
            level(
                "index_create_failed",
                extra={
                    "collection": collection.name,
                    "keys": str(keys),
                    "error": str(error),
                },
            )


# =====================================================
# CONNECT
# =====================================================

async def connect_to_mongodb() -> None:
    await client.admin.command("ping")
    logger.info("mongo_connected", extra={"database": settings.database_name})


# =====================================================
# CLOSE
# =====================================================

async def close_mongodb_connection() -> None:
    await client.close()
    logger.info("mongo_connection_closed")
