"""JWT verification dependency.

TRANSITIONAL DUAL-READ (Phase A): the raw token is extracted from the
`Authorization: Bearer <token>` header when present, otherwise from the
HttpOnly `gitscrapper_at` cookie. The rule is deterministic — Bearer always
wins when both are supplied. Whichever transport is used, the token feeds
the SINGLE validation path below, so JWT semantics (algorithm pinning,
signature, issuer/audience, exp/nbf/iat/sub requirements) and user lookup
are identical for headers and cookies.

When the frontend stops sending Bearer headers (Phase B), delete the header
branch here; nothing else changes.

NOTE: cookie authentication is NOT yet CSRF-protected. CSRF middleware is a
later phase (see security_cookies.py); do not treat this as complete.
"""

from fastapi import Cookie, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import jwt

from bson import ObjectId

from app.config.settings import settings
from app.core.security_cookies import ACCESS_TOKEN_COOKIE_NAME
from app.database.mongodb import users_collection


security = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    access_token_cookie: str | None = Cookie(
        default=None,
        alias=ACCESS_TOKEN_COOKIE_NAME,
    ),
):
    # Deterministic extraction rule (documented above). Token values are
    # never logged.
    if credentials is not None and credentials.credentials:
        token = credentials.credentials
    elif access_token_cookie:
        token = access_token_cookie
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={
                "require": ["exp", "sub", "iat", "nbf", "iss", "aud"],
            },
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        object_id = ObjectId(payload["sub"])
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
        )

    user = await users_collection.find_one({"_id": object_id})

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
        )

    return user
