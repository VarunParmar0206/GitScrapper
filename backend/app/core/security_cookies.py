"""Central authentication-cookie configuration (single source of truth).

Every auth endpoint must go through these helpers so cookie flags can never
drift apart between handlers.

PHASE A SCOPE (access-token foundation only):
- HttpOnly access-token cookie issued at login.
- Clearing helper used by the minimal logout endpoint.

INTENTIONALLY NOT IN THIS PHASE (later phases):
- Refresh tokens / rotation / reuse detection (Phase D).
- CSRF tokens: because the browser auto-attaches cookies, state-changing
  requests are NOT yet CSRF-protected. When Phase C lands, the CSRF pair
  will be issued/validated alongside these helpers in THIS module so the
  security attributes stay centralized.
- Server-side revocation: the access JWT remains stateless until expiry;
  logout only clears the client-side cookie (Phase D adds revocation).
"""

from fastapi import Response

from app.config.settings import settings

ACCESS_TOKEN_COOKIE_NAME = "gitscrapper_at"
ACCESS_TOKEN_COOKIE_PATH = "/api"
COOKIE_SAMESITE = "lax"


def access_token_max_age_seconds() -> int:
    """Cookie lifetime mirrors the JWT lifetime exactly."""
    return settings.access_token_expire_minutes * 60


def set_access_token_cookie(response: Response, token: str) -> None:
    """Attach the signed access JWT as an HttpOnly session cookie."""
    response.set_cookie(
        key=ACCESS_TOKEN_COOKIE_NAME,
        value=token,
        max_age=access_token_max_age_seconds(),
        httponly=True,
        secure=settings.cookie_secure,
        samesite=COOKIE_SAMESITE,
        path=ACCESS_TOKEN_COOKIE_PATH,
    )


def clear_access_token_cookie(response: Response) -> None:
    """Idempotently clear the access-token cookie.

    The clearing Set-Cookie repeats the original attributes (path, security
    flags) so browsers reliably drop the cookie. This does NOT revoke the
    JWT server-side — see Phase D.
    """
    response.delete_cookie(
        key=ACCESS_TOKEN_COOKIE_NAME,
        path=ACCESS_TOKEN_COOKIE_PATH,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=COOKIE_SAMESITE,
    )
