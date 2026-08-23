"""Regression tests: expensive-endpoint rate limiting.

Covers:
- Requests below the configured limit succeed.
- Requests above the limit receive 429 with a Retry-After indication.
- One user's traffic does not block another user (per-user keying).
- Endpoints use separate buckets (limiting one does not throttle others).
- The shared per-IP dimension engages across accounts from one address.
- Repeated job starts cannot spawn unlimited background work once limited.
"""

import pytest
from bson import ObjectId
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.rate_limit import (
    ai_analyze_limiter,
    ai_analysis_start_limiter,
    expensive_ip_limiter,
    repo_chat_limiter,
)
from app.dependencies.auth import get_current_user
from app.main import app

# pytest's rootdir-based imports expose conftest as a top-level module.
from conftest import clear_all_limiters


REPO_URL = "https://github.com/owner/repo"

USER_A = str(ObjectId())
USER_B = str(ObjectId())


class FakeRepoCollection:
    def __init__(self, document=None):
        self.document = document

    async def find_one(self, query, *args, **kwargs):
        doc = self.document
        # Model ownership the way the real query does: a document is only
        # visible when the queried user_id matches.
        if doc is not None and "user_id" in query:
            if query["user_id"] != doc.get("user_id"):
                return None
        return doc

    async def find_one_and_update(self, query, update, **kwargs):
        return self.document

    async def insert_one(self, document):
        class _Result:
            inserted_id = ObjectId()

        return _Result()

    async def update_one(self, query, update):
        return None


def _authenticate(user_id, name="Rate User"):
    async def _current_user():
        return {"_id": ObjectId(user_id), "name": name, "email": "r@example.com"}

    app.dependency_overrides[get_current_user] = _current_user


@pytest.fixture
def api():
    client = TestClient(app)
    clear_all_limiters()
    yield client
    app.dependency_overrides.clear()
    clear_all_limiters()


@pytest.fixture
def stub_ai(monkeypatch):
    async def fake_analyze_code(code, file_path):
        return {"summary": "ok"}

    monkeypatch.setattr("app.routes.ai.analyze_code", fake_analyze_code)


@pytest.fixture
def stub_chat(monkeypatch):
    async def fake_ask(repository_id, user_id, question):
        return {"answer": "ok", "flow": [], "sources": [], "follow_up_questions": []}

    monkeypatch.setattr(
        "app.routes.repository_chat.ask_repository_question", fake_ask
    )


@pytest.fixture
def owned_repo(monkeypatch):
    """Repository registered to (and only visible to) USER_A."""
    monkeypatch.setattr(
        "app.routes.repositories.repositories_collection",
        FakeRepoCollection({"_id": ObjectId(), "user_id": ObjectId(USER_A)}),
    )


@pytest.fixture
def stub_analysis_job(monkeypatch):
    calls = {"count": 0}

    async def fake_start(repo_url, user_id, force=False):
        calls["count"] += 1
        return {"job": {"job_id": "job-x", "status": "queued"}, "units": []}

    monkeypatch.setattr(
        "app.routes.repositories.start_repository_analysis_job", fake_start
    )
    return calls


class TestRetryAfterHeader:
    def test_429_carries_retry_after_seconds(self):
        limiter = ai_analyze_limiter.__class__(max_requests=1, window_seconds=60)
        limiter.check("k")
        with pytest.raises(HTTPException) as excinfo:
            limiter.check("k")
        assert excinfo.value.status_code == 429
        retry_after = excinfo.value.headers["Retry-After"]
        assert int(retry_after) >= 1
        assert int(retry_after) <= 60

    def test_clear_drops_state(self):
        limiter = ai_analyze_limiter.__class__(max_requests=1, window_seconds=60)
        limiter.check("k")
        with pytest.raises(HTTPException):
            limiter.check("k")
        limiter.clear()
        limiter.check("k")


