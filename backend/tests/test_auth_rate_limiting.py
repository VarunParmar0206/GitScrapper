"""Regression tests: authentication rate limiting.

The login limiter is two-dimensional:
- per IP+email account bucket (10 / 5 min, pre-existing), and
- a pure-IP bucket (settings-driven, 60 / 5 min default) so rotating
  email identifiers from one address cannot bypass brute-force protection
  while normal users behind shared NAT stay unaffected.

Registration remains keyed by pure IP and is independent of login.
"""

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.core.rate_limit import (
    login_ip_limiter,
    login_limiter,
    register_limiter,
)
from app.dependencies.auth import get_current_user
from app.main import app

from conftest import clear_all_limiters


GOOD_HASH = "good-hash"


def _user_doc(email):
    return {
        "_id": ObjectId(),
        "name": email.split("@")[0],
        "email": email.lower(),
        # verify_password is patched to accept only GOOD_HASH.
        "password_hash": GOOD_HASH,
    }


class FakeUsersCollection:
    def __init__(self):
        self.docs = {}

    def add(self, email):
        doc = _user_doc(email)
        self.docs[email.lower()] = doc
        return doc

    async def find_one(self, query, *args, **kwargs):
        return self.docs.get(query.get("email"))

    async def insert_one(self, document):
        class _Result:
            inserted_id = ObjectId()

        return _Result()


@pytest.fixture
def users(monkeypatch):
    """Stub the auth route's persistence and password/token helpers."""
    fake = FakeUsersCollection()
    monkeypatch.setattr("app.routes.auth.users_collection", fake)
    monkeypatch.setattr(
        "app.routes.auth.verify_password",
        # Models the real check: only the correct password verifies against
        # the stored hash.
        lambda password, password_hash: (
            password_hash == GOOD_HASH and password == "Password123!"
        ),
    )
    monkeypatch.setattr(
        "app.routes.auth.create_access_token",
        lambda user_id: "test-token",
    )
    monkeypatch.setattr(
        "app.routes.auth.hash_password",
        lambda password: f"hashed:{password}",
    )
    return fake


@pytest.fixture
def client():
    test_client = TestClient(app, client=("203.0.113.50", 1500))
    clear_all_limiters()
    yield test_client
    clear_all_limiters()


def _login(client, email, password="wrong-password"):
    return client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )


def _register(client, email):
    return client.post(
        "/api/auth/register",
        json={
            "name": "Test User",
            "email": email,
            "password": "Password123!",
        },
    )


class TestPerAccountLimit:
    def test_repeated_failures_against_one_account_are_limited(
        self, client, users, monkeypatch
    ):
        # Neutralize the IP dimension; isolate the account bucket.
        monkeypatch.setattr(login_ip_limiter, "max_requests", 1000)
        monkeypatch.setattr(login_limiter, "max_requests", 3)
        users.add("victim@example.com")

        for _ in range(3):
            response = _login(client, "victim@example.com")
            assert response.status_code == 401

        blocked = _login(client, "victim@example.com")
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) >= 1

    def test_same_account_from_different_ip_keeps_fresh_budget(
        self, client, users, monkeypatch
    ):
        """Existing behavior preserved: the account bucket is scoped to
        IP+email, so a different address gets its own budget."""
        # Neutralize the pure-IP dimension; isolate the account bucket.
        monkeypatch.setattr(login_ip_limiter, "max_requests", 1000)
        monkeypatch.setattr(login_limiter, "max_requests", 2)
        users.add("victim@example.com")

        other_ip_client = TestClient(app, client=("198.51.100.7", 1600))

        assert _login(client, "victim@example.com").status_code == 401
        assert _login(client, "victim@example.com").status_code == 401
        assert _login(client, "victim@example.com").status_code == 429

        # Different IP: fresh IP+email bucket AND fresh pure-IP bucket.
        assert (
            _login(other_ip_client, "victim@example.com").status_code
            == 401
        )


