from pydantic import BaseModel, HttpUrl


class RepositoryAnalyzeRequest(BaseModel):

    repo_url: HttpUrl