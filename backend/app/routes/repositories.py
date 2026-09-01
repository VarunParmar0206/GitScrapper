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
from app.intelligence.github_client import NotFoundError
from app.intelligence.jobs import (
    get_analysis_job,
    start_repository_analysis_job,
    start_repository_index_job,
)
from app.schemas.repository import RepositoryAnalyzeRequest
from app.services.repository_analyzer import analyze_repository_tree
from app.services.repository_filter import filter_repository_tree
from app.services.repository_service import (
    REPOSITORY_NOT_FOUND_DETAIL,
    RepositoryNotAccessible,
    ensure_public_repository,
    fetch_file_content,
    fetch_github_repository,
    fetch_repository_tree,
)


logger = get_logger("routes.repositories")

router = APIRouter(
    prefix="/api/repositories",
    tags=["Repositories"],
)


# =====================================================
# PUBLIC-VISIBILITY AUTHORIZATION MODEL
# =====================================================
# Any authenticated user may operate on ANY PUBLIC GitHub repository URL.
# Repository ownership is NOT required for upstream GitHub data. Private
# repositories are rejected with the same generic 404 as nonexistent ones
# so the shared server token's extra visibility never leaks.
#
# GitScrapper-native resources (repository records, jobs, results, index
# data, chat) remain strictly scoped to the requesting user — see the
# {repository_id} routes in repository_intelligence.py / repository_chat.py
# and get_analysis_job() in intelligence/jobs.py.


def _reject_unseen_repository(error: Exception) -> HTTPException:
    """Uniform 404 for private/nonexistent repositories."""
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=REPOSITORY_NOT_FOUND_DETAIL,
    )


@router.get("/file")
async def get_repository_file(
    repo_url: str,
    file_path: str,
    current_user=Depends(get_current_user),
):
    # Public-visibility check BEFORE contents fetch: the GitHub Contents API
    # response does not carry a `private` flag, so visibility must come from
    # repository metadata (one cheap /repos call).
    try:
        metadata = await fetch_github_repository(repo_url)
        ensure_public_repository(metadata)

        file_data = await fetch_file_content(
            repo_url=repo_url,
            file_path=file_path,
        )

        return {
            "message": "File content fetched successfully",
            "file": file_data,
        }

    except RepositoryNotAccessible as error:
        raise _reject_unseen_repository(error)

    except NotFoundError as error:
        raise _reject_unseen_repository(error)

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
        # Public-only product: private repositories are rejected before any
        # record is stored or index job is started.
        ensure_public_repository(github_data)

    except RepositoryNotAccessible as error:
        raise _reject_unseen_repository(error)

    except NotFoundError as error:
        raise _reject_unseen_repository(error)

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
        # Canonical identity — verified against actual GitHub metadata,
        # independent of the caller's URL spelling.
        "canonical_url": f"https://github.com/{str(github_data.get('full_name') or '').lower()}",
        "identity_slug": str(github_data.get("full_name") or "").lower(),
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
    try:
        result = await fetch_repository_tree(repo_url)
        # Visibility rides on metadata we already fetched — no second call.
        ensure_public_repository(result["repository"])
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

    except RepositoryNotAccessible as error:
        raise _reject_unseen_repository(error)

    except NotFoundError as error:
        raise _reject_unseen_repository(error)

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
    try:
        result = await fetch_repository_tree(repo_url)
        # Public-only: gate on metadata already present in the response.
        ensure_public_repository(result["repository"])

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

    except RepositoryNotAccessible as error:
        raise _reject_unseen_repository(error)

    except NotFoundError as error:
        raise _reject_unseen_repository(error)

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
    try:
        result = await fetch_repository_tree(repo_url)
        # Public-only: gate on metadata already present in the response.
        ensure_public_repository(result["repository"])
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

    except RepositoryNotAccessible as error:
        raise _reject_unseen_repository(error)

    except NotFoundError as error:
        raise _reject_unseen_repository(error)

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

    # Public-visibility enforcement happens inside the job starter at its
    # metadata fetch (before any job or persistent record is created), so a
    # brand-new user gets their own user-scoped job for any PUBLIC repo.
    try:
        result = await start_repository_analysis_job(
            repo_url=repo_url,
            user_id=current_user["_id"],
            force=force,
        )
        return {"message": "Repository intelligence job started", **result}

    except RepositoryNotAccessible as error:
        raise _reject_unseen_repository(error)

    except NotFoundError as error:
        raise _reject_unseen_repository(error)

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


# DEPRECATED: No frontend callers.  Use POST /analyze-ai/start.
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