class TestPureIpLimit:
    def test_rotating_emails_from_one_ip_cannot_bypass(
        self, client, users, monkeypatch
    ):
        # Neutralize the account dimension; the rotation must be caught by
        # the pure-IP bucket alone.
        monkeypatch.setattr(login_limiter, "max_requests", 1000)
        monkeypatch.setattr(login_ip_limiter, "max_requests", 3)

        for i in range(3):
            response = _login(client, f"rotated{i}@example.com")
            assert response.status_code == 401

        fourth = _login(client, "rotated3@example.com")
        assert fourth.status_code == 429
        retry_after = int(fourth.headers["Retry-After"])
        assert 1 <= retry_after <= 300

    def test_two_legit_accounts_behind_shared_nat_work_normally(
        self, client, users, monkeypatch
    ):
        monkeypatch.setattr(login_limiter, "max_requests", 10)
        monkeypatch.setattr(login_ip_limiter, "max_requests", 8)

        for email in ("alice@example.com", "bob@example.com"):
            users.add(email)

        # Eight successful logins across four accounts behind one address:
        # exactly at the ceiling, none blocked.
        for i in range(3):
            assert _login(
                client, "alice@example.com", "Password123!"
            ).status_code == 200
            assert _login(
                client, "bob@example.com", "Password123!"
            ).status_code == 200
        assert (
            _login(client, "carol@example.com", "Password123!").status_code
            == 401  # unknown account still counts toward the IP budget
        )
        assert (
            _login(client, "dave@example.com", "Password123!").status_code
            == 401
        )

        # The ninth attempt from the same address trips the pure-IP guard.
        assert _login(client, "eve@example.com").status_code == 429


class TestLimiterIndependence:
    def test_register_exhaustion_does_not_block_login(
        self, client, users, monkeypatch
    ):
        monkeypatch.setattr(register_limiter, "max_requests", 1)
        monkeypatch.setattr(login_ip_limiter, "max_requests", 1000)
        users.add("known@example.com")

        assert _register(client, "new-user@example.com").status_code == 200
        assert _register(client, "other-user@example.com").status_code == 429

        assert (
            _login(client, "known@example.com", "Password123!").status_code
            == 200
        )

    def test_login_exhaustion_does_not_block_registration(
        self, client, users, monkeypatch
    ):
        monkeypatch.setattr(login_limiter, "max_requests", 1)
        monkeypatch.setattr(login_ip_limiter, "max_requests", 1)

        assert _login(client, "anyone@example.com").status_code == 401
        assert _login(client, "anyone2@example.com").status_code == 429

        assert _register(client, "fresh-user@example.com").status_code == 200


class TestWindowReset:
    def test_pure_ip_budget_resets_after_window(
        self, client, users, monkeypatch
    ):
        monkeypatch.setattr(login_limiter, "max_requests", 1000)
        monkeypatch.setattr(login_ip_limiter, "max_requests", 1)

        fake_clock = {"t": 5000.0}
        monkeypatch.setattr(
            "app.core.rate_limit.time.monotonic", lambda: fake_clock["t"]
        )

        assert _login(client, "first@example.com").status_code == 401
        assert _login(client, "second@example.com").status_code == 429

        fake_clock["t"] += 301  # 300s window fully elapsed

        assert _login(client, "third@example.com").status_code == 401


class TestUnrelatedEndpointsUnaffected:
    def test_authenticated_and_health_endpoints_ignore_login_limit(
        self, client, users, monkeypatch
    ):
        monkeypatch.setattr(login_limiter, "max_requests", 1)
        monkeypatch.setattr(login_ip_limiter, "max_requests", 1)

        # Exhaust both login dimensions.
        assert _login(client, "first@example.com").status_code == 401
        assert _login(client, "second@example.com").status_code == 429

        async def _current_user():
            return {
                "_id": ObjectId(),
                "name": "Me",
                "email": "me@example.com",
            }

        app.dependency_overrides[get_current_user] = _current_user
        try:
            me = client.get("/api/auth/me")
            assert me.status_code == 200
        finally:
            app.dependency_overrides.pop(get_current_user, None)

        assert client.get("/health").status_code == 200


class TestSettingsWiring:
    def test_login_ip_limiter_uses_settings_value(self):
        from app.config.settings import settings

        assert (
            login_ip_limiter.max_requests
            == settings.rate_limit_login_ip_per_5min
        )
        assert login_ip_limiter.window_seconds == 300

    def test_non_positive_setting_fails_validation(self, monkeypatch):
        from app.config.settings import Settings

        monkeypatch.setenv("RATE_LIMIT_LOGIN_IP_PER_5MIN", "0")
        with pytest.raises(Exception) as excinfo:
            Settings().validate()
        assert "RATE_LIMIT_LOGIN_IP_PER_5MIN must be positive." in str(
            excinfo.value
        )
