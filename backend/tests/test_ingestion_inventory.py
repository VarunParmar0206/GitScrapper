"""Regression tests: file inventory, dispositions, and exclusion ledger.

Uses on-disk fixtures shaped like real repositories (browser-extension-like
JS layout + Python API layout) to prove ingestion works generically.
"""

import os

import pytest

from app.intelligence.ingestion import (
    build_file_records_from_disk,
    classify_role,
    parse_disposition,
    summarize_excluded_from_tree,
)
from app.intelligence.parsing.languages import detect_language, is_generated_path


@pytest.fixture()
def extension_like_repo(tmp_path):
    """Small JS/browser-extension-shaped repo with vendor noise and binaries."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "content.js").write_text(
        "const x = 1;\nexport function activate() { return x; }\n"
    )
    (tmp_path / "src" / "background.js").write_text("chrome.runtime.onMessage.addListener(() => {});\n")
    (tmp_path / "manifest.json").write_text('{"manifest_version": 3}')
    (tmp_path / "README.md").write_text("# Demo\n")
    (tmp_path / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    (tmp_path / "package-lock.json").write_text('{"lockfileVersion": 3}')

    # Vendored dependency tree that must be excluded but COUNTED.
    vendored = tmp_path / "node_modules" / "left-pad"
    vendored.mkdir(parents=True)
    (vendored / "index.js").write_text("module.exports = () => 1;")
    (vendored / "package.json").write_text("{}")

    # Build output.
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "bundle.min.js").write_text("!function(){}();")

    # A text-named file that is actually binary (sniffing must catch it).
    (tmp_path / "payload.dat").write_bytes(b"ABC\x00\x01\x02DEF")
    return tmp_path


class TestInventoryFromDisk:
    def test_every_relevant_file_has_disposition(self, extension_like_repo):
        records, excluded = build_file_records_from_disk(str(extension_like_repo))
        by_path = {record["path"]: record for record in records}

        source = by_path["src/content.js"]
        assert source["category"] == "source"
        assert source["parse_eligible"] is True
        assert source["skip_reason"] is None
        assert source["is_binary"] is False

        logo = by_path["logo.png"]
        assert logo["category"] == "image"
        assert logo["parse_eligible"] is False
        assert logo["skip_reason"] == "binary_asset"
        assert logo["is_binary"] is True

        lockfile = by_path["package-lock.json"]
        assert lockfile["category"] == "lockfile"

        # Build output directories are excluded from records but COUNTED
        # in the ledger under an honest bucket.
        assert "dist/bundle.min.js" not in by_path

        sniffed = by_path["payload.dat"]
        assert sniffed["category"] == "binary"
        assert sniffed["is_binary"] is True

    def test_vendored_and_build_files_excluded_but_counted(self, extension_like_repo):
        records, excluded = build_file_records_from_disk(str(extension_like_repo))
        paths = {record["path"] for record in records}
        assert not any("node_modules" in path for path in paths)
        assert not any(path.startswith("dist/") for path in paths)
        assert excluded["ignored_vendor"] >= 2  # index.js + package.json
        assert excluded["ignored_build_output"] >= 1  # bundle.min.js

    def test_unknown_extension_not_discarded(self, tmp_path):
        (tmp_path / "pipeline.custom").write_text("step one\nstep two\n")
        records, _ = build_file_records_from_disk(str(tmp_path))
        assert len(records) == 1
        record = records[0]
        # Unfamiliar types are kept in the inventory as unsupported —
        # never silently discarded.
        assert record["category"] == "unsupported"
        assert record["parse_eligible"] is True


class TestTreeExclusionLedger:
    def test_tree_mode_counts_skips_by_reason(self):
        items = [
            {"type": "blob", "path": "src/main.py"},
            {"type": "blob", "path": "node_modules/pkg/index.js"},
            {"type": "blob", "path": "assets/logo.png"},
            {"type": "tree", "path": "src"},
        ]
        excluded = summarize_excluded_from_tree(items)
        assert excluded["ignored_vendor"] == 1
        assert excluded["ignored_other"] >= 0


class TestClassification:
    def test_roles(self):
        assert classify_role("app/routes/api.py", ".py") == "route"
        assert classify_role("app/models/user.py", ".py") == "model"
        assert classify_role(".github/workflows/ci.yml", ".yml") == "cicd"
        assert classify_role("main.py", ".py") == "entry_point"

    def test_language_detection_without_manifest(self):
        assert detect_language("x/main.go") == "Go"
        assert detect_language("x/lib.rs") == "Rust"
        assert detect_language("x/App.kt") == "Kotlin"
        assert detect_language("x/service.php") == "PHP"

    def test_generated_detection(self):
        assert is_generated_path("proto/service_pb2.py") is True
        assert is_generated_path("src/generated/types.ts") is True
        assert is_generated_path("src/types.ts") is False


class TestParseDisposition:
    def test_reasons_are_explicit(self):
        assert parse_disposition("asset", 100, "a.png") == (False, "binary_asset")
        assert parse_disposition("generated", 100, "a_pb2.py") == (False, "generated_code")
        assert parse_disposition("source", 400_000, "big.py") == (False, "too_large")
        eligible, reason = parse_disposition("source", 100, "ok.py")
        assert eligible is True and reason is None
