"""Analysis quality accounting.

Turns raw pipeline counters into an honest, auditable quality block:

- coverage percentage over ANALYZABLE files (never over all files —
  vendored/binary files are not "failed analysis")
- explicit outcome buckets with zero silent drops
- status decision: READY / PARTIAL / FAILED with machine-readable warnings

Pure functions only so the decision logic is unit-testable.
"""

from typing import Any

# Outcome buckets recorded per file by the indexer.
OUTCOME_PARSED = "parsed"
OUTCOME_PARSE_FAILED = "parse_failed"
OUTCOME_FETCH_FAILED = "fetch_failed"
OUTCOME_SKIPPED_BINARY = "skipped_binary"
OUTCOME_SKIPPED_GENERATED = "skipped_generated"
OUTCOME_SKIPPED_TOO_LARGE = "skipped_too_large"
OUTCOME_SKIPPED_MINIFIED = "skipped_minified"
OUTCOME_SKIPPED_NOT_SOURCE = "skipped_not_source"
OUTCOME_EMPTY = "empty"

# Outcomes that mean "we tried and it did not work".
FAILURE_OUTCOMES = {OUTCOME_PARSE_FAILED, OUTCOME_FETCH_FAILED}
SKIPPED_OUTCOMES = {
    OUTCOME_SKIPPED_BINARY,
    OUTCOME_SKIPPED_GENERATED,
    OUTCOME_SKIPPED_TOO_LARGE,
    OUTCOME_SKIPPED_MINIFIED,
    OUTCOME_SKIPPED_NOT_SOURCE,
}

# Coverage below this (with any failures) yields PARTIAL instead of READY.
READY_COVERAGE_THRESHOLD = 95.0
PARTIAL_COVERAGE_THRESHOLD = 50.0


def compute_quality(
    outcomes: dict[str, str],
    inventory_summary: dict[str, int] | None = None,
    chunk_count: int = 0,
    symbol_count: int = 0,
    edge_count: int = 0,
    endpoint_count: int = 0,
    security_findings_count: int = 0,
) -> dict[str, Any]:
    """Build the quality document from {path: outcome} plus inventory skips."""
    inventory_summary = inventory_summary or {}

    counts: dict[str, int] = {}
    for outcome in outcomes.values():
        counts[outcome] = counts.get(outcome, 0) + 1

    analyzed_or_attempted = sum(
        count for outcome, count in counts.items()
        if outcome in FAILURE_OUTCOMES or outcome in {OUTCOME_PARSED, OUTCOME_EMPTY}
    )
    parse_failures = counts.get(OUTCOME_PARSE_FAILED, 0)
    fetch_failures = counts.get(OUTCOME_FETCH_FAILED, 0)
    parsed_ok = counts.get(OUTCOME_PARSED, 0)

    # Analyzable = everything we attempted to parse (parsed or failed).
    analyzable = parsed_ok + parse_failures + fetch_failures + counts.get(OUTCOME_EMPTY, 0)
    attempted = analyzable  # alias for clarity below

    coverage_pct = round(parsed_ok / attempted * 100.0, 1) if attempted else 100.0

    warnings: list[str] = []
    if parse_failures:
        warnings.append(
            f"{parse_failures} file(s) failed to parse; their content is not reflected in the analysis."
        )
    if fetch_failures:
        warnings.append(
            f"{fetch_failures} file(s) could not be fetched from the repository source."
        )

    skipped_total = sum(counts.get(outcome, 0) for outcome in SKIPPED_OUTCOMES)
    if inventory_summary.get("ignored_vendor"):
        warnings.append(
            f"{inventory_summary['ignored_vendor']} file(s) under vendor/dependency directories were excluded."
        )
    if inventory_summary.get("ignored_other"):
        warnings.append(
            f"{inventory_summary['ignored_other']} file(s) were excluded by filter rules (build output, assets, unknown types)."
        )

    return {
        "outcomes": counts,
        # Skip outcomes live inside `outcomes`, so discovered = every path
        # the pipeline saw; inventory-level exclusions are reported
        # separately in inventory_excluded.
        "files_discovered": len(outcomes),
        "files_analyzable": analyzable,
        "files_parsed": parsed_ok,
        "files_parse_failed": parse_failures,
        "files_fetch_failed": fetch_failures,
        "files_skipped": skipped_total,
        "inventory_excluded": inventory_summary,
        "chunks_created": chunk_count,
        "symbols_extracted": symbol_count,
        "edges_resolved": edge_count,
        "endpoints_detected": endpoint_count,
        "security_findings": security_findings_count,
        "coverage_pct": coverage_pct,
        "warnings": warnings,
    }


def decide_index_status(quality: dict[str, Any]) -> tuple[str, list[str]]:
    """Decide honest index status from computed quality.

    Rules:
    - No analyzable files at all -> ready_with_warnings only when there was
      genuinely nothing to analyze; otherwise the run failed.
    - Every analyzable file failed -> failed.
    - Some failures or low coverage -> partial.
    - Otherwise -> ready.
    """
    warnings = list(quality.get("warnings") or [])
    analyzable = quality.get("files_analyzable", 0)
    parsed = quality.get("files_parsed", 0)
    discovered = quality.get("files_discovered", 0)

    if discovered == 0:
        return "failed", ["No files were discovered in this repository."] + warnings

    if analyzable == 0:
        # Nothing analyzable (e.g. asset-only repo). Indexing itself worked.
        return "ready", [
            "No analyzable source/configuration files were found; "
            "deep analysis will be limited.",
        ] + warnings

    if parsed == 0:
        return "failed", [
            "None of the analyzable files could be parsed or fetched.",
        ] + warnings

    failures = quality.get("files_parse_failed", 0) + quality.get("files_fetch_failed", 0)
    coverage = quality.get("coverage_pct", 0.0)

    if failures == 0 and coverage >= READY_COVERAGE_THRESHOLD:
        return "ready", warnings

    if coverage < PARTIAL_COVERAGE_THRESHOLD:
        return (
            "partial",
            [
                f"Only {coverage}% of analyzable files were indexed successfully.",
            ] + warnings,
        )

    return "partial", [f"{failures} file(s) were not indexed."] + warnings
