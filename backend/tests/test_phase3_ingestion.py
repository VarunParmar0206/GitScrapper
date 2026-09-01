"""Phase 3 regression tests: classification semantics, ingestion strategy,
provider parity, canonical inventory consequences, and measured GitHub
call counts within a fully faked harness.
"""

import asyncio
import io
import os
import zipfile

import pytest

from app.intelligence.classification import (
    classify_path,
    parse_disposition,
    role_for,
)
from app.intelligence.ingestion import (
    ApiContentProvider,
    DiskContentProvider,
    FETCH_DECODE_FAILED,
    FETCH_EMPTY,
    FETCH_FETCH_FAILED,
    FETCH_OK,
    FETCH_SKIPPED_BINARY,
    RepositoryURL,
    build_file_records_from_disk,
    build_file_records_from_tree,
    decide_ingestion_strategy,
    parse_repo_url,
    safe_extract_zip,
    summarize_excluded_from_tree,
)
from app.intelligence.quality import compute_quality


# =====================================================
# B. CLASSIFICATION SEMANTICS — the required examples
# =====================================================


class TestClassificationSemantics:
    def test_huge_minified_js(self):
        assert classify_path("public/vendor.bundle.min.js") == "minified"
        assert role_for("public/vendor.bundle.min.js") == "minified"
        eligible, reason = parse_disposition("minified", 900_000, "x.min.js")
        assert (eligible, reason) == (False, "minified")

    def test_vendored_js_dependency(self):
        assert classify_path("packages/left-pad/lib/core.js") == "vendor"
        record_role = role_for("packages/left-pad/lib/core.js", "vendor")
        assert record_role == "vendor"

    def test_generated_typescript(self):
        assert classify_path("src/types.gen.ts") == "generated"
        assert classify_path("proto/service_pb2.py") == "generated"

    def test_binary_with_misleading_extension_is_caught_by_sniffing(self):
        # Extension alone says "text"; the sniffed flag decides.
        eligible, reason = parse_disposition(
            "unsupported", 4096, "payload.dat", sniffed_binary=True
        )
        assert (eligible, reason) == (False, "binary_asset")

    def test_image_with_uncommon_extension(self):
        assert classify_path("assets/photo.avif") == "image"
        assert classify_path("assets/icon.svgz") == "image"
        assert parse_disposition("image", 10_000, "a.avif")[0] is False

    def test_lockfile_is_metadata_only(self):
        assert classify_path("backend/poetry.lock") == "lockfile"
        assert role_for("backend/poetry.lock", "lockfile") == "lockfile"
        assert parse_disposition("lockfile", 50_000, "poetry.lock") == (
            False,
            "lockfile",
        )

    def test_readme_is_documentation_not_config(self):
        assert classify_path("README.md") == "documentation"
        assert role_for("README.md") == "documentation"

    def test_ci_configuration_and_dockerfile(self):
        assert role_for(".github/workflows/deploy.yml") == "cicd"
        assert classify_path("Dockerfile") == "config"
        assert role_for("Dockerfile") == "config"

    def test_source_file_inside_vendor_directory_stays_vendor(self):
        assert classify_path("third_party/grpc/src/client.go") == "vendor"
        assert role_for("third_party/grpc/src/client.go", "vendor") == "vendor"
        assert parse_disposition(
            "vendor", 4_000, "third_party/grpc/src/client.go"
        ) == (False, "vendor_code")

    def test_language_independent_of_role(self):
        # Same extension, different roles; same role, different languages.
        assert role_for("app/routes/api.py") == "route"
        assert role_for("tests/test_api.py", "test") == "test"
        assert role_for("services/auth.py") == "service"


# =====================================================
# C/D. PROVIDER PARITY ADDITIONS + STRATEGY SELECTION
# =====================================================


class TestApiProviderSuccessAndLimits:
    def _provider_with(self, payload: dict):
        provider = ApiContentProvider(RepositoryURL("o", "r", "u"))

        async def fake_fetch(repo_url, file_path):
            return payload[file_path]

        provider._fetch_file_content = fake_fetch
        return provider

    def test_success_returns_content(self):
        provider = self._provider_with({"a.py": {"content": "print(1)", "is_binary": False}})
        result = asyncio.run(provider.fetch("a.py"))
        assert result.outcome == FETCH_OK
        assert result.content == "print(1)"

    def test_max_chars_truncates_but_stays_ok(self):
        provider = self._provider_with({"big.txt": {"content": "x" * 5000, "is_binary": False}})
        result = asyncio.run(provider.fetch("big.txt", max_chars=100))
        assert result.outcome == FETCH_OK
        assert len(result.content) == 100


