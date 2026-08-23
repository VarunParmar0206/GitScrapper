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
    repo_analyze_limiter,
    ai_analysis_start_limiter,
)
from app.database.mongodb import (
    repositories_collection,
)
from app.dependencies.auth import get_current_user
from app.intelligence.jobs import (
    get_analysis_job,
    start_repository_analysis_job,
    start_repository_index_job,
)
from app.schemas.repository import RepositoryAnalyzeRequest
from app.services.repository_analyzer import analyze_repository_tree
from app.services.repository_filter import filter_repository_tree
from app.services.repository_service import (
    fetch_file_content,
    fetch_github_repository,
    fetch_repository_tree,
)


logger = get_logger("routes.repositories")

router = APIRouter(
    prefix="/api/repositories",
    tags=["Repositories"],
)


async def _require_owned_repository(repo_url: str, user_id) -> dict:
    """Resolve a repo URL to a repository owned by the requesting user.

    Content/tree endpoints must never act as an arbitrary GitHub proxy:
    if the URL does not belong to a repository registered BY THIS USER,
    access is denied regardless of whether the upstream repo is public.
    """
    try:
        from app.intelligence.ingestion import parse_repo_url

        parsed = parse_repo_url(repo_url)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    document = await repositories_collection.find_one(
        {
            "user_id": user_id,
            "$or": [
                {"full_name": parsed.full_name},
                {"repo_url": {"$regex": f"/{parsed.owner}/{parsed.repo}(\\.git)?$", "$options": "i"}},
                {"repo_url": repo_url},
            ],
        }
    )

    if not document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found for this account. Analyze it first.",
        )
    return document


@router.get("/file")
async def get_repository_file(
    repo_url: str,
    file_path: str,
    current_user=Depends(get_current_user),
):
    # Authorization first: this endpoint previously proxied ANY GitHub
    # repository for any logged-in user.
    await _require_owned_repository(repo_url, current_user["_id"])

    try:
        file_data = await fetch_file_content(
            repo_url=repo_url,
            file_path=file_path,
        )

        return {
            "message": "File content fetched successfully",
            "file": file_data,
        }

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    except Exception as error:
        logger.error(
            "repository_file_fetch_failed",
            extra={"repo_url": repo_url},
            exc_info=error,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch file content.",
        )


@router.post("/analyze")
async def analyze_repository(
    data: RepositoryAnalyzeRequest,
    request: Request,
    current_user=Depends(get_current_user),
):
    """Register a repository and start the incremental intelligence index."""
    # Registration spawns a background index job (GitHub quota + CPU), so
    # it is rate limited like the other expensive endpoints.
    enforce_expensive_endpoint_limits(
        request,
        current_user["_id"],
        user_limiter=repo_analyze_limiter,
    )

    repo_url = str(data.repo_url)

    try:
        github_data = await fetch_github_repository(repo_url)

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    except Exception as error:
        logger.error(
            "repository_analyze_failed",
            extra={"repo_url": repo_url},
            exc_info=error,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to analyze repository.",
        )

    index_state = {
        "status": "queued",
        "tree_sha": None,
        "started_at": None,
        "completed_at": None,
        "error": None,
        "progress": 0,
        "phase": None,
        "file_count": 0,
        "chunk_count": 0,
        "symbol_count": 0,
    }

    repository_document = {
        "user_id": current_user["_id"],
        "repo_url": repo_url,
        "github_id": github_data["id"],
        "name": github_data["name"],
        "full_name": github_data["full_name"],
        "owner": github_data["owner"]["login"],
        "description": github_data.get("description"),
        "language": github_data.get("language"),
        "stars": github_data.get("stargazers_count", 0),
        "forks": github_data.get("forks_count", 0),
        "open_issues": github_data.get("open_issues_count", 0),
        "default_branch": github_data.get("default_branch"),
        "private": github_data.get("private", False),
        "size_kb": github_data.get("size", 0),
        "status": "completed",
        "html_url": github_data.get("html_url"),
        "created_at": github_data.get("created_at"),
        "updated_at": github_data.get("updated_at"),
        "index": index_state,
    }

    existing_repository = await repositories_collection.find_one(
        {
            "user_id": current_user["_id"],
            "github_id": github_data["id"],
        }
    )

    if existing_repository:
        await repositories_collection.update_one(
            {"_id": existing_repository["_id"]},
            {
                "$set": {
                    key: value
                    for key, value in repository_document.items()
                    if key != "index"
                }
            },
        )
        repository_id = existing_repository["_id"]
        # Keep the existing index state for an already-indexed repository.
    else:
        result = await repositories_collection.insert_one(repository_document)
        repository_id = result.inserted_id

    job = await start_repository_index_job(
        repository_id=repository_id,
        user_id=current_user["_id"],
        force=False,
    )

    return {
        "message": "Repository registered. Intelligence indexing started.",
        "index_job": job,
        "repository": {
            "id": str(repository_id),
            "name": github_data["name"],
            "full_name": github_data["full_name"],
            "owner": github_data["owner"]["login"],
            "description": github_data.get("description"),
            "language": github_data.get("language"),
            "stars": github_data.get("stargazers_count", 0),
            "forks": github_data.get("forks_count", 0),
            "status": "completed",
            "html_url": github_data.get("html_url"),
            "index_status": "queued",
        },
    }


