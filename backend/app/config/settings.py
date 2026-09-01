"""Validated application settings.

Environment-specific values live here and are validated once at startup so
the service fails fast and loudly instead of misbehaving at runtime
(e.g. forging JWTs with an empty secret).

Never import raw os.getenv elsewhere — go through `settings`.
"""

import os

from dotenv import load_dotenv

# Track WHERE environment values came from so configuration errors can
# tell the developer exactly which file to fix.
DOTENV_PATH = load_dotenv(verbose=False) or None
if not DOTENV_PATH:
    try:
        from dotenv import find_dotenv

        candidate = find_dotenv(usecwd=True)
        if candidate and os.path.isfile(candidate):
            load_dotenv(candidate)
            DOTENV_PATH = candidate
    except Exception:
        pass


class ConfigurationError(Exception):
    """Raised when critical configuration is missing or invalid."""


def _int(name: str, default: str) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError as error:
        raise ConfigurationError(f"{name} must be an integer.") from error


def _float(name: str, default: str) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError as error:
        raise ConfigurationError(f"{name} must be a number.") from error


def _optional_bool(name: str) -> bool | None:
    """Read an optional boolean env var. None means 'not configured'."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    if cleaned in {"1", "true", "yes", "on"}:
        return True
    if cleaned in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(
        f"{name} must be a boolean (true/false)."
    )


class Settings:
    def __init__(self) -> None:
        # Local development falls back to standard localhost MongoDB;
        # production MUST set MONGO_URI explicitly (validated below).
        self.mongo_uri = (
            os.getenv("MONGO_URI") or "mongodb://localhost:27017"
        )
        self.database_name = os.getenv("DATABASE_NAME", "gitscrapper")

        self.jwt_secret = os.getenv("JWT_SECRET")
        self.jwt_algorithm = os.getenv("JWT_ALGORITHM", "HS256")
        # Issuer/audience bind tokens to THIS deployment so tokens minted
        # for another service sharing the same secret are rejected.
        self.jwt_issuer = os.getenv("JWT_ISSUER", "gitscrapper")
        self.jwt_audience = os.getenv("JWT_AUDIENCE", "gitscrapper-api")
        self.access_token_expire_minutes = _int(
            "ACCESS_TOKEN_EXPIRE_MINUTES", "30"
        )

        self.groq_api_key = os.getenv("GROQ_API_KEY")
        self.groq_model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

        # Hard wall-clock ceiling for ONE Groq request. Without it a hung
        # provider connection stalls an analysis unit indefinitely; with it
        # the call raises, the unit records an honest failure/degraded
        # state, and the job still reaches a terminal status.
        self.groq_timeout_seconds = _int("GROQ_TIMEOUT_SECONDS", "120")

        self.groq_tpm_limit = _int("GROQ_TPM_LIMIT", "8000")
        self.groq_tpm_safety_ratio = _float("GROQ_TPM_SAFETY_RATIO", "0.75")
        self.groq_max_prompt_chars = _int("GROQ_MAX_PROMPT_CHARS", "7000")

        self.github_token = os.getenv("GITHUB_TOKEN")

        # Expensive-endpoint rate limits (requests per hour, sliding window).
        # These endpoints burn GitHub quota, Groq TPM, CPU and background
        # workers; defaults are set generously above normal interactive use.
        self.rate_limit_ai_analyze_per_hour = _int(
            "RATE_LIMIT_AI_ANALYZE_PER_HOUR", "30"
        )
        self.rate_limit_repo_analyze_per_hour = _int(
            "RATE_LIMIT_REPO_ANALYZE_PER_HOUR", "10"
        )
        self.rate_limit_ai_analysis_start_per_hour = _int(
            "RATE_LIMIT_AI_ANALYSIS_START_PER_HOUR", "6"
        )
        self.rate_limit_repo_ask_per_hour = _int(
            "RATE_LIMIT_REPO_ASK_PER_HOUR", "60"
        )
        # Shared per-IP ceiling across all expensive endpoints (second
        # dimension against multi-account abuse from one address).
        self.rate_limit_ip_per_hour = _int("RATE_LIMIT_IP_PER_HOUR", "180")
        # Pure-IP login ceiling (5-minute window): caps credential stuffing
        # that rotates email/account identifiers from a single address.
        # Deliberately several times the per-account login limit so normal
        # users behind shared NAT are never affected.
        self.rate_limit_login_ip_per_5min = _int(
            "RATE_LIMIT_LOGIN_IP_PER_5MIN", "60"
        )

        # Comma-separated browser origins allowed by CORS. Both localhost
        # spellings are listed because users may open the app through
        # either; credentialed cookie requests need an exact origin match.
        self.cors_origins = [
            origin.strip()
            for origin in os.getenv(
                "CORS_ORIGINS",
                "http://localhost:5173,http://127.0.0.1:5173",
            ).split(",")
            if origin.strip()
        ]

        self.environment = os.getenv("ENVIRONMENT", "development")

        # Auth-cookie Secure flag. COOKIE_SECURE forces an explicit value;
        # unset means: Secure ON in production, OFF for plain-http local
        # development. Production additionally rejects a disabled flag in
        # validate() so auth cookies can never ship insecure there.
        cookie_secure_override = _optional_bool("COOKIE_SECURE")
        self.cookie_secure = (
            cookie_secure_override
            if cookie_secure_override is not None
            else self.environment == "production"
        )

        # Automatic per-file AI analysis after deterministic indexing
        # completes. When enabled, eligible files are enqueued for
        # background analysis without any user interaction.
        self.file_analysis_auto_enabled = (
            os.getenv("FILE_ANALYSIS_AUTO_ENABLED", "1") != "0"
        )
        # Upper bound on concurrent Groq calls across ALL repositories.
        self.file_analysis_max_concurrent = _int(
            "FILE_ANALYSIS_MAX_CONCURRENT", "3"
        )

    def validate(self) -> None:
        """Fail fast on configuration that would break security or core flows."""
        errors: list[str] = []

        if self.environment == "production" and not os.getenv("MONGO_URI"):
            errors.append("MONGO_URI is required in production.")

        if not self.jwt_secret:
            errors.append(
                "JWT_SECRET is required. Generate one with: "
                "python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        elif len(self.jwt_secret) < 32:
            errors.append(
                "JWT_SECRET must be at least 32 characters "
                f"(got {len(self.jwt_secret)}). Generate one with: "
                "python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        elif self.jwt_secret.lower() in {"change_me", "secret", "changeme"}:
            errors.append("JWT_SECRET is a known placeholder value.")

        if self.jwt_algorithm not in {"HS256", "HS384", "HS512"}:
            errors.append(
                f"JWT_ALGORITHM '{self.jwt_algorithm}' is not supported."
            )

        if self.access_token_expire_minutes <= 0:
            errors.append("ACCESS_TOKEN_EXPIRE_MINUTES must be positive.")

        if self.environment == "production" and not self.cookie_secure:
            errors.append(
                "COOKIE_SECURE must not be disabled in production "
                "(authentication cookies require the Secure attribute)."
            )

        rate_limit_values = {
            "RATE_LIMIT_AI_ANALYZE_PER_HOUR": self.rate_limit_ai_analyze_per_hour,
            "RATE_LIMIT_REPO_ANALYZE_PER_HOUR": self.rate_limit_repo_analyze_per_hour,
            "RATE_LIMIT_AI_ANALYSIS_START_PER_HOUR": self.rate_limit_ai_analysis_start_per_hour,
            "RATE_LIMIT_REPO_ASK_PER_HOUR": self.rate_limit_repo_ask_per_hour,
            "RATE_LIMIT_IP_PER_HOUR": self.rate_limit_ip_per_hour,
            "RATE_LIMIT_LOGIN_IP_PER_5MIN": self.rate_limit_login_ip_per_5min,
        }
        for name, value in rate_limit_values.items():
            if value <= 0:
                errors.append(f"{name} must be positive.")

        if self.groq_max_prompt_chars < 1500:
            errors.append("GROQ_MAX_PROMPT_CHARS must be at least 1500.")

        if not self.groq_api_key and self.environment == "production":
            errors.append("GROQ_API_KEY is required in production.")
        if not self.github_token and self.environment == "production":
            # Not fatal (public API works unauthenticated) but severely
            # rate-limited; make deployments notice.
            errors.append(
                "GITHUB_TOKEN is strongly recommended in production "
                "(60 req/hr unauthenticated vs 5000 authenticated)."
            )

        if errors:
            source = f"\n(env file: {DOTENV_PATH})" if DOTENV_PATH else "\n(no .env file was found — create backend/.env from backend/.env.example)"
            raise ConfigurationError(
                "Invalid configuration:\n- " + "\n- ".join(errors) + source
            )


settings = Settings()

# Version stamps folded into AI cache keys: bumping these invalidates every
# cached AI artifact produced by an incompatible pipeline/prompt/model.
PIPELINE_VERSION = "intelligence-v3"
FILE_SUMMARY_PROMPT_VERSION = "evidence-grounded-v1"
SYNTHESIS_PROMPT_VERSION = "validated-synthesis-v1"

# Schema/pipeline identity for the ANALYSIS layer (jobs + results). Bump
# when persisted analysis shape or semantics change incompatibly.
ANALYSIS_PIPELINE_VERSION = PIPELINE_VERSION
ANALYSIS_SCHEMA_VERSION = "2"

# Identity for persistent per-file AI analysis. Bump when the file-analysis
# prompt, result schema or execution semantics change incompatibly; analyses
# stamped with an older version read back as stale and may be re-run.
FILE_ANALYSIS_VERSION = "file-analysis-v1"

# Identity for the INDEX layer: bump when indexed artifacts change meaning
# (new fields downstream stages depend on, changed chunking, etc.). An index
# built by an older schema is treated as stale and rebuilt.
INDEX_SCHEMA_VERSION = "3"


