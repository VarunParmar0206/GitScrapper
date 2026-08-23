"""Pytest configuration: make the backend package importable."""

import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

# Route-level tests import app.main, whose settings.validate() requires a
# JWT secret. Fill ONLY missing variables with test-only placeholders so the
# suite does not depend on a developer's .env being present. Real .env values
# are left untouched and secrets are never printed.
os.environ.setdefault("ENVIRONMENT", "development")
if not os.environ.get("JWT_SECRET"):
    os.environ["JWT_SECRET"] = (
        "test-suite-only-not-a-real-secret-0123456789abcdef"
    )


# =====================================================
# Shared helpers for expensive-endpoint rate limiting
# =====================================================

from app.core.rate_limit import (  # noqa: E402
    ai_analysis_start_limiter,
    ai_analyze_limiter,
    expensive_ip_limiter,
    login_ip_limiter,
    login_limiter,
    register_limiter,
    repo_analyze_limiter,
    repo_chat_limiter,
)

ALL_RATE_LIMITERS = (
    ai_analyze_limiter,
    repo_analyze_limiter,
    ai_analysis_start_limiter,
    repo_chat_limiter,
    expensive_ip_limiter,
    login_limiter,
    login_ip_limiter,
    register_limiter,
)


def clear_all_limiters() -> None:
    """Reset every limiter's state so tests never see each other's hits."""
    for limiter in ALL_RATE_LIMITERS:
        limiter.clear()


import pytest  # noqa: E402


@pytest.fixture
def clean_limiters():
    clear_all_limiters()
    yield
    clear_all_limiters()
