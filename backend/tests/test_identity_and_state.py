"""Phase 2 regression tests: repository identity, canonical inventory,
index state contract, provider outcome parity, and legacy adapters.

All tests are pure/offline: GitHub and Mongo are faked at module seams.
"""

import asyncio

import pytest

from app.intelligence.classification import (
    IGNORED_DIRECTORIES,
    classify_path,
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
    canonical_repo_url,
    normalize_repo_slug,
    parse_repo_url,
    repo_slug_from_url,
)
from app.intelligence.index_state import (
    IndexState,
    effective_state,
    evaluate_persisted_index,
)
from app.intelligence.quality import compute_quality, decide_index_status


# =====================================================
# A. URL IDENTITY
# =====================================================


class TestUrlIdentity:
    @pytest.mark.parametrize(
        "variant",
        [
            "https://github.com/owner/repo",
            "https://github.com/owner/repo/",
            "https://github.com/owner/repo.git",
            "https://github.com/OWNER/REPO",
            "https://www.github.com/Owner/Repo/",
            "owner/repo",
            "OWNER/REPO.git",
        ],
    )
    def test_equivalent_variants_share_identity(self, variant):
        parsed = parse_repo_url(variant)
        assert parsed.slug == "owner/repo"
        assert parsed.canonical_url == "https://github.com/owner/repo"
        assert repo_slug_from_url(variant) == "owner/repo"

    def test_different_repositories_are_different_identities(self):
        assert repo_slug_from_url("https://github.com/owner/repo") != (
            repo_slug_from_url("https://github.com/owner/other")
        )
        assert repo_slug_from_url("https://github.com/alice/repo") != (
            repo_slug_from_url("https://github.com/bob/repo")
        )

    def test_canonical_helpers(self):
        assert normalize_repo_slug("  Alice ", "Repo.X ") == "alice/repo.x"
        assert canonical_repo_url("Alice", "Repo") == "https://github.com/alice/repo"
        assert RepositoryURL("A", "B", "u").canonical_url == (
            "https://github.com/a/b"
        )


# =====================================================
# B. REPOSITORY IDENTITY SAFETY (job binding)
# =====================================================


class _FakeJobCollection:
    def __init__(self, doc):
        self.doc = doc

    async def find_one(self, query, projection=None):
        if self.doc and self.doc.get("job_id") == query.get("job_id"):
            return self.doc
        return None


class _FakeRepoCollection:
    def __init__(self, doc):
        self.doc = doc

    async def find_one(self, query, projection=None):
        from bson import ObjectId

        if self.doc and self.doc.get("_id") == query.get("_id"):
            return self.doc
        return None


class TestIndexJobBinding:
    def _validator(self, monkeypatch, job_doc, repo_doc):
        import app.intelligence.jobs as jobs_module
        from bson import ObjectId

        repo_id = ObjectId()
        job_doc = {"job_id": "j1", "repository_id": repo_id, **job_doc}
        repo_doc = {"_id": repo_id, **repo_doc}
        monkeypatch.setattr(
            jobs_module, "analysis_jobs_collection", _FakeJobCollection(job_doc)
        )
        monkeypatch.setattr(
            jobs_module, "repositories_collection", _FakeRepoCollection(repo_doc)
        )
        return jobs_module._validate_index_job_binding, repo_id

    def test_matching_identity_passes(self, monkeypatch):
        validator, repo_id = self._validator(
            monkeypatch,
            {"repository_slug": "owner/repo"},
            {
                "repo_url": "https://github.com/OWNER/REPO.git",
                "owner": "owner",
                "name": "repo",
            },
        )
        asyncio.run(validator("j1", repo_id))

    def test_slug_mismatch_fails_loudly(self, monkeypatch):
        validator, repo_id = self._validator(
            monkeypatch,
            {"repository_slug": "owner/repo"},
            {"repo_url": "https://github.com/owner/other", "owner": "o", "name": "x"},
        )
        with pytest.raises(ValueError, match="identity changed"):
            asyncio.run(validator("j1", repo_id))

    def test_job_bound_to_other_record_refuses(self, monkeypatch):
        import app.intelligence.jobs as jobs_module
        from bson import ObjectId

        other_id = ObjectId()
        monkeypatch.setattr(
            jobs_module,
            "analysis_jobs_collection",
            _FakeJobCollection(
                {"job_id": "j1", "repository_id": other_id,
                 "repository_slug": "owner/repo"}
            ),
        )
        repo_doc = {
            "_id": ObjectId(),
            "repo_url": "https://github.com/owner/repo",
        }
        monkeypatch.setattr(
            jobs_module,
            "repositories_collection",
            _FakeRepoCollection(repo_doc),
        )
        with pytest.raises(ValueError, match="different repository"):
            asyncio.run(jobs_module._validate_index_job_binding("j1", repo_doc["_id"]))

    def test_legacy_job_without_slug_still_runs(self, monkeypatch):
        validator, repo_id = self._validator(
            monkeypatch,
            {},
            {"repo_url": "https://github.com/owner/repo"},
        )
        asyncio.run(validator("j1", repo_id))


