"""Canonical repository index state contract.

One explicit vocabulary for "where is this repository's semantic index",
replacing implicit "completed == healthy" logic scattered across jobs,
indexer and API responses.

Wire compatibility: persisted values stay lowercase strings the existing
API/frontend already understands ("not_started", "queued", "indexing",
"ready", "partial", "failed"). Two states are NEW backend-honest values
("stale", "corrupt_index"); consumers that do not know them must treat
them as non-terminal until Phase 8 teaches the frontend about them.

The module is pure: no I/O, no Mongo, no clock. Every decision here is
unit-testable without fixtures.
"""

from dataclasses import dataclass, field
from enum import Enum


class IndexState(str, Enum):
    """Explicit index lifecycle states."""

    # Repository registered / inventory known, never indexed.
    # Persisted token stays "not_started" for wire compatibility.
    DISCOVERED = "not_started"
    QUEUED = "queued"
    INDEXING = "indexing"
    READY = "ready"
    PARTIAL = "partial"
    STALE = "stale"
    FAILED = "failed"
    CORRUPT_INDEX = "corrupt_index"


ACTIVE_STATES = {IndexState.QUEUED, IndexState.INDEXING}
SETTLED_STATES = {
    IndexState.READY,
    IndexState.PARTIAL,
    IndexState.STALE,
    IndexState.FAILED,
    IndexState.CORRUPT_INDEX,
}


@dataclass(frozen=True)
class IndexHealth:
    """Outcome of validating one persisted index document."""

    state: IndexState
    reasons: list[str] = field(default_factory=list)

    def is_usable_basis_for_analysis(self) -> bool:
        """READY and PARTIAL indexes carry real semantic evidence."""
        return self.state in {IndexState.READY, IndexState.PARTIAL}


def evaluate_persisted_index(index_doc: dict | None) -> IndexHealth:
    """Derive the honest state of an index from its PERSISTED record.

    A claimed status ("ready") is never trusted on its own — it is checked
    against the counters that prove usability:

    - no records at all under a success claim        -> CORRUPT_INDEX
    - analyzable source exists but nothing parsed    -> FAILED
    - files parsed but zero chunks AND zero symbols  -> CORRUPT_INDEX
      (semantic evidence missing despite parse claims)
    - recorded failures / low coverage               -> PARTIAL
    - otherwise                                      -> READY
    """
    index = index_doc or {}
    status = (index.get("status") or "").lower()

    if not status or status == IndexState.DISCOVERED.value:
        return IndexHealth(IndexState.DISCOVERED)

    if status == IndexState.QUEUED.value:
        return IndexHealth(IndexState.QUEUED)
    if status == IndexState.INDEXING.value:
        return IndexHealth(IndexState.INDEXING)
    if status == IndexState.FAILED.value:
        reasons = [index.get("error")] if index.get("error") else []
        return IndexHealth(
            IndexState.FAILED, [r for r in reasons if r] or ["Indexing failed."]
        )

    if status == IndexState.STALE.value:
        return IndexHealth(IndexState.STALE)
    if status == IndexState.CORRUPT_INDEX.value:
        return IndexHealth(IndexState.CORRUPT_INDEX)

    # Success-family claim ("ready"/"partial"/legacy aliases): verify it.
    quality = index.get("quality") or {}
    file_count = int(index.get("file_count") or 0)
    chunk_count = int(index.get("chunk_count") or 0)
    symbol_count = int(index.get("symbol_count") or 0)
    # Fallback parses produce chunks without clean AST symbols; they count
    # as parsed evidence (files_evidence_ok = parsed + fallback). Empty
    # files are attempts without content — excluded from the parsed/none
    # decision so an all-empty repo is not called a parse failure.
    parsed = int(
        quality.get("files_evidence_ok") or quality.get("files_parsed") or 0
    )
    analyzable = int(quality.get("files_analyzable") or 0)
    empty_count = int(quality.get("files_empty") or 0)
    nonempty_analyzable = max(0, analyzable - empty_count)
    failures = int(quality.get("files_parse_failed") or 0) + int(
        quality.get("files_fetch_failed") or 0
    )

    if file_count == 0:
        return IndexHealth(
            IndexState.CORRUPT_INDEX,
            ["Index reports success but holds zero inventory records."],
        )

    if nonempty_analyzable > 0 and parsed == 0:
        return IndexHealth(
            IndexState.FAILED,
            ["Analyzable source files exist but none were parsed."],
        )

    if parsed > 0 and chunk_count == 0 and symbol_count == 0:
        return IndexHealth(
            IndexState.CORRUPT_INDEX,
            [
                "Files were parsed but the index holds no chunks or symbols; "
                "the semantic evidence is missing."
            ],
        )

    if failures > 0 or status == IndexState.PARTIAL.value:
        reasons = []
        if failures > 0:
            reasons.append(f"{failures} file(s) failed to fetch or parse.")
        return IndexHealth(IndexState.PARTIAL, reasons)

    return IndexHealth(IndexState.READY)


def effective_state(
    health: IndexHealth,
    stored_tree_sha: str | None,
    current_tree_sha: str | None,
    stored_schema_version=None,
    current_schema_version=None,
) -> IndexState:
    """Read-side state: a settled index whose source moved is STALE.

    Only meaningful for READY/PARTIAL indexes; active/failed/corrupt
    states already describe reality and never masquerade as stale.
    """
    if health.state not in {IndexState.READY, IndexState.PARTIAL}:
        return health.state

    drifted_tree = (
        stored_tree_sha
        and current_tree_sha
        and stored_tree_sha != current_tree_sha
    )
    drifted_schema = (
        stored_schema_version is not None
        and current_schema_version is not None
        and stored_schema_version != current_schema_version
    )
    if drifted_tree or drifted_schema:
        return IndexState.STALE
    return health.state


def normalize_status(value) -> str:
    """Persisted string for an IndexState (or passthrough for raw values)."""
    if isinstance(value, IndexState):
        return value.value
    return str(value or "")
