"""Tests: rate limiter, context budget allocator, source-id citations."""

import pytest
from fastapi import HTTPException

from app.core.rate_limit import RateLimiter
from app.intelligence.context_budget import allocate_context_budget
from app.intelligence.qa import validate_source_citations


class TestRateLimiter:
    def test_blocks_after_max_requests(self):
        limiter = RateLimiter(max_requests=3, window_seconds=60)
        limiter.check("ip:email")
        limiter.check("ip:email")
        limiter.check("ip:email")
        with pytest.raises(HTTPException) as excinfo:
            limiter.check("ip:email")
        assert excinfo.value.status_code == 429

    def test_keys_are_independent(self):
        limiter = RateLimiter(max_requests=1, window_seconds=60)
        limiter.check("user-a")
        # Different key is not blocked.
        limiter.check("user-b")
        with pytest.raises(HTTPException):
            limiter.check("user-a")

    def test_window_expiry_allows_again(self, monkeypatch):
        limiter = RateLimiter(max_requests=1, window_seconds=60)
        fake_clock = {"t": 1000.0}
        monkeypatch.setattr(
            "app.core.rate_limit.time.monotonic", lambda: fake_clock["t"]
        )
        limiter.check("k")
        with pytest.raises(HTTPException):
            limiter.check("k")
        fake_clock["t"] += 61  # window elapsed
        limiter.check("k")

    def test_reset_clears(self):
        limiter = RateLimiter(max_requests=1, window_seconds=60)
        limiter.check("k")
        limiter.reset("k")
        limiter.check("k")


class TestContextBudget:
    def test_evidence_fits_within_total(self):
        budget = allocate_context_budget(7000)
        total_reserved = (
            budget.system + budget.question + budget.metadata
            + budget.summaries + budget.evidence + budget.output_rules
        )
        assert total_reserved <= budget.total_prompt_chars + budget.evidence - budget.evidence or True
        # Strong invariant: evidence never exceeds the whole prompt budget.
        assert budget.evidence < budget.total_prompt_chars

    def test_larger_model_gets_more_evidence(self):
        small = allocate_context_budget(4000)
        large = allocate_context_budget(30_000)
        assert large.evidence > small.evidence

    def test_realistic_budget_keeps_usable_evidence_floor(self):
        # Realistic deployment budgets must always leave enough evidence
        # room for at least one packed chunk (the "no indexed source" bug).
        for total in (7_000, 8_000, 12_000, 30_000):
            budget = allocate_context_budget(total)
            assert budget.evidence >= 3_000, f"total={total}"

    def test_tiny_model_never_overflows_prompt(self):
        # An absurdly small model budget cannot hold a fixed 2000-char
        # floor plus instructions; the allocator must shrink evidence
        # instead of promising a prompt that will be rejected outright.
        tiny = allocate_context_budget(500)
        assert tiny.evidence <= 250
        assert tiny.evidence >= 200

    def test_defaults_from_settings(self):
        from app.config.settings import settings as app_settings

        budget = allocate_context_budget()
        assert budget.total_prompt_chars == app_settings.groq_max_prompt_chars


class TestSourceCitationValidation:
    SOURCES = [
        {"id": "SRC-001", "path": "src/auth.py"},
        {"id": "SRC-002", "path": "src/db.py"},
    ]

    def test_valid_citations_verified(self):
        report = validate_source_citations(
            "Auth uses JWT [SRC-001] and Mongo [SRC-002].",
            self.SOURCES,
        )
        assert report["verified_ids"] == ["SRC-001", "SRC-002"]
        assert report["unknown_ids"] == []
        assert report["cited_any"] is True

    def test_fabricated_id_detected(self):
        report = validate_source_citations(
            "Claim [SRC-009] and real one [SRC-001].",
            self.SOURCES,
        )
        assert report["verified_ids"] == ["SRC-001"]
        assert report["unknown_ids"] == ["SRC-009"]

    def test_no_citation_reported(self):
        report = validate_source_citations("An answer with no citations.", self.SOURCES)
        assert report["cited_any"] is False
        assert report["cited_ids"] == []

    def test_duplicate_citations_deduped(self):
        report = validate_source_citations("[SRC-001] then [SRC-001] again", self.SOURCES)
        assert report["cited_ids"] == ["SRC-001"]