class TestIndexerIdentityGuard:
    def test_url_pointing_elsewhere_never_indexes(self, monkeypatch):
        """The record says owner/name=A/B but its URL resolves to A/C."""
        import app.intelligence.indexer as indexer_module

        class _RepoColl:
            async def find_one(self, query, projection=None):
                return {
                    "_id": query.get("_id"),
                    "repo_url": "https://github.com/acme/other-repo",
                    "owner": "acme",
                    "name": "real-repo",
                    "index": {},
                }

            async def update_one(self, query, update):
                return None

        monkeypatch.setattr(indexer_module, "repositories_collection", _RepoColl())

        async def _fail_metadata(repo):  # must never be reached
            raise AssertionError("GitHub metadata fetched despite identity mismatch")

        monkeypatch.setattr(indexer_module, "fetch_repository_metadata", _fail_metadata)

        with pytest.raises(ValueError, match="identity mismatch"):
            asyncio.run(
                indexer_module.run_repository_index(
                    repository_id="64b000000000000000000001",
                    user_id="64b000000000000000000002",
                )
            )


# =====================================================
# C. CANONICAL INVENTORY (language vs role/category)
# =====================================================


@pytest.fixture()
def mixed_repo(tmp_path):
    (tmp_path / "services").mkdir()
    (tmp_path / "services" / "auth.py").write_text("def login(): ...\n")
    (tmp_path / "README.md").write_text("# docs\n")
    (tmp_path / "app.min.js").write_text("var a=1;")  # root-level minified

    # Vendored bundle OUTSIDE the hard-ignored directories so it actually
    # enters the inventory: language=JavaScript, role=vendor.
    vendored = tmp_path / "packages" / "left-pad"
    vendored.mkdir(parents=True)
    (vendored / "core.js").write_text("module.exports = () => 1;\n")

    lock = tmp_path / "poetry.lock"
    lock.write_text("[[package]]\n")
    return tmp_path


class TestCanonicalInventory:
    def test_one_record_per_file_with_role_language_split(self, mixed_repo):
        records, _ = build_file_records_from_disk(str(mixed_repo))
        by_path = {record["path"]: record for record in records}

        source = by_path["services/auth.py"]
        assert source["language"] == "Python"
        assert source["category"] == "source"
        assert source["role"] == "service"

        vendor = by_path["packages/left-pad/core.js"]
        assert vendor["language"] == "JavaScript"
        assert vendor["category"] == "vendor"
        assert vendor["role"] == "vendor"
        assert vendor["parse_eligible"] is False
        assert vendor["skip_reason"] == "vendor_code"

        readme = by_path["README.md"]
        assert readme["language"] == "Markdown"
        assert readme["category"] == "documentation"
        assert readme["role"] == "documentation"

        minified = by_path["app.min.js"]
        assert minified["category"] == "minified"
        assert minified["role"] == "minified"
        assert minified["skip_reason"] == "minified"

        lock = by_path["poetry.lock"]
        assert lock["category"] == "lockfile"
        assert lock["role"] == "lockfile"

    def test_roles_never_derive_from_language_alone(self):
        # Same language, different semantic roles.
        assert role_for("src/utils/math.ts") == "util"
        assert role_for("src/components/Button.tsx") == "component"
        assert role_for("packages/pkg/index.ts") == "vendor"
        assert role_for("app.min.js") == "minified"

    def test_legacy_role_contract_preserved(self):
        assert role_for("app/routes/api.py") == "route"
        assert role_for("app/models/user.py") == "model"
        assert role_for(".github/workflows/ci.yml") == "cicd"
        assert role_for("main.py") == "entry_point"


