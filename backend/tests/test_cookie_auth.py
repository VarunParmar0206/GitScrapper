"""Regression tests: Phase A cookie-based access-token authentication.

Covers:
- login issues the HttpOnly `gitscrapper_at` cookie with the centralized
  security flags (HttpOnly, SameSite=Lax, Path=/api, Secure per environment)
- failed logins never issue the cookie
- the transitional dual-read dependency (Bearer first, cookie fallback) with
  one shared JWT validation path
- the minimal logout endpoint that clears the cookie (idempotent,
  non-revoking — server-side revocation is Phase D)
- backward-compatible login JSON body
- token values never reach logs

Existing Bearer-only tests in test_auth_rate_limiting.py /
test_repository_access_model.py must keep passing untouched.
"""

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.config.settings import Settings, settings
from app.core.security_cookies import (
    ACCESS_TOKEN_COOKIE_NAME,
    ACCESS_TOKEN_COOKIE_PATH,
    access_token_max_age_seconds,
)
from app.dependencies.auth import get_current_user
from app.main import app

from conftest import clear_all_limiters


PASSWORD = "Password123!"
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
    """Serves lookups by email (login route) and by _id (auth dependency)."""

    def __init__(self):
        self.docs = {}

    def add(self, email=None):
        doc = _user_doc(email or f"{ObjectId()}@example.com")
        self.docs[doc["email"]] = doc
        return doc

    async def find_one(self, query, *args, **kwargs):
        if "email" in query:
            return self.docs.get(query["email"])
        if "_id" in query:
            for doc in self.docs.values():
                if doc["_id"] == query["_id"]:
                    return doc
        return None


@pytest.fixture
def users(monkeypatch):
    fake = FakeUsersCollection()
    monkeypatch.setattr("app.routes.auth.users_collection", fake)
    monkeypatch.setattr("app.dependencies.auth.users_collection", fake)
    monkeypatch.setattr(
        "app.routes.auth.verify_password",
        lambda password, password_hash: (
            password_hash == GOOD_HASH and password == PASSWORD
        ),
    )
    return fake


@pytest.fixture
def client():
    test_client = TestClient(app, client=("203.0.113.77", 1500))
    clear_all_limiters()
    yield test_client
    clear_all_limiters()


def _login(client, email, password=PASSWORD):
    return client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )


def _auth_cookie_headers(response):
    return [
        header
        for header in response.headers.get_list("set-cookie")
        if header.startswith(f"{ACCESS_TOKEN_COOKIE_NAME}=")
    ]


def _with_cookie(client, token):
    """Set the auth cookie directly on the client jar.

    Deterministic and avoids the deprecated per-request cookies parameter.
    """
    client.cookies.set(ACCESS_TOKEN_COOKIE_NAME, token)
    return client


def _make_token(
    user_id,
    *,
    expires_delta=timedelta(minutes=5),
    iss=None,
    aud=None,
    algorithm=None,
    omit_claims=(),
):
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "iat": now,
        "nbf": now,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "exp": now + expires_delta,
    }
    for claim in omit_claims:
        payload.pop(claim, None)
    if iss is not None:
        payload["iss"] = iss
    if aud is not None:
        payload["aud"] = aud
    return jwt.encode(
        payload,
        settings.jwt_secret,
        algorithm=algorithm or settings.jwt_algorithm,
    )


# =====================================================
# Login issues the cookie (requirements 1-9)
# =====================================================


