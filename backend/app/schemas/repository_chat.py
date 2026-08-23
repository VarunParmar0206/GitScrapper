from pydantic import BaseModel, Field


class RepositoryQuestionRequest(BaseModel):
    question: str = Field(
        min_length=3,
        max_length=2000,
        description="A question about the indexed repository.",
    )


class RepositorySource(BaseModel):
    path: str
    start_line: int
    end_line: int
    reason: str


class RepositoryQuestionResponse(BaseModel):
    answer: str
    flow: list[str]
    sources: list[RepositorySource]
    follow_up_questions: list[str]