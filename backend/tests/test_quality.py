"""Regression tests: analysis quality accounting and honest status decisions."""

import pytest

from app.intelligence.quality import compute_quality, decide_index_status


def _outcomes(parsed=10, failed=0, fetch_failed=0, skipped_binary=2, skipped_generated=1):
    outcomes = {}
    for index in range(parsed):
        outcomes[f"src/file{index}.py"] = "parsed"
    for index in range(failed):
        outcomes[f"src/broken{index}.py"] = "parse_failed"
    for index in range(fetch_failed):
        outcomes[f"src/gone{index}.py"] = "fetch_failed"
    for index in range(skipped_binary):
        outcomes[f"assets/img{index}.png"] = "skipped_binary"
    for index in range(skipped_generated):
        outcomes[f"dist/bundle{index}.js"] = "skipped_generated"
    return outcomes


class TestComputeQuality:
    def test_full_success_counts(self):
        quality = compute_quality(outcomes=_outcomes())
        assert quality["files_parsed"] == 10
        assert quality["files_analyzable"] == 10
        assert quality["coverage_pct"] == 100.0
        assert quality["files_skipped"] == 3

    def test_partial_failures_reduce_coverage(self):
        quality = compute_quality(outcomes=_outcomes(parsed=8, failed=2))
        assert quality["coverage_pct"] == 80.0
        assert any("failed to parse" in warning for warning in quality["warnings"])

    def test_fetch_failures_counted_as_failures(self):
        quality = compute_quality(outcomes=_outcomes(parsed=9, fetch_failed=1))
        assert quality["files_fetch_failed"] == 1
        assert quality["coverage_pct"] == 90.0

    def test_skips_never_dilute_coverage(self):
        # Coverage is over analyzable files, NOT over vendored/binary files.
        quality = compute_quality(
            outcomes=_outcomes(parsed=5, failed=0, skipped_binary=50, skipped_generated=50)
        )
        assert quality["coverage_pct"] == 100.0
        assert quality["files_discovered"] == 105

    def test_inventory_excluded_reported(self):
        quality = compute_quality(
            outcomes=_outcomes(),
            inventory_summary={"ignored_vendor": 500, "ignored_other": 20},
        )
        assert quality["inventory_excluded"]["ignored_vendor"] == 500
        assert any("vendor" in warning for warning in quality["warnings"])


class TestDecideIndexStatus:
    def test_ready_when_everything_parsed(self):
        quality = compute_quality(outcomes=_outcomes())
        status, warnings = decide_index_status(quality)
        assert status == "ready"
        assert warnings == []

    def test_partial_when_some_files_fail(self):
        quality = compute_quality(outcomes=_outcomes(parsed=9, failed=1))
        status, _ = decide_index_status(quality)
        assert status == "partial"

    def test_failed_when_nothing_parses(self):
        # THE critical regression: a repo with analyzable files where ALL fail
        # must never be reported as a successful/complete index.
        quality = compute_quality(outcomes=_outcomes(parsed=0, failed=10))
        status, warnings = decide_index_status(quality)
        assert status == "failed"
        assert any("None of the analyzable files" in warning for warning in warnings)

    def test_failed_when_no_files_discovered(self):
        quality = compute_quality(outcomes={})
        status, _ = decide_index_status(quality)
        assert status == "failed"

    def test_asset_only_repo_is_ready_with_warning(self):
        outcomes = {f"img{index}.png": "skipped_binary" for index in range(5)}
        quality = compute_quality(outcomes=outcomes)
        status, warnings = decide_index_status(quality)
        assert status == "ready"
        assert any("No analyzable source" in warning for warning in warnings)

    def test_low_coverage_is_explicitly_partial(self):
        quality = compute_quality(outcomes=_outcomes(parsed=3, failed=7))
        status, warnings = decide_index_status(quality)
        assert status == "partial"
        assert any("30.0%" in warning or "30%" in warning for warning in warnings)
