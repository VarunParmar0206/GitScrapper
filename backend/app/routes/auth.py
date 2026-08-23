from fastapi import APIRouter, HTTPException, Request, Response, status, Depends

from pymongo.errors import DuplicateKeyError

from app.core.rate_limit import (
    login_ip_limiter,
    login_limiter,
    register_limiter,
)
from app.core.security_cookies import (
    clear_access_token_cookie,
    set_access_token_cookie,
)
from app.database.mongodb import users_collection

from app.models.user import create_user_document

from app.dependencies.auth import get_current_user

from app.schemas.auth import (
    RegisterRequest,
    LoginRequest
)

from app.services.auth_service import (
    hash_password,
    verify_password,
    create_access_token
)


router = APIRouter(
    prefix="/api/auth",
    tags=["Authentication"]
)


def _client_key(request: Request, email: str | None = None) -> str:
    client_ip = request.client.host if request.client else "unknown"
    return f"{client_ip}:{email.lower()}" if email else client_ip


@router.post("/register")
async def register(data: RegisterRequest, request: Request):

    register_limiter.check(_client_key(request))

    # Hash password
    hashed_password = hash_password(
        data.password
    )

    # Create MongoDB document
    user_document = create_user_document(
        name=data.name,
        email=data.email,
        password_hash=hashed_password
    )

    # Save user. The unique index on users.email is the source of truth —
    # the pre-check below is only an optimization; concurrent registrations
    # are resolved by the DuplicateKeyError branch.
    try:
        result = await users_collection.insert_one(user_document)
    except DuplicateKeyError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered"
        )

    return {
        "message": "Account created successfully",
        "user_id": str(result.inserted_id)
    }

@router.post("/login")
async def login(data: LoginRequest, request: Request, response: Response):

    # Rate limit per IP+email BEFORE any DB/password work so brute force
    # attempts are cheap to reject.
    login_limiter.check(_client_key(request, data.email))

    # Pure-IP dimension: without it, rotating email identifiers from one
    # address would give the attacker a fresh per-account budget every time.
    login_ip_limiter.check(_client_key(request))

    # Find user
    user = await users_collection.find_one(
        {
            "email": data.email.lower()
        }
    )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    # Verify password
    password_valid = verify_password(
        data.password,
        user["password_hash"]
    )

    if not password_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    # Generate JWT
    access_token = create_access_token(
        str(user["_id"])
    )

    # PHASE A TRANSITION: the JWT is issued BOTH as the HttpOnly
    # `gitscrapper_at` cookie (all flags centralized in security_cookies.py)
    # and, temporarily, in this JSON body so the not-yet-migrated frontend
    # keeps working. The body token is removed in Phase B.
    set_access_token_cookie(response, access_token)

    return {
        "message": "Login successful",

        "access_token": access_token,

        "token_type": "bearer",

        "user": {
            "id": str(user["_id"]),
            "name": user["name"],
            "email": user["email"]
        }
    }

@router.get("/me")
async def get_me(
    current_user=Depends(get_current_user)
):

    return {
        "id": str(current_user["_id"]),
        "name": current_user["name"],
        "email": current_user["email"],
        "avatar": current_user.get("avatar"),
        "github": current_user.get(
            "github",
            {
                "connected": False,
                "username": None
            }
        )
    }


@router.post("/logout")
async def logout(response: Response):
    """Clear the access-token cookie.

    Minimal Phase A capability: HttpOnly cookies cannot be deleted by
    frontend JavaScript, so clearing them requires this endpoint. It is
    idempotent and safe to call without a session.

    This does NOT revoke the JWT server-side — the token remains valid
    until it expires. Server-side revocation is Phase D.
    """
    clear_access_token_cookie(response)
    return {"message": "Logged out"}