@router.get("/tree")
async def get_repository_tree(
    repo_url: str,
    current_user=Depends(get_current_user),
):
    await _require_owned_repository(repo_url, current_user["_id"])

    try:
        result = await fetch_repository_tree(repo_url)
        tree = result["tree"]

        return {
            "message": "Repository tree fetched successfully",
            "repository": {
                "name": result["repository"]["name"],
                "full_name": result["repository"]["full_name"],
                "default_branch": result["repository"].get(
                    "default_branch",
                    "main",
                ),
            },
            "total_items": len(tree.get("tree", [])),
            "tree": tree.get("tree", []),
        }

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    except Exception as error:
        logger.error(
            "repository_tree_fetch_failed",
            extra={"repo_url": repo_url},
            exc_info=error,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch repository tree.",
        )


@router.post("/analyze-tree")
async def analyze_repository_tree_route(
    repo_url: str,
    current_user=Depends(get_current_user),
):
    # Authorization first, before any GitHub API call. Without this check
    # the endpoint acted as an arbitrary GitHub tree proxy for any
    # authenticated user (including private repos visible to the shared
    # server token).
    await _require_owned_repository(repo_url, current_user["_id"])

    try:
        result = await fetch_repository_tree(repo_url)

        repository_data = result["repository"]
        tree_items = result["tree"].get("tree", [])

        statistics = analyze_repository_tree(tree_items)

        return {
            "message": "Repository tree analyzed successfully",
            "repository": {
                "name": repository_data["name"],
                "full_name": repository_data["full_name"],
                "default_branch": repository_data.get("default_branch", "main"),
            },
            "statistics": statistics,
        }

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    except Exception as error:
        logger.error(
            "repository_tree_analysis_failed",
            extra={"repo_url": repo_url},
            exc_info=error,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to analyze repository.",
        )


@router.post("/filter-tree")
async def filter_repository_files(
    repo_url: str,
    current_user=Depends(get_current_user),
):
    # Authorization first, before any GitHub API call (see /analyze-tree).
    await _require_owned_repository(repo_url, current_user["_id"])

    try:
        result = await fetch_repository_tree(repo_url)
        tree = result["tree"]

        filtered = filter_repository_tree(tree.get("tree", []))

        return {
            "message": "Repository files filtered successfully",
            "repository": {
                "name": result["repository"]["name"],
                "full_name": result["repository"]["full_name"],
                "default_branch": result["repository"].get("default_branch", "main"),
            },
            "statistics": {
                "total_files": filtered["total_files"],
                "source_files": len(filtered["source_files"]),
                "config_files": len(filtered["config_files"]),
                "ignored_files": len(filtered["ignored_files"]),
            },
            "files": filtered["source_files"] + filtered["config_files"],
        }

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    except Exception as error:
        logger.error(
            "repository_filtering_failed",
            extra={"repo_url": repo_url},
            exc_info=error,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to filter repository files.",
        )


@router.post("/analyze-ai/start")
async def start_repository_ai_analysis(
    repo_url: str,
    request: Request,
    force: bool = False,
    current_user=Depends(get_current_user),
):
    """Start (or resume) the staged intelligence analysis job.

    force=true bypasses analysis-result cache reuse: a fresh job runs the
    AI interpretation stages against the existing (valid) index.
    """
    # Rate limit BEFORE any GitHub/LLM work: this endpoint consumes GitHub
    # quota immediately and queues Groq-heavy background work.
    enforce_expensive_endpoint_limits(
        request,
        current_user["_id"],
        user_limiter=ai_analysis_start_limiter,
    )

    # Authorization before GitHub API calls: start_repository_analysis_job
    # fetches metadata + tree upstream, so an unowned URL would leak
    # repository metadata through the returned job payload.
    await _require_owned_repository(repo_url, current_user["_id"])

    try:
        result = await start_repository_analysis_job(
            repo_url=repo_url,
            user_id=current_user["_id"],
            force=force,
        )
        return {"message": "Repository intelligence job started", **result}

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    except Exception as error:
        logger.error(
            "repository_ai_job_start_failed",
            extra={"repo_url": repo_url},
            exc_info=error,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to start repository intelligence analysis.",
        )


@router.get("/analyze-ai/{job_id}")
async def get_repository_ai_analysis_status(
    job_id: str,
    current_user=Depends(get_current_user),
):
    try:
        return await get_analysis_job(
            job_id=job_id,
            user_id=current_user["_id"],
            include_units=True,
        )

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        )

    except Exception as error:
        logger.error(
            "repository_ai_job_status_failed",
            extra={"job_id": job_id},
            exc_info=error,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get repository AI analysis status.",
        )


@router.post("/analyze-ai")
async def analyze_repository_with_ai_route(
    repo_url: str,
    request: Request,
    current_user=Depends(get_current_user),
):
    return await start_repository_ai_analysis(
        repo_url=repo_url,
        request=request,
        current_user=current_user,
    )