class TestLoginIssuesCookie:
    def test_successful_login_sets_access_token_cookie(
        self, client, users, monkeypatch
    ):
        # Development default: Secure OFF for plain-http local dev.
        monkeypatch.setattr(settings, "cookie_secure", False)
        users.add("cookie-user@example.com")

        response = _login(client, "cookie-user@example.com")

        assert response.status_code == 200
        headers = _auth_cookie_headers(response)
        assert len(headers) == 1
        header = headers[0]
        assert header.startswith(f"{ACCESS_TOKEN_COOKIE_NAME}=")
        assert "HttpOnly" in header
        assert "samesite=lax" in header.lower()
        assert f"Path={ACCESS_TOKEN_COOKIE_PATH}" in header
        assert "Secure" not in header

    def test_cookie_name_is_exact(self, client, users):
        users.add("exact-name@example.com")
        response = _login(client, "exact-name@example.com")
        set_cookies = response.headers.get_list("set-cookie")
        assert len(set_cookies) == 1
        assert set_cookies[0].startswith(f"{ACCESS_TOKEN_COOKIE_NAME}=")

    def test_cookie_max_age_matches_token_lifetime(self, client, users):
        users.add("max-age@example.com")
        response = _login(client, "max-age@example.com")
        expected = f"Max-Age={access_token_max_age_seconds()}"
        assert expected in _auth_cookie_headers(response)[0]

    def test_cookie_secure_enabled_in_production(self, client, users, monkeypatch):
        monkeypatch.setattr(settings, "cookie_secure", True)
        users.add("prod-secure@example.com")

        response = _login(client, "prod-secure@example.com")

        header = _auth_cookie_headers(response)[0]
        assert "; Secure" in header
        assert "HttpOnly" in header

    def test_cookie_secure_disabled_for_plain_http_development(
        self, client, users, monkeypatch
    ):
        monkeypatch.setattr(settings, "cookie_secure", False)
        users.add("dev-insecure@example.com")

        response = _login(client, "dev-insecure@example.com")

        header = _auth_cookie_headers(response)[0]
        assert "Secure" not in header
        assert "HttpOnly" in header

    def test_wrong_password_returns_401_and_sets_no_cookie(self, client, users):
        users.add("victim@example.com")
        response = _login(client, "victim@example.com", "wrong-password")

        assert response.status_code == 401
        assert response.headers.get_list("set-cookie") == []

    def test_validation_failure_sets_no_cookie(self, client, users):
        # Empty password is rejected by request validation (422) — the
        # pre-existing behavior; no auth cookie may be issued either way.
        users.add("victim2@example.com")
        response = _login(client, "victim2@example.com", "")

        assert response.status_code == 422
        assert response.headers.get_list("set-cookie") == []

    def test_unknown_account_sets_no_cookie(self, client, users):
        response = _login(client, "ghost@example.com")

        assert response.status_code == 401
        assert response.headers.get_list("set-cookie") == []

    def test_login_json_response_backward_compatible(self, client, users):
        doc = users.add("compat@example.com")

        response = _login(client, "compat@example.com")
        body = response.json()

        assert response.status_code == 200
        assert body["message"] == "Login successful"
        assert body["token_type"] == "bearer"
        assert isinstance(body["access_token"], str) and body["access_token"]
        assert body["user"] == {
            "id": str(doc["_id"]),
            "name": doc["name"],
            "email": doc["email"],
        }


# =====================================================
# Authentication dependency (requirements 10-17)
# =====================================================


