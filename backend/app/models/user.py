from datetime import datetime, timezone


def create_user_document(
    name: str,
    email: str,
    password_hash: str
):
    now = datetime.now(timezone.utc)

    return {
        "name": name,
        "email": email.lower(),
        "password_hash": password_hash,

        "avatar": None,

        "github": {
            "connected": False,
            "username": None
        },

        "created_at": now,
        "updated_at": now,
        "last_login_at": None
    }