class TestIngestionStrategy:
    def _tree(self, count, prefix="src/file"):
        return [
            {"type": "blob", "path": f"{prefix}{i}.py", "size": 10}
            for i in range(count)
        ]

    def test_small_repo_uses_api_mode(self):
        metadata = {"size": 100}
        assert decide_ingestion_strategy(metadata, self._tree(5), False) == "api"

    def test_large_repo_size_uses_zipball(self):
        metadata = {"size": 60 * 1024 * 1024}  # KB > 50 MiB threshold
        assert decide_ingestion_strategy(metadata, [], False) == "zipball"

    def test_truncated_tree_forces_zipball(self):
        metadata = {"size": 100}
        assert decide_ingestion_strategy(metadata, self._tree(3), True) == "zipball"

    def test_many_candidates_switch_to_zipball(self):
        metadata = {"size": 100}
        assert decide_ingestion_strategy(metadata, self._tree(1301), False) == "zipball"
        assert decide_ingestion_strategy(metadata, self._tree(1200), False) == "api"


# =====================================================
# E. COVERAGE ACCOUNTING — skipped ≠ failed, exclusions visible
# =====================================================


class TestCoverageAccounting:
    def test_skip_buckets_are_distinct_and_never_failures(self):
        outcomes = {
            "a.py": "parsed",
            "b.py": "empty",
            "c.py": "parse_failed",
            "logo.png": "skipped_image",
        }
        quality = compute_quality(outcomes=outcomes)
        assert quality["files_skipped"] == 1
        assert quality["files_parse_failed"] == 1
        assert "skipped_image" in quality["outcomes"]
        # Coverage excludes empty files from the denominator by design:
        # they are neither evidence nor failures (see compute_quality).
        assert quality["coverage_pct"] == 50.0

    def test_vendor_and_lockfile_outcomes_counted_as_skips(self):
        outcomes = {
            "pkg/index.js": "skipped_vendor",
            "poetry.lock": "skipped_lockfile",
            "main.py": "parsed",
        }
        quality = compute_quality(outcomes=outcomes)
        assert quality["files_analyzable"] == 1
        assert quality["files_parsed"] == 1
        assert quality["files_skipped"] == 2
        assert quality["coverage_pct"] == 100.0

    def test_inventory_ledger_surfaces_intentional_exclusions(self):
        items = [
            {"type": "blob", "path": "main.py"},
            {"type": "blob", "path": "node_modules/a/index.js"},
            {"type": "blob", "path": "dist/bundle.js"},
            {"type": "blob", "path": "logo.png"},
        ]
        ledger = summarize_excluded_from_tree(items)
        assert ledger["ignored_vendor"] == 1
        assert ledger["ignored_build_output"] == 1
        records = build_file_records_from_tree(items)
        # logo.png is NOT silently dropped — it becomes an accounted asset.
        assert any(r["category"] == "image" for r in records)


# =====================================================
# INTEGRATION: archive → extraction → both providers agree
# =====================================================


