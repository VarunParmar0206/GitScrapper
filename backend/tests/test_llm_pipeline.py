"""Regression tests: the staged LLM intelligence pipeline.

Root causes covered here (runtime failure report):
- `overview` was only bound on the force_refresh path → UnboundLocalError
  on every normal analysis run.
- `repository_chunks_collection` was used but never imported → every
  important-file summary failed with NameError.
- force_refresh referenced an unimported invalidate_summaries → NameError.

The fakes model the pipeline's seams: Mongo collections, the summary
cache, and the Groq call. run_full_validation / ranking stay real so the
document shape contract is exercised end to end.
"""

import pytest
from bson import ObjectId

import app.intelligence.llm_pipeline as llm_pipeline
from app.intelligence.llm_pipeline import run_intelligence_pipeline


REPOSITORY_ID = ObjectId()
USER_ID = ObjectId()

OVERVIEW_MARKER = "Analyze this GitHub repository metadata"
MODULE_MARKER = "Summarize this module"
FILE_MARKER = "Explain what this file contributes"
SYNTHESIS_MARKER = "Combine the evidence"


def _repo_doc():
    return {
        "_id": REPOSITORY_ID,
        "github_id": 123,
        "repo_url": "https://github.com/owner/repo",
        "name": "repo",
        "full_name": "owner/repo",
        "owner": "owner",
        "default_branch": "main",
        "tech_stack": {
            "languages": {"Python": 2},
            "frameworks": [{"name": "FastAPI"}],
            "databases": [],
            "entry_points": [],
        },
        "index": {
            "status": "ready",
            "quality": {"files_parsed": 2, "coverage_pct": 100.0},
        },
    }


def _file_doc(path, score=0.5):
    return {
        "path": path,
        "filename": path.rsplit("/", 1)[-1],
        "language": "Python",
        "category": "source",
        "role": "source",
        "symbol_count": 1,
        "line_count": 20,
        "importance_score": score,
        "has_endpoints": False,
        "defines_db_models": False,
        "imports": ["os"],
        "content_hash": f"hash-{path}",
        "is_test": False,
    }


def _module_doc():
    return {
        "path": "__root__",
        "file_count": 2,
        "files": ["src/main.py", "src/util.py"],
        "aggregate_hash": "module-hash",
    }


class FakeCursor:
    """Async cursor supporting sort/limit/to_list and async iteration."""

    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, *args, **kwargs):
        return self

    def limit(self, count):
        self._docs = self._docs[:count]
        return self

    def __aiter__(self):
        self._it = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration from None

    async def to_list(self, length=None):
        docs = list(self._docs)
        if isinstance(length, int) and length >= 0:
            docs = docs[:length]
        return docs


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def find(self, query=None, projection=None):
        return FakeCursor(self.docs)

    async def find_one(self, query=None, *args, **kwargs):
        for doc in self.docs:
            if all(doc.get(key) == value for key, value in (query or {}).items()):
                return doc
        return None


class FakeWorld:
    """All collection seams run_intelligence_pipeline touches."""

    def __init__(self):
        self.repositories = FakeCollection([_repo_doc()])
        self.files = FakeCollection(
            [
                _file_doc("src/main.py", score=0.9),
                _file_doc("src/util.py", score=0.6),
            ]
        )
        self.modules = FakeCollection([_module_doc()])
        self.symbols = FakeCollection()
        self.chunks = FakeCollection(
            [
                {
                    "path": "src/main.py",
                    "start_line": 1,
                    "end_line": 10,
                    "content": "def main():\n    return 'hello'",
                    "symbol_names": ["main"],
                    "importance_score": 0.9,
                }
            ]
        )

    def install(self, monkeypatch):
        monkeypatch.setattr(
            llm_pipeline, "repositories_collection", self.repositories
        )
        monkeypatch.setattr(llm_pipeline, "repository_files_collection", self.files)
        monkeypatch.setattr(
            llm_pipeline, "repository_modules_collection", self.modules
        )
        monkeypatch.setattr(
            llm_pipeline, "repository_symbols_collection", self.symbols
        )
        # Regression guard: this import was missing and every file summary
        # failed with NameError. If it regresses, AttributeError surfaces
        # here instead of a silently degraded analysis.
        assert hasattr(llm_pipeline, "repository_chunks_collection")
        monkeypatch.setattr(
            llm_pipeline, "repository_chunks_collection", self.chunks
        )


class FakeCache:
    def __init__(self, seeded=None):
        self.seeded = dict(seeded or {})
        self.set_calls = []
        self.invalidated = []

    async def get(self, repository_id, level, target, content_hash):
        return self.seeded.get((level, target))

    async def set(
        self, repository_id, level, target, content_hash, summary, metadata=None
    ):
        self.set_calls.append((level, target))

    async def invalidate(self, repository_id, level=None):
        self.invalidated.append(level)