# =====================================================
# D. INDEX STATE MODEL + TRANSITIONS + CORRUPT DETECTION
# =====================================================


def _index_doc(status="ready", files=10, chunks=40, symbols=25, quality=None,
               tree_sha="t1", schema="3"):
    return {
        "status": status,
        "tree_sha": tree_sha,
        "schema_version": schema,
        "file_count": files,
        "chunk_count": chunks,
        "symbol_count": symbols,
        "quality": quality or {
            "files_discovered": files,
            "files_analyzable": files,
            "files_parsed": files,
            "files_parse_failed": 0,
            "files_fetch_failed": 0,
        },
    }


class TestIndexStateModel:
    def test_explicit_enum_and_wire_compatibility(self):
        assert IndexState.DISCOVERED.value == "not_started"
        assert IndexState.CORRUPT_INDEX.value == "corrupt_index"
        assert {s.value for s in IndexState} >= {
            "not_started", "queued", "indexing",
            "ready", "partial", "stale", "failed", "corrupt_index",
        }

    def test_happy_transition_chain(self):
        assert evaluate_persisted_index(None).state is IndexState.DISCOVERED
        assert evaluate_persisted_index(_index_doc(status="queued")).state is IndexState.QUEUED
        assert evaluate_persisted_index(_index_doc(status="indexing")).state is IndexState.INDEXING
        health = evaluate_persisted_index(_index_doc())
        assert health.state is IndexState.READY
        assert health.is_usable_basis_for_analysis() is True

    def test_indexing_to_partial_on_failures(self):
        doc = _index_doc(
            quality={
                "files_discovered": 10, "files_analyzable": 10,
                "files_parsed": 8, "files_parse_failed": 2,
                "files_fetch_failed": 0,
            }
        )
        health = evaluate_persisted_index(doc)
        assert health.state is IndexState.PARTIAL
        assert any("2 file(s) failed" in r for r in health.reasons)

    def test_indexing_to_failed_when_nothing_parses(self):
        doc = _index_doc(
            status="ready",
            quality={
                "files_discovered": 10, "files_analyzable": 10,
                "files_parsed": 0, "files_parse_failed": 10,
                "files_fetch_failed": 0,
            },
        )
        assert evaluate_persisted_index(doc).state is IndexState.FAILED

    def test_ready_to_stale_on_tree_drift(self):
        health = evaluate_persisted_index(_index_doc())
        assert effective_state(
            health, stored_tree_sha="t1", current_tree_sha="t2"
        ) is IndexState.STALE
        assert effective_state(
            health, stored_tree_sha="t1", current_tree_sha="t1"
        ) is IndexState.READY

    def test_schema_drift_reads_as_stale(self):
        health = evaluate_persisted_index(_index_doc(schema="2"))
        assert effective_state(
            health,
            stored_tree_sha="t1",
            current_tree_sha="t1",
            stored_schema_version="2",
            current_schema_version="3",
        ) is IndexState.STALE

    def test_failed_never_masquerades_as_stale(self):
        doc = _index_doc(status="failed", files=0, quality={})
        health = evaluate_persisted_index(doc)
        assert effective_state(
            health, stored_tree_sha="t1", current_tree_sha="moved-on"
        ) is IndexState.FAILED


class TestCorruptIndexDetection:
    def test_success_claim_with_zero_records_is_corrupt(self):
        doc = _index_doc(files=0, quality={"files_discovered": 0})
        health = evaluate_persisted_index(doc)
        assert health.state is IndexState.CORRUPT_INDEX

    def test_source_parsed_but_zero_semantic_evidence_is_corrupt(self):
        """THE Phase 1 finding: files>0 + parsed>0 but no chunks/symbols."""
        doc = _index_doc(
            files=6,
            chunks=0,
            symbols=0,
            quality={
                "files_discovered": 6, "files_analyzable": 6,
                "files_parsed": 6, "files_parse_failed": 0,
                "files_fetch_failed": 0,
            },
        )
        health = evaluate_persisted_index(doc)
        assert health.state is IndexState.CORRUPT_INDEX
        assert any("chunks or symbols" in r for r in health.reasons)

    def test_decide_index_status_corrupt_with_persisted_counts(self):
        quality = compute_quality(
            outcomes={f"f{i}.py": "parsed" for i in range(5)}
        )
        status, warnings = decide_index_status(
            quality, persisted_chunks=0, persisted_symbols=0
        )
        assert status == "corrupt_index"
        assert any("no chunks or symbols" in w for w in warnings)

    def test_decide_index_status_unchanged_without_counters(self):
        """Existing call signature keeps legacy behavior (no fake proof)."""
        quality = compute_quality(
            outcomes={f"f{i}.py": "parsed" for i in range(5)}
        )
        status, _ = decide_index_status(quality)
        assert status == "ready"

    def test_asset_only_repo_is_not_corrupt(self):
        quality = compute_quality(
            outcomes={f"img{i}.png": "skipped_binary" for i in range(4)}
        )
        status, warnings = decide_index_status(
            quality, persisted_chunks=0, persisted_symbols=0
        )
        assert status == "ready"
        assert any("No analyzable source" in w for w in warnings)