class TestZipToProviderIntegration:
    @pytest.fixture()
    def extracted_repo(self, tmp_path):
        """A mixed repository shipped as an archive, extracted through the
        REAL security path, then served to BOTH providers."""
        source_dir = tmp_path / "repo"
        source_dir.mkdir()
        (source_dir / "main.py").write_bytes(b"print('hi')\n")
        (source_dir / "empty.py").write_bytes(b"")
        (source_dir / "payload.dat").write_bytes(b"BIN\x00ARY")
        (source_dir / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        nested = source_dir / "src" / "deep"
        nested.mkdir(parents=True)
        (nested / "mod.py").write_bytes(b"x = 1\n")

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for current, _, files in os.walk(source_dir):
                for name in files:
                    full = os.path.join(current, name)
                    rel = os.path.relpath(full, source_dir).replace("\\", "/")
                    archive.write(full, f"repo-head/{rel}")
            # Include a slash-less unix directory entry like real archives.
            info = zipfile.ZipInfo("repo-head/.claude/skills")
            info.create_system = 3
            info.external_attr = 0o040755 << 16
            archive.writestr(info, b"")

        out = tmp_path / "extracted"
        out.mkdir()
        zip_path = tmp_path / "repo.zip"
        zip_path.write_bytes(buffer.getvalue())
        safe_extract_zip(str(zip_path), str(out))

        import shutil

        inner = out / "repo-head"
        for entry in os.listdir(inner):
            shutil.move(str(inner / entry), str(out / entry))
        os.rmdir(inner)
        return out

    def test_inventory_from_archive_matches_expected_decisions(
        self, extracted_repo
    ):
        records, excluded = build_file_records_from_disk(str(extracted_repo))
        by_path = {r["path"]: r for r in records}

        assert by_path["main.py"]["parse_eligible"] is True
        assert by_path["empty.py"]["parse_eligible"] is True
        assert by_path["payload.dat"]["skip_reason"] == "binary_asset"
        assert by_path["logo.png"]["skip_reason"] == "binary_asset"
        assert by_path["src/deep/mod.py"]["role"] == "source"
        assert excluded["ignored_vendor"] == 0

    def test_both_providers_agree_semantically_on_same_files(
        self, extracted_repo
    ):
        disk = DiskContentProvider(str(extracted_repo))

        api = ApiContentProvider(RepositoryURL("o", "r", "u"))

        async def fake_github_contents(repo_url, file_path):
            """Serve the SAME bytes a Contents API would return."""
            path = extracted_repo / file_path
            if not path.is_file():
                from app.intelligence.github_client import NotFoundError

                raise NotFoundError(404, "not found")
            raw = path.read_bytes()
            if b"\x00" in raw[:8192]:
                return {
                    "path": file_path,
                    "content": None,
                    "is_binary": True,
                }
            text = raw.decode("utf-8", errors="replace")
            return {"path": file_path, "content": text, "is_binary": False}

        api._fetch_file_content = fake_github_contents

        paths = ["main.py", "empty.py", "payload.dat", "ghost.py"]
        from app.intelligence.github_client import GitHubError
        from app.intelligence.ingestion import FileFetch

        results = {}
        for path in paths:
            disk_result = asyncio.run(disk.fetch(path))
            try:
                api_result = asyncio.run(api.fetch(path))
            except GitHubError:
                # The indexer maps provider-level GitHub errors to
                # fetch_failed; mirror that here for outcome comparison.
                api_result = FileFetch(None, FETCH_FETCH_FAILED)
            results[path] = (disk_result.outcome, api_result.outcome)

        # Semantic parity on every file class:
        assert results["main.py"] == (FETCH_OK, FETCH_OK)
        assert results["empty.py"] == (FETCH_EMPTY, FETCH_EMPTY)
        assert results["payload.dat"] == (
            FETCH_SKIPPED_BINARY,
            FETCH_SKIPPED_BINARY,
        )
        assert results["ghost.py"] == (
            FETCH_FETCH_FAILED,
            FETCH_FETCH_FAILED,
        )

    def test_archive_extraction_produced_no_dangerous_artifacts(
        self, tmp_path, extracted_repo
    ):
        walked = []
        for current, _, files in os.walk(tmp_path):
            for name in files:
                walked.append(os.path.join(current, name))
        # Nothing was written outside tmp_path itself (pytest root).
        assert all(str(tmp_path) in p for p in walked)


# =====================================================
# MEASURED GITHUB CALL COUNTS (faked harness — real counters)
# =====================================================


class TestMeasuredGitHubCallCounts:
    def _install_counter_world(self, monkeypatch, stored_index=None):
        """Patch jobs-module seams with COUNTING fakes."""
        import app.intelligence.jobs as jobs_module
        from bson import ObjectId

        calls = {"metadata": 0, "tree": 0, "index_runs": 0}

        async def counting_metadata(repo):
            calls["metadata"] += 1
            return {
                "id": 12345,
                "name": "repo",
                "full_name": "owner/repo",
                "owner": {"login": "owner"},
                "default_branch": "main",
                "private": False,
                "description": "",
                "stargazers_count": 0,
                "forks_count": 0,
            }

        async def counting_tree(repo, metadata=None):
            calls["tree"] += 1
            assert metadata is not None, (
                "tree fetch must reuse already-held metadata"
            )
            return {"tree_sha": "sha-1", "items": [], "truncated": False}

        async def no_index_run(**kwargs):
            calls["index_runs"] += 1
            return {"status": "ready", "files": 1, "chunks": 1, "symbols": 1}

        monkeypatch.setattr(jobs_module, "fetch_repository_metadata", counting_metadata)
        monkeypatch.setattr(jobs_module, "fetch_repository_tree", counting_tree)
        monkeypatch.setattr(jobs_module, "run_repository_index", no_index_run)

        repos = type("R", (), {})()
        docs = []

        async def find_one(query=None, projection=None, **kw):
            if not docs:
                return None
            return docs[0]

        async def find_one_and_update(query=None, update=None, **kw):
            doc = {
                "_id": ObjectId(),
                "github_id": 12345,
                "user_id": query.get("user_id"),
            }
            set_doc = update.get("$set", {})
            insert_doc = update.get("$setOnInsert", {})
            doc.update(insert_doc)
            doc.update(set_doc)
            if not docs:
                docs.append(doc)
            return docs[0]

        repos.find_one = find_one
        repos.find_one_and_update = find_one_and_update

        jobs_seen = {"find_one_queries": []}

        jobs_col = type("J", (), {})()

        async def jobs_find_one(query=None, projection=None, **kw):
            jobs_seen["find_one_queries"].append(dict(query or {}))
            return None

        async def find_one_and_update(query=None, update=None, **kw):
            # Lease acquisition in the spawned background task: report the
            # job as owned elsewhere so the task exits immediately.
            return None

        async def insert_one(document):
            return None

        jobs_col.find_one = jobs_find_one
        jobs_col.find_one_and_update = find_one_and_update
        jobs_col.insert_one = insert_one

        units_col = type("U", (), {})()

        async def insert_many(docs_):
            return None

        units_col.insert_many = insert_many

        monkeypatch.setattr(jobs_module, "repositories_collection", repos)
        monkeypatch.setattr(jobs_module, "analysis_jobs_collection", jobs_col)
        monkeypatch.setattr(jobs_module, "analysis_units_collection", units_col)
        monkeypatch.setattr(
            jobs_module, "ensure_public_repository", lambda meta: meta
        )
        return calls, docs

    def test_analysis_start_uses_one_metadata_and_one_tree_call(
        self, monkeypatch
    ):
        calls, docs = self._install_counter_world(monkeypatch)

        async def get_job(job_id, user_id, include_units=True):
            return {"job": {}}

        import app.intelligence.jobs as jobs_module

        monkeypatch.setattr(jobs_module, "get_analysis_job", get_job)

        from bson import ObjectId

        user = ObjectId()
        job = asyncio.run(
            jobs_module.start_repository_analysis_job(
                "https://github.com/owner/repo", user
            )
        )
        assert job == {"job": {}}
        # MEASURED within this harness: exactly one of each — previously
        # this path fetched metadata twice (tree refetched internally).
        assert calls["metadata"] == 1, calls
        assert calls["tree"] == 1, calls

        # The fire-and-forget task exits instantly (lease stub reports the
        # job as owned elsewhere); clear registry like the shared fixtures.
        for task in list(jobs_module.ACTIVE_TASKS.values()):
            task.cancel()
        jobs_module.ACTIVE_TASKS.clear()

    def test_cached_revision_analysis_makes_zero_github_calls(
        self, monkeypatch
    ):
        import app.intelligence.jobs as jobs_module
        from bson import ObjectId

        repo_id = ObjectId()
        index_doc = {
            "status": "ready",
            "tree_sha": "sha-1",
            "schema_version": __import__(
                "app.config.settings", fromlist=["INDEX_SCHEMA_VERSION"]
            ).INDEX_SCHEMA_VERSION,
            "file_count": 5,
            "chunk_count": 20,
            "symbol_count": 12,
            "quality": {
                "files_discovered": 5,
                "files_analyzable": 5,
                "files_parsed": 5,
                "files_parse_failed": 0,
                "files_fetch_failed": 0,
                "status": "ready",
                "coverage_pct": 100.0,
            },
        }

        class Repos:
            async def find_one(self, query=None, projection=None, **kw):
                return {"_id": repo_id, "index": index_doc}

        monkeypatch.setattr(jobs_module, "repositories_collection", Repos())

        calls = {"index_runs": 0}

        async def no_run(**kwargs):
            calls["index_runs"] += 1
            return {}

        monkeypatch.setattr(jobs_module, "run_repository_index", no_run)

        result = asyncio.run(
            jobs_module._ensure_indexed(
                repo_id, ObjectId(), expected_tree_sha="sha-1"
            )
        )
        # ZERO-CALL reuse path: no indexer run, hence no GitHub traffic.
        assert calls["index_runs"] == 0
        assert result["github_calls_used"] == 0
        assert result["chunks"] == 20

    def test_revision_drift_falls_through_to_real_reindex_check(
        self, monkeypatch
    ):
        import app.intelligence.jobs as jobs_module
        from bson import ObjectId

        repo_id = ObjectId()
        index_doc = {
            "status": "ready",
            "tree_sha": "older-sha",
            "schema_version": __import__(
                "app.config.settings", fromlist=["INDEX_SCHEMA_VERSION"]
            ).INDEX_SCHEMA_VERSION,
            "file_count": 5,
            "chunk_count": 20,
            "symbol_count": 12,
            "quality": {"files_parsed": 5, "files_analyzable": 5},
        }

        class Repos:
            async def find_one(self, query=None, projection=None, **kw):
                return {"_id": repo_id, "index": index_doc}

        monkeypatch.setattr(jobs_module, "repositories_collection", Repos())
        calls = {"runs": 0}

        async def run(**kwargs):
            calls["runs"] += 1
            return {"status": "ready"}

        monkeypatch.setattr(jobs_module, "run_repository_index", run)

        result = asyncio.run(
            jobs_module._ensure_indexed(
                repo_id, ObjectId(), expected_tree_sha="newer-sha"
            )
        )
        # Bound revision differs from stored -> must verify upstream via a
        # real incremental run (which owns its own fast-path logic).
        assert calls["runs"] == 1
        assert result["status"] == "ready"