class FakeGroq:
    def __init__(self, overrides=None):
        self.calls = []
        self.overrides = dict(overrides or {})

    async def __call__(self, prompt, max_completion_tokens=None):
        self.calls.append(prompt)
        for marker, response in self.overrides.items():
            if marker in prompt:
                return response
        if OVERVIEW_MARKER in prompt:
            return {"what_is_this_project": "demo", "purpose": "testing"}
        if MODULE_MARKER in prompt:
            return {"name": "root", "purpose": "core logic"}
        if FILE_MARKER in prompt:
            return {"summary": "does things", "responsibility": "core"}
        if SYNTHESIS_MARKER in prompt:
            return {
                "architecture": {"summary": "layered"},
                "how_it_works": {"summary": "works", "workflow": []},
                "workflows": [],
                "issues": [],
                "recommendations": [],
            }
        raise AssertionError(f"Unexpected LLM prompt: {prompt[:80]}")

    def calls_with(self, marker):
        return [call for call in self.calls if marker in call]


@pytest.fixture
def pipeline(monkeypatch):
    world = FakeWorld()
    world.install(monkeypatch)
    cache = FakeCache()
    groq = FakeGroq()

    monkeypatch.setattr(llm_pipeline, "get_cached_summary", cache.get)
    monkeypatch.setattr(llm_pipeline, "set_cached_summary", cache.set)
    monkeypatch.setattr(llm_pipeline, "invalidate_summaries", cache.invalidate)
    monkeypatch.setattr("app.services.ai_service._ask_groq", groq)

    world.cache = cache
    world.groq = groq
    return world


@pytest.mark.anyio
async def test_normal_path_no_longer_raises_unbound_overview(pipeline):
    """Regression: force_refresh=False previously hit `if not isinstance(
    overview, ...)` with overview never assigned → UnboundLocalError."""
    result = await run_intelligence_pipeline(
        repository_id=REPOSITORY_ID,
        user_id=USER_ID,
        progress_cb=None,
        force_refresh=False,
    )

    assert result["analysis"]["overview"] == {
        "what_is_this_project": "demo",
        "purpose": "testing",
    }
    assert result["quality"]["status"] in {"completed", "partial"}


@pytest.mark.anyio
async def test_cached_overview_is_reused_without_llm_call(pipeline):
    pipeline.cache.seeded[
        ("repository", "/")
    ] = {"what_is_this_project": "from-cache"}

    result = await run_intelligence_pipeline(
        repository_id=REPOSITORY_ID,
        user_id=USER_ID,
        force_refresh=False,
    )

    assert result["analysis"]["overview"]["what_is_this_project"] == (
        "from-cache"
    )
    assert pipeline.groq.calls_with(OVERVIEW_MARKER) == []


@pytest.mark.anyio
async def test_force_refresh_invalidates_and_reruns_overview(pipeline):
    pipeline.cache.seeded[
        ("repository", "/")
    ] = {"what_is_this_project": "stale"}

    result = await run_intelligence_pipeline(
        repository_id=REPOSITORY_ID,
        user_id=USER_ID,
        force_refresh=True,
    )

    assert sorted(pipeline.cache.invalidated) == ["architecture", "repository"]
    assert result["analysis"]["overview"] == {
        "what_is_this_project": "demo",
        "purpose": "testing",
    }
    assert len(pipeline.groq.calls_with(OVERVIEW_MARKER)) == 1


@pytest.mark.anyio
async def test_file_summaries_use_code_chunks_and_succeed(pipeline):
    """Regression: the chunks collection import was missing; every file
    summary failed with NameError and the report degraded silently."""
    result = await run_intelligence_pipeline(
        repository_id=REPOSITORY_ID,
        user_id=USER_ID,
        force_refresh=False,
    )

    assert result["file_summary_failures"] == []
    summaries = result["analysis"]["important_files"]
    assert summaries
    assert all(
        item["purpose"] == "does things" for item in summaries
    )


@pytest.mark.anyio
async def test_failed_llm_stage_degrades_honestly_not_fake_success(pipeline):
    pipeline.groq.overrides[OVERVIEW_MARKER] = None  # unusable output

    result = await run_intelligence_pipeline(
        repository_id=REPOSITORY_ID,
        user_id=USER_ID,
        force_refresh=False,
    )

    warnings = result["quality"]["llm_stages_degraded"]
    assert any("overview" in warning.lower() for warning in warnings)
    # An empty overview must never be reported as a fully successful run.
    assert result["quality"]["status"] == "partial"
    assert result["analysis"]["overview"] == {}


@pytest.mark.anyio
async def test_failed_file_summary_is_recorded_not_swallowed(monkeypatch):
    world = FakeWorld()
    world.install(monkeypatch)
    cache = FakeCache()

    groq = FakeGroq(overrides={FILE_MARKER: RuntimeError.__name__})

    async def broken_file_llm(prompt, max_completion_tokens=None):
        if FILE_MARKER in prompt:
            raise RuntimeError("groq unavailable")
        return await groq(prompt, max_completion_tokens)

    monkeypatch.setattr(llm_pipeline, "get_cached_summary", cache.get)
    monkeypatch.setattr(llm_pipeline, "set_cached_summary", cache.set)
    monkeypatch.setattr(llm_pipeline, "invalidate_summaries", cache.invalidate)
    monkeypatch.setattr(
        "app.services.ai_service._ask_groq", broken_file_llm
    )

    result = await run_intelligence_pipeline(
        repository_id=REPOSITORY_ID,
        user_id=USER_ID,
        force_refresh=False,
    )

    failures = result["file_summary_failures"]
    assert len(failures) == len(result["analysis"]["important_files"])
    assert all(f["error_type"] == "RuntimeError" for f in failures)
    assert result["quality"]["status"] == "partial"
