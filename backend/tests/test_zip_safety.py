"""Security tests: hardened zip extraction (Zip Slip, bombs, symlinks)."""

import io
import os
import zipfile

import pytest

from app.intelligence.ingestion import (
    MAX_MEMBER_BYTES,
    ArchiveSecurityError,
    safe_extract_zip,
)


def _make_zip(members: dict[str, bytes], compress_type=zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compress_type) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _extract(tmp_path, payload: bytes) -> int:
    zip_path = tmp_path / "t.zip"
    zip_path.write_bytes(payload)
    out_dir = tmp_path / "out"
    out_dir.mkdir(exist_ok=True)
    return safe_extract_zip(str(zip_path), str(out_dir))


class TestPathTraversal:
    def test_traversal_entry_rejected(self, tmp_path):
        payload = _make_zip({"../evil.txt": b"pwned"})
        with pytest.raises(ArchiveSecurityError, match="[Uu]nsafe"):
            _extract(tmp_path, payload)

    def test_deep_traversal_rejected(self, tmp_path):
        payload = _make_zip({"a/../../../../../../evil": b"x"})
        with pytest.raises(ArchiveSecurityError):
            _extract(tmp_path, payload)

    def test_absolute_path_rejected(self, tmp_path):
        payload = _make_zip({"/abs/evil.txt": b"x"})
        with pytest.raises(ArchiveSecurityError):
            _extract(tmp_path, payload)

    def test_backslash_escape_rejected(self, tmp_path):
        payload = _make_zip({"..\\..\\evil.txt": b"x"})
        with pytest.raises(ArchiveSecurityError):
            _extract(tmp_path, payload)

    def test_no_file_written_outside_target(self, tmp_path):
        # Even if a crafted name slips past naming checks, nothing may land
        # outside the extraction root.
        canary = tmp_path / "canary.txt"
        canary.write_text("intact")
        with pytest.raises(ArchiveSecurityError):
            _extract(tmp_path, _make_zip({"../canary.txt": b"tampered"}))
        assert canary.read_text() == "intact"
        # No traversal-created file appears at the temp root.
        top_level = os.listdir(tmp_path)
        assert "evil" not in top_level
        assert all(not name.endswith(".txt.bak") for name in top_level)


class TestSymlinksAndEncryption:
    def test_symlink_member_rejected(self, tmp_path):
        buffer = io.BytesIO()
        info = zipfile.ZipInfo("link")
        info.create_system = 3  # unix
        info.external_attr = (0o120777 << 16)  # symlink mode
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(info, "/etc/passwd")
        with pytest.raises(ArchiveSecurityError, match="[Nn]on-regular"):
            _extract(tmp_path, buffer.getvalue())

    def test_encrypted_member_helper(self):
        from types import SimpleNamespace

        from app.intelligence.ingestion import _member_is_encrypted

        assert _member_is_encrypted(SimpleNamespace(flag_bits=0x1)) is True
        assert _member_is_encrypted(SimpleNamespace(flag_bits=0)) is False
        assert _member_is_encrypted(SimpleNamespace()) is False


class TestResourceLimits:
    def test_oversized_member_rejected_by_declared_size(self, tmp_path):
        big = b"A" * (MAX_MEMBER_BYTES + 1)
        payload = _make_zip({"big.bin": big})
        with pytest.raises(ArchiveSecurityError, match="too large"):
            _extract(tmp_path, payload)

    def test_zip_bomb_ratio_rejected(self, tmp_path):
        # Highly repetitive content compresses ~1000x; ratio guard trips.
        bomb_payload = b"\x00" * (5 * 1024 * 1024)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            info = zipfile.ZipInfo("bomb.bin")
            # ZipInfo defaults to STORED — set DEFLATE explicitly so the
            # amplification guard has a meaningful ratio to evaluate.
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, bomb_payload)
        with pytest.raises(ArchiveSecurityError, match="ratio"):
            _extract(tmp_path, buffer.getvalue())

    def test_stored_members_not_ratio_flagged(self, tmp_path):
        # A large STORED (uncompressed) repetitive file is NOT an
        # amplification attack; the per-member size cap governs it instead.
        payload_bytes = b"B" * (1024 * 1024)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("plain.bin", payload_bytes)
        extracted = _extract(tmp_path, buffer.getvalue())
        assert extracted == 1

    def test_entry_count_cap(self, tmp_path, monkeypatch):
        from app.intelligence import ingestion

        monkeypatch.setattr(ingestion, "MAX_ARCHIVE_ENTRIES", 5)
        payload = _make_zip({f"f{i}.txt": b"x" for i in range(10)})
        with pytest.raises(ArchiveSecurityError, match="entries"):
            _extract(tmp_path, payload)


class TestHappyPath:
    def test_normal_archive_extracts(self, tmp_path):
        payload = _make_zip({
            "src/main.py": b"print('hi')",
            "src/util/helper.py": b"x = 1",
            "README.md": b"# demo",
        })
        extracted = _extract(tmp_path, payload)
        assert extracted == 3
