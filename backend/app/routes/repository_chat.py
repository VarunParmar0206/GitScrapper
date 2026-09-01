from bson import ObjectId
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
)

from app.core.logging import get_logger
from app.core.rate_limit import (
    enforce_expensive_endpoint_limits,
    repo_chat_limiter,
)
from app.database.mongodb import repositories_collection
from app.dependencies.auth import get_current_user
from app.intelligence.jobs import start_repository_index_job
from app.intelligence.qa import ask_repository_question
from app.schemas.repository_chat import (
    RepositoryQuestionRequest,
    RepositoryQuestionResponse,
)


logger = get_logger("routes.repository_chat")

router = APIRouter(
    prefix="/api/repositories",
    tags=["Repository Intelligence"],
)


@router.get("/{repository_id}/index-status")
async def get_repository_index_status(
    repository_id: str,
    current_user=Depends(get_current_user),
):
    try:
        object_id = ObjectId(repository_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid repository ID.",
        )

    repository = await repositories_collection.find_one(
        {
            "_id": object_id,
            "user_id": current_user["_id"],
        }
    )

    if not repository:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found.",
        )

    return {
        "repository_id": repository_id,
        "index": repository.get(
            "index",
            {
                "status": "not_started",
            },
        ),
    }


# DEPRECATED: No frontend callers.  Use POST /{id}/reindex in repository_intelligence.py.
@router.post("/{repository_id}/index")
async def reindex_repository(
    repository_id: str,
    force: bool = False,
    current_user=Depends(get_current_user),
):
    try:
        object_id = ObjectId(repository_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid repository ID.",
        )

    repository = await repositories_collection.find_one(
        {
            "_id": object_id,
            "user_id": current_user["_id"],
        }
    )

    if not repository:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found.",
        )

    job = await start_repository_index_job(
        repository_id=object_id,
        user_id=current_user["_id"],
        force=force,
    )

    await repositories_collection.update_one(
        {"_id": object_id},
        {"$set": {"index.status": "queued", "index.error": None}},
    )

    return {
        "message": "Repository indexing started.",
        "repository_id": repository_id,
        **job,
    }


@router.post(
    "/{repository_id}/ask",
    response_model=RepositoryQuestionResponse,
)
async def ask_repository(
    repository_id: str,
    data: RepositoryQuestionRequest,
    http_request: Request,
    current_user=Depends(get_current_user),
):
    # Each question triggers retrieval plus a Groq completion; limit per
    # user (with the shared IP dimension) before doing that work.
    enforce_expensive_endpoint_limits(
        http_request,
        current_user["_id"],
        user_limiter=repo_chat_limiter,
    )

    try:
        return await ask_repository_question(
            repository_id=repository_id,
            user_id=current_user["_id"],
            question=data.question,
        )

    except ValueError as error:
        message = str(error)

        response_status = (
            status.HTTP_404_NOT_FOUND
            if message == "Repository not found."
            else status.HTTP_400_BAD_REQUEST
        )

        raise HTTPException(
            status_code=response_status,
            detail=message,
        )

    except Exception as error:
        logger.error(
            "repository_question_failed",
            extra={"repository_id": repository_id},
            exc_info=error,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to answer the repository question.",
        )