class TestAiAnalyzeEndpointLimit:
    def test_below_limit_succeeds_above_limit_429(self, api, stub_ai, monkeypatch):
        _authenticate(USER_A)
        monkeypatch.setattr(ai_analyze_limiter, "max_requests", 2)

        payload = {"code": "print(1)", "file_path": "a.py"}
        for _ in range(2):
            response = api.post("/api/ai/analyze", json=payload)
            assert response.status_code == 200

        blocked = api.post("/api/ai/analyze", json=payload)
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers

    def test_other_users_unaffected(self, api, stub_ai, monkeypatch):
        monkeypatch.setattr(ai_analyze_limiter, "max_requests", 1)

        payload = {"code": "print(1)", "file_path": "a.py"}

        _authenticate(USER_A)
        assert api.post("/api/ai/analyze", json=payload).status_code == 200
        # User A is now exhausted.
        assert api.post("/api/ai/analyze", json=payload).status_code == 429

        # User B has an independent bucket.
        _authenticate(USER_B)
        assert api.post("/api/ai/analyze", json=payload).status_code == 200

    def test_endpoint_buckets_are_independent(
        self, api, stub_ai, stub_chat, monkeypatch
    ):
        monkeypatch.setattr(ai_analyze_limiter, "max_requests", 1)

        _authenticate(USER_A)
        payload = {"code": "print(1)", "file_path": "a.py"}
        assert api.post("/api/ai/analyze", json=payload).status_code == 200
        assert api.post("/api/ai/analyze", json=payload).status_code == 429

        # The chat endpoint's bucket is untouched by the AI endpoint's limit.
        response = api.post(
            f"/api/repositories/{ObjectId()}/ask",
            json={"question": "How does authentication work?"},
        )
        assert response.status_code == 200

    def test_shared_ip_dimension_blocks_account_rotation(
        self, api, stub_ai, monkeypatch
    ):
        monkeypatch.setattr(ai_analyze_limiter, "max_requests", 100)
        monkeypatch.setattr(expensive_ip_limiter, "max_requests", 1)

        payload = {"code": "print(1)", "file_path": "a.py"}

        _authenticate(USER_A)
        assert api.post("/api/ai/analyze", json=payload).status_code == 200

        # A fresh account from the same client IP hits the IP ceiling.
        _authenticate(USER_B)
        response = api.post("/api/ai/analyze", json=payload)
        assert response.status_code == 429
        assert "Retry-After" in response.headers


class TestAnalysisStartLimit:
    def test_job_starts_capped_and_background_work_not_bypassable(
        self, api, owned_repo, stub_analysis_job, monkeypatch, clean_limiters
    ):
        _authenticate(USER_A)
        monkeypatch.setattr(ai_analysis_start_limiter, "max_requests", 2)

        for _ in range(2):
            response = api.post(
                "/api/repositories/analyze-ai/start",
                params={"repo_url": REPO_URL},
            )
            assert response.status_code == 200

        blocked = api.post(
            "/api/repositories/analyze-ai/start",
            params={"repo_url": REPO_URL},
        )
        assert blocked.status_code == 429
        # The rate limit fired BEFORE the background-job starter: hammering
        # the HTTP endpoint cannot spawn extra jobs.
        assert stub_analysis_job["count"] == 2

    def test_non_owner_rejected_before_rate_limit_budget_wasted_on_jobs(
        self, api, owned_repo, stub_analysis_job, clean_limiters
    ):
        """Non-owners never reach the job starter at all (404), regardless
        of remaining rate-limit budget."""
        other = str(ObjectId())
        _authenticate(other)

        response = api.post(
            "/api/repositories/analyze-ai/start",
            params={"repo_url": REPO_URL},
        )

        assert response.status_code == 404
        assert stub_analysis_job["count"] == 0


class TestChatEndpointLimit:
    def test_below_limit_succeeds_above_limit_429(
        self, api, stub_chat, monkeypatch
    ):
        _authenticate(USER_A)
        monkeypatch.setattr(repo_chat_limiter, "max_requests", 2)

        url = f"/api/repositories/{ObjectId()}/ask"
        body = {"question": "How does authentication work?"}

        assert api.post(url, json=body).status_code == 200
        assert api.post(url, json=body).status_code == 200
        blocked = api.post(url, json=body)
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers


class TestSettingsDrivenLimits:
    def test_limits_loaded_from_settings(self):
        from app.config.settings import settings

        assert (
            ai_analyze_limiter.max_requests
            == settings.rate_limit_ai_analyze_per_hour
        )
        assert (
            repo_chat_limiter.max_requests
            == settings.rate_limit_repo_ask_per_hour
        )
        assert (
            expensive_ip_limiter.window_seconds
            == 3600
        )

    def test_invalid_limit_fails_validation(self, monkeypatch):
        from app.config.settings import Settings

        monkeypatch.setenv("RATE_LIMIT_AI_ANALYZE_PER_HOUR", "0")
        with pytest.raises(Exception) as excinfo:
            Settings().validate()
        assert "RATE_LIMIT_AI_ANALYZE_PER_HOUR must be positive." in str(
            excinfo.value
        )