class TestAuthenticationDependency:
    ME_URL = "/api/auth/me"

    def test_bearer_token_still_authenticates(self, client, users):
        doc = users.add("bearer@example.com")
        token = _make_token(str(doc["_id"]))

        response = client.get(
            self.ME_URL, headers={"Authorization": f"Bearer {token}"}
        )

        assert response.status_code == 200
        assert response.json()["email"] == doc["email"]

    def test_access_token_cookie_authenticates(self, client, users):
        doc = users.add("cookie-auth@example.com")
        token = _make_token(str(doc["_id"]))

        response = _with_cookie(client, token).get(self.ME_URL)

        assert response.status_code == 200
        assert response.json()["email"] == doc["email"]

    def test_end_to_end_login_then_cookie_request(self, client, users):
        doc = users.add("flow@example.com")
        assert _login(client, "flow@example.com").status_code == 200

        me = client.get(self.ME_URL)

        assert me.status_code == 200
        assert me.json()["email"] == doc["email"]

    def test_missing_bearer_and_missing_cookie_returns_401(self, client, users):
        response = client.get(self.ME_URL)

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"

    def test_invalid_cookie_returns_401(self, client, users):
        users.add("invalid-cookie@example.com")
        response = _with_cookie(client, "not-a-jwt").get(self.ME_URL)

        assert response.status_code == 401
        assert response.json()["detail"] == "Invalid authentication token"

    def test_expired_cookie_returns_401(self, client, users):
        doc = users.add("expired@example.com")
        expired = _make_token(
            str(doc["_id"]), expires_delta=timedelta(minutes=-10)
        )

        response = _with_cookie(client, expired).get(self.ME_URL)

        assert response.status_code == 401
        assert response.json()["detail"] == "Authentication token has expired"

    def test_invalid_issuer_still_fails_via_cookie(self, client, users):
        doc = users.add("wrong-iss@example.com")
        token = _make_token(str(doc["_id"]), iss="evil-issuer")

        response = _with_cookie(client, token).get(self.ME_URL)

        assert response.status_code == 401

    def test_invalid_audience_still_fails_via_cookie(self, client, users):
        doc = users.add("wrong-aud@example.com")
        token = _make_token(str(doc["_id"]), aud="other-api")

        response = _with_cookie(client, token).get(self.ME_URL)

        assert response.status_code == 401

    @pytest.mark.filterwarnings(
        # Test-only artifact: the test secret is short by design and this
        # token is minted with HS512 purely to be REJECTED by the pinned
        # HS256 validation path.
        "ignore::jwt.warnings.InsecureKeyLengthWarning"
    )
    def test_wrong_algorithm_still_fails_via_cookie(self, client, users):
        doc = users.add("wrong-alg@example.com")
        token = _make_token(str(doc["_id"]), algorithm="HS512")

        response = _with_cookie(client, token).get(self.ME_URL)

        assert response.status_code == 401

    def test_unsigned_token_still_fails_via_cookie(self, client, users):
        doc = users.add("alg-none@example.com")
        now = datetime.now(timezone.utc)
        unsigned = jwt.encode(
            {
                "sub": str(doc["_id"]),
                "iat": now,
                "nbf": now,
                "iss": settings.jwt_issuer,
                "aud": settings.jwt_audience,
                "exp": now + timedelta(minutes=5),
            },
            key="",
            algorithm="none",
        )

        response = _with_cookie(client, unsigned).get(self.ME_URL)

        assert response.status_code == 401

    def test_missing_required_claims_still_fail(self, client, users):
        doc = users.add("missing-claims@example.com")
        token = _make_token(
            str(doc["_id"]),
            omit_claims=("nbf", "iat"),
            expires_delta=timedelta(minutes=-1),
        )

        response = _with_cookie(client, token).get(self.ME_URL)

        assert response.status_code == 401

    def test_user_lookup_failure_returns_401(self, client, users):
        token = _make_token(str(ObjectId()))  # valid token, unknown user

        response = _with_cookie(client, token).get(self.ME_URL)

        assert response.status_code == 401

    def test_non_objectid_subject_returns_401(self, client, users):
        token = _make_token("not-an-objectid")

        response = _with_cookie(client, token).get(self.ME_URL)

        assert response.status_code == 401

    def test_bearer_takes_precedence_when_both_present(self, client, users):
        user_a = users.add("header-user@example.com")
        user_b = users.add("cookie-user-b@example.com")
        header_token = _make_token(str(user_a["_id"]))
        cookie_token = _make_token(str(user_b["_id"]))

        _with_cookie(client, cookie_token)
        response = client.get(
            self.ME_URL,
            headers={"Authorization": f"Bearer {header_token}"},
        )

        assert response.status_code == 200
        assert response.json()["email"] == user_a["email"]

    def test_invalid_bearer_does_not_fall_back_to_valid_cookie(
        self, client, users
    ):
        users.add("strict@example.com")
        valid_cookie = _make_token(str(users.docs["strict@example.com"]["_id"]))

        _with_cookie(client, valid_cookie)
        response = client.get(
            self.ME_URL,
            headers={"Authorization": "Bearer garbage"},
        )

        assert response.status_code == 401


