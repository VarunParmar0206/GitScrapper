from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
)

from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.core.rate_limit import (
    ai_analyze_limiter,
    enforce_expensive_endpoint_limits,
)
from app.dependencies.auth import (
    get_current_user,
)

from app.services.ai_service import (
    analyze_code,
)


logger = get_logger("routes.ai")

router = APIRouter(
    prefix="/api/ai",
    tags=["AI Analysis"],
    # DEPRECATED: This router's /analyze endpoint has no frontend callers.
    # Use POST /api/repositories/{id}/files/analyze instead (persistent,
    # revision-aware, background job).  Kept for backward-compat only.
)


class AnalyzeCodeRequest(BaseModel):
    # Upper bound on source size: this endpoint fans out one Groq request
    # per chunk, so an unbounded body would multiply into real provider and
    # memory cost. 120k chars (~40k tokens) stays comfortably within the
    # chunked-analysis path's design envelope.
    code: str = Field(min_length=1, max_length=120_000)
    file_path: str = Field(min_length=1, max_length=500)


# DEPRECATED: No frontend callers.  Use POST /api/repositories/{id}/files/analyze.
@router.post("/analyze")
async def analyze_file_with_ai(
    request: AnalyzeCodeRequest,
    http_request: Request,
    current_user=Depends(get_current_user),
):
    # Per-request Groq spend is significant; limit before calling the model.
    enforce_expensive_endpoint_limits(
        http_request,
        current_user["_id"],
        user_limiter=ai_analyze_limiter,
    )

    try:

        result = await analyze_code(
            code=request.code,
            file_path=request.file_path,
        )

        return {
            "message": "Code analyzed successfully",
            "file_path": request.file_path,
            "analysis": result,
        }

    except ValueError as error:

        logger.warning(
            "ai_analysis_validation_rejected",
            extra={"file_path": request.file_path},
        )

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(error),
        )

    except Exception as error:

        logger.error(
            "ai_analysis_failed",
            extra={"file_path": request.file_path},
            exc_info=error,
        )

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to analyze code with AI.",
        )