class TestEnsureIndexedHealthGate:
    def test_ready_claim_with_zero_chunks_triggers_rebuild(self, monkeypatch):
        import app.intelligence.jobs as jobs_module

        index_doc = _index_doc(files=6, chunks=0, symbols=0)
        calls = {"find_one": []}

        class _Repos:
            async def find_one(self, query, projection=None):
                calls["find_one"].append(projection)
                if projection and "index.status" in projection:
                    return {"index": {"status": "ready", "job_id": None}}
                return {"index": index_doc}

        monkeypatch.setattr(jobs_module, "repositories_collection", _Repos())

        captured = {}

        async def fake_reindex(repository_id, user_id, force=False):
            captured["force"] = force
            return {"status": "ready", "files": 6, "chunks": 40, "symbols": 25}

        monkeypatch.setattr(jobs_module, "run_repository_index", fake_reindex)

        result = asyncio.run(
            jobs_module._ensure_indexed(
                "64b000000000000000000001", "64b000000000000000000002"
            )
        )
        # The corrupt gate rebuilt instead of trusting the ready claim...
        assert captured["force"] is True
        # ...and the fresh result flows back to the caller.
        assert result["chunks"] == 40


# =====================================================
# E. PROVIDER OUTCOME CONTRACT (API vs ZIP parity)
# =====================================================


class TestProviderOutcomeParity:
    def test_api_empty_file_is_empty(self):
        provider = ApiContentProvider(RepositoryURL("o", "r", "u"))

        async def fake_fetch(repo_url, file_path):
            return {"path": file_path, "content": "", "is_binary": False}

        provider._fetch_file_content = fake_fetch
        result = asyncio.run(provider.fetch("empty.py"))
        assert result.outcome == FETCH_EMPTY
        assert result.content == ""

    def test_zip_empty_file_is_empty_too(self, tmp_path):
        (tmp_path / "empty.py").write_text("")
        provider = DiskContentProvider(str(tmp_path))
        result = asyncio.run(provider.fetch("empty.py"))
        assert result.outcome == FETCH_EMPTY
        assert result.content == ""
        # THE parity assertion: both providers agree semantically.
        api_provider = ApiContentProvider(RepositoryURL("o", "r", "u"))

        async def fake_fetch(repo_url, file_path):
            return {"path": file_path, "content": "", "is_binary": False}

        api_provider._fetch_file_content = fake_fetch
        api_result = asyncio.run(api_provider.fetch("empty.py"))
        assert api_result.outcome == result.outcome

    def test_binary_sniffing_marks_skipped_in_both_modes(self, tmp_path):
        payload = b"ABC\x00\x01\x02DEF"
        (tmp_path / "payload.dat").write_bytes(payload)

        disk = DiskContentProvider(str(tmp_path))
        disk_result = asyncio.run(disk.fetch("payload.dat"))
        assert disk_result.outcome == FETCH_SKIPPED_BINARY
        assert disk_result.content is None

        api_provider = ApiContentProvider(RepositoryURL("o", "r", "u"))

        async def fake_fetch(repo_url, file_path):
            return {"path": file_path, "content": None, "is_binary": True}

        api_provider._fetch_file_content = fake_fetch
        api_result = asyncio.run(api_provider.fetch("payload.dat"))
        assert api_result.outcome == FETCH_SKIPPED_BINARY

    def test_api_decode_failure_maps_to_decode_failed(self):
        from app.services.repository_service import (
            fetch_file_content as _real_marker,
        )

        provider = ApiContentProvider(RepositoryURL("o", "r", "u"))

        async def broken_fetch(repo_url, file_path):
            raise ValueError("Failed to decode file content: bad base64")

        provider._fetch_file_content = broken_fetch
        result = asyncio.run(provider.fetch("weird.bin"))
        assert result.outcome == FETCH_DECODE_FAILED
        assert result.content is None
        assert "decode" in (result.detail or "").lower()

    def test_missing_zip_member_is_fetch_failed(self, tmp_path):
        provider = DiskContentProvider(str(tmp_path))
        result = asyncio.run(provider.fetch("ghost.py"))
        assert result.outcome == FETCH_FETCH_FAILED
        assert result.content is None

    def test_successful_text_fetch_roundtrip(self, tmp_path):
        (tmp_path / "ok.py").write_bytes(b"print('hi')\n")
        provider = DiskContentProvider(str(tmp_path))
        result = asyncio.run(provider.fetch("ok.py", max_chars=100))
        assert result.outcome == FETCH_OK
        assert result.content == "print('hi')\n"

    def test_github_errors_still_propagate(self):
        from app.intelligence.github_client import RateLimitError

        provider = ApiContentProvider(RepositoryURL("o", "r", "u"))

        async def rate_limited(repo_url, file_path):
            raise RateLimitError(403, "rate limit")

        provider._fetch_file_content = rate_limited
        with pytest.raises(RateLimitError):
            asyncio.run(provider.fetch("x.py"))