# =====================================================
# Logout clears the cookie (Phase A minimal capability)
# =====================================================


class TestLogoutClearsCookie:
    def test_logout_clears_access_token_cookie(self, client, users):
        users.add("logout@example.com")
        assert _login(client, "logout@example.com").status_code == 200
        assert client.get("/api/auth/me").status_code == 200

        response = client.post("/api/auth/logout")

        assert response.status_code == 200
        headers = _auth_cookie_headers(response)
        assert len(headers) == 1
        clear_header = headers[0]
        assert (
            clear_header.startswith(f'{ACCESS_TOKEN_COOKIE_NAME}=""')
            or clear_header.startswith(f"{ACCESS_TOKEN_COOKIE_NAME}=;")
        )
        assert "max-age=0" in clear_header.lower()
        # The clearing Set-Cookie repeats the security attributes.
        assert "HttpOnly" in clear_header
        assert f"Path={ACCESS_TOKEN_COOKIE_PATH}" in clear_header

    def test_logout_removes_session_for_subsequent_requests(self, client, users):
        users.add("session-gone@example.com")
        assert _login(client, "session-gone@example.com").status_code == 200
        assert client.post("/api/auth/logout").status_code == 200

        assert client.get("/api/auth/me").status_code == 401

    def test_logout_is_idempotent(self, client, users):
        assert client.post("/api/auth/logout").status_code == 200
        assert client.post("/api/auth/logout").status_code == 200

    def test_logout_without_any_session_succeeds(self, client, users):
        response = client.post("/api/auth/logout")

        assert response.status_code == 200
        assert response.json() == {"message": "Logged out"}


# =====================================================
# Configuration wiring (COOKIE_SECURE)
# =====================================================


class TestCookieSecureConfiguration:
    def test_defaults_to_secure_in_production(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.delenv("COOKIE_SECURE", raising=False)

        assert Settings().cookie_secure is True

    def test_defaults_insecure_only_in_development(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.delenv("COOKIE_SECURE", raising=False)

        assert Settings().cookie_secure is False

    def test_explicit_override_is_respected(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.setenv("COOKIE_SECURE", "true")

        assert Settings().cookie_secure is True

    def test_production_rejects_disabled_secure_flag(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("MONGO_URI", "mongodb://localhost:27017")
        monkeypatch.setenv("JWT_SECRET", "x" * 48)
        monkeypatch.setenv("COOKIE_SECURE", "false")

        with pytest.raises(Exception) as excinfo:
            Settings().validate()
        assert "COOKIE_SECURE" in str(excinfo.value)

    def test_invalid_value_fails_fast(self, monkeypatch):
        monkeypatch.setenv("COOKIE_SECURE", "maybe")

        with pytest.raises(Exception):
            Settings()


# =====================================================
# Security regression: no token values in logs (#21)
# =====================================================


class TestNoTokenLeakageToLogs:
    def test_token_values_never_reach_logs(self, client, users, caplog):
        doc = users.add("quiet@example.com")
        token = _make_token(str(doc["_id"]))

        import logging

        with caplog.at_level(logging.DEBUG):
            login_response = _login(client, "quiet@example.com")
            assert login_response.status_code == 200
            assert (
                _with_cookie(client, token).get("/api/auth/me").status_code
                == 200
            )
            assert (
                client.get(
                    "/api/auth/me",
                    headers={"Authorization": f"Bearer {token}"},
                ).status_code
                == 200
            )

        logged = caplog.text
        assert token not in logged
        assert f"Bearer {token}" not in logged

    def test_access_jwt_is_never_written_to_mongodb(self, client, users):
        doc = users.add("no-storage@example.com")
        response = _login(client, "no-storage@example.com")
        assert response.status_code == 200

        stored = [dict(d) for d in users.docs.values()]
        token = response.json()["access_token"]
        for document in stored:
            assert token not in str(document)
            assert "access_token" not in document
            assert "token" not in document
