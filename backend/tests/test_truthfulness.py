"""Truthfulness regression tests: index identity, failure-safe replacement,
platform detection, and analysis identity semantics."""

from app.config.settings import (
    ANALYSIS_PIPELINE_VERSION,
    ANALYSIS_SCHEMA_VERSION,
    INDEX_SCHEMA_VERSION,
)
from app.intelligence.indexer import partition_replaceable_paths
from app.services.cache_manager import compute_aggregate_hash
from app.services.technology_detector import detect_technologies


class TestFailureSafeReplacement:
    def test_only_valid_parses_authorize_child_replacement(self):
        outcomes = {
            "changed_ok.py": "parsed",
            "empty_file.py": "empty",
            "broken.py": "parse_failed",
            "unreachable.py": "fetch_failed",
            "asset.png": "skipped_binary",
        }
        processed = frozenset(outcomes)
        replaceable = set(partition_replaceable_paths(outcomes, processed))
        # Valid replacements + genuinely empty files may replace children.
        assert "changed_ok.py" in replaceable
        assert "empty_file.py" in replaceable
        # Failures/skips must RETAIN their previous valid artifacts.
        assert "broken.py" not in replaceable
        assert "unreachable.py" not in replaceable
        assert "asset.png" not in replaceable

    def test_unchanged_files_never_lose_children(self):
        """Regression: an incremental run seeds unchanged files with a
        'parsed' outcome but never re-creates their artifacts. Deleting
        their children emptied the index (0 chunks / 0 symbols) while
        coverage still reported 100%."""
        outcomes = {
            "unchanged_a.py": "parsed",   # seeded from stored parse_status
            "unchanged_b.js": "parsed",   # seeded from stored parse_status
            "changed_ok.py": "parsed",    # genuinely re-parsed this run
        }
        processed = frozenset({"changed_ok.py"})
        replaceable = set(partition_replaceable_paths(outcomes, processed))
        assert replaceable == {"changed_ok.py"}

    def test_empty_ledger_replaces_nothing(self):
        assert partition_replaceable_paths({}, frozenset()) == []

    def test_processed_path_with_invalid_outcome_replaces_nothing(self):
        outcomes = {"broken.py": "parse_failed"}
        processed = frozenset({"broken.py"})
        assert partition_replaceable_paths(outcomes, processed) == []

    def test_unprocessed_valid_outcome_replaces_nothing(self):
        # Outcome ledger says parsed, but the file was not processed this
        # run — its children were not re-created, so they must survive.
        outcomes = {"seeded_ok.py": "parsed"}
        assert partition_replaceable_paths(outcomes, frozenset()) == []


class TestAnalysisIdentity:
    def _identity(self, tree_sha, pipeline=ANALYSIS_PIPELINE_VERSION,
                  schema=ANALYSIS_SCHEMA_VERSION, model="m", github_id=1):
        return compute_aggregate_hash(
            [str(github_id), tree_sha, pipeline, schema, model]
        )

    def test_same_inputs_stable(self):
        a = self._identity("tree-abc")
        b = self._identity("tree-abc")
        assert a == b

    def test_new_revision_invalidates(self):
        assert self._identity("tree-a") != self._identity("tree-b")

    def test_pipeline_change_invalidates(self):
        old = self._identity("tree-a", pipeline="intelligence-v2")
        new = self._identity("tree-a", pipeline=ANALYSIS_PIPELINE_VERSION)
        assert old != new

    def test_schema_change_invalidates(self):
        assert self._identity("t", schema="1") != self._identity("t", schema="2")

    def test_model_change_invalidates(self):
        assert self._identity("t", model="a") != self._identity("t", model="b")


class TestIndexSchemaVersioning:
    def test_versions_are_nonempty_strings(self):
        assert isinstance(INDEX_SCHEMA_VERSION, str) and INDEX_SCHEMA_VERSION
        assert isinstance(ANALYSIS_SCHEMA_VERSION, str) and ANALYSIS_SCHEMA_VERSION


def _tree(paths):
    return [{"type": "blob", "path": p, "size": 10} for p in paths]


class TestClientSidePlatformDetection:
    def test_wasm_detected_from_paths(self):
        result = detect_technologies(_tree(["engines/stockfish.wasm"]), {})
        names = {t["name"] for t in result["runtime_platforms"]}
        assert "WebAssembly" in names
        wasm = next(t for t in result["runtime_platforms"] if t["name"] == "WebAssembly")
        assert any("stockfish.wasm" in ev for ev in wasm["evidence"])

    def test_engine_detected_from_path_evidence(self):
        result = detect_technologies(
            _tree(["js/stockfish.js", "js/engine.js"]),
            {},
            platform_hints={"paths": ["js/stockfish.js"], "content_sample": ""},
        )
        names = {t["name"] for t in result["runtime_platforms"]}
        assert "Stockfish" in names

    def test_worker_detected_from_source_content(self):
        result = detect_technologies(
            _tree(["src/main.js"]),
            {},
            platform_hints={
                "paths": ["src/main.js"],
                "content_sample": "const w = new Worker('engine.worker.js');",
            },
        )
        names = {t["name"] for t in result["runtime_platforms"]}
        assert "Web Workers" in names

    def test_extension_manifest_plus_wasm_full_picture(self):
        manifest = '{"manifest_version": 3, "background": {"service_worker": "sw.js"}}'
        result = detect_technologies(
            _tree(["manifest.json", "content.js", "engine.wasm"]),
            {"manifest.json": manifest},
            platform_hints={"paths": ["engine.wasm"], "content_sample": ""},
        )
        assert result["architecture_type"] == "browser_extension"
        names = {t["name"] for t in result["runtime_platforms"]}
        assert "WebAssembly" in names