# =====================================================
# F. LEGACY ADAPTERS CONSUME THE CANONICAL CLASSIFIER
# =====================================================


class TestLegacyAdapters:
    def test_filter_tree_buckets_follow_central_classifier(self):
        from app.services.repository_filter import filter_repository_tree

        tree = [
            {"type": "blob", "path": "main.py", "size": 10},
            {"type": "blob", "path": "package.json", "size": 10},
            {"type": "blob", "path": "logo.png", "size": 10},
            {"type": "blob", "path": "node_modules/x/index.js", "size": 10},
            {"type": "blob", "path": "README.md", "size": 10},
            {"type": "blob", "path": "bundle.min.js", "size": 10},
        ]
        result = filter_repository_tree(tree)

        paths_source = {f["path"] for f in result["source_files"]}
        paths_config = {f["path"] for f in result["config_files"]}
        ignored = {f["path"]: f["reason"] for f in result["ignored_files"]}

        assert paths_source == {"main.py"}
        assert paths_config == {"package.json"}
        assert ignored["logo.png"] == "binary_extension"
        assert ignored["node_modules/x/index.js"] == "ignored_directory"
        assert ignored["README.md"] == "documentation_file"
        assert ignored["bundle.min.js"] == "minified_bundle"
        assert result["total_files"] == len(result["source_files"]) + len(
            result["config_files"]
        )

    def test_analyzer_buckets_follow_central_classifier(self):
        from app.services.repository_analyzer import analyze_repository_tree

        tree = [
            {"type": "blob", "path": "main.py", "size": 10},
            {"type": "blob", "path": "assets/logo.png", "size": 10},
            {"type": "blob", "path": "dist/app.min.js", "size": 10},
            {"type": "blob", "path": "README.md", "size": 10},
            {"type": "tree", "path": "assets"},
        ]
        stats = analyze_repository_tree(tree)
        by_path = {}
        for bucket in ("source_files", "asset_files", "generated_files",
                       "documentation_files", "config_files", "other_files"):
            for item in stats[bucket]:
                by_path[item["path"]] = bucket

        assert by_path["main.py"] == "source_files"
        assert by_path["assets/logo.png"] == "asset_files"
        assert by_path["dist/app.min.js"] == "generated_files"
        assert by_path["README.md"] == "documentation_files"
        assert stats["total_folders"] == 1
        # Language counts are per-file occurrences from the central map.
        assert stats["languages"]["Python"] == 1

    def test_technology_detector_uses_central_language_map(self):
        from app.services.technology_detector import _detect_languages

        percentages = _detect_languages(["a.py", "b.py", "c.js"])
        assert percentages["Python"] == pytest.approx(66.67)
        assert percentages["JavaScript"] == pytest.approx(33.33)

    def test_ingestion_relevance_filters_come_from_classification(self):
        from app.intelligence import ingestion

        assert ingestion.IGNORED_DIRECTORIES is IGNORED_DIRECTORIES
