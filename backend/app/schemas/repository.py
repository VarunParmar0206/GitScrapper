from pydantic import BaseModel, Field, HttpUrl


class RepositoryAnalyzeRequest(BaseModel):

    repo_url: HttpUrl


class FileAnalysisRequest(BaseModel):
    """Request AI analysis for one indexed repository file."""

    path: str = Field(min_length=1, max_length=500)
    # force re-runs the analysis even when a current result exists.
    force: bool = False