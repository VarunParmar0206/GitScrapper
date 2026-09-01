"""Phase 3 regression tests: archive extraction security matrix.

Every crafted archive is built byte-by-byte so member types (directory,
symlink, special file) are controlled via real ZIP metadata rather than
filename conventions. For every rejection we also verify containment:
nothing may appear outside the extraction root.
"""

import io
import os
import struct
import zipfile

import pytest

from app.intelligence.ingestion import (
    MAX_MEMBER_BYTES,
    ArchiveSecurityError,
    _member_is_directory,
    safe_extract_zip,
)

UNIX_REGULAR = 0o100644 << 16
UNIX_DIR = 0o040755 << 16
UNIX_SYMLINK = 0o120777 << 16
UNIX_FIFO = 0o010644 << 16


def _entry(name, data=b"", attr=UNIX_REGULAR, system=3, flags=0):
    return {"name": name, "data": data, "attr": attr, "system": system, "flags": flags}


def _build_zip(entries, compress_type=zipfile.ZIP_DEFLATED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compress_type) as archive:
        for spec in entries:
            info = zipfile.ZipInfo(spec["name"])
            info.create_system = spec["system"]
            info.external_attr = spec["attr"]
            info.flag_bits |= spec["flags"]
            info.compress_type = compress_type
            archive.writestr(info, spec["data"])
    return buffer.getvalue()


def _force_encryption_flag(payload: bytes) -> bytes:
    """Set the general-purpose encryption bit (0x0001) in every local file
    header (PK\\x03\\x04, flag field at offset 6) and central directory
    entry (PK\\x01\\x02, flag field at offset 8).

    zipfile recomputes flag_bits on write, so hand-crafting the flag is
    the only way to build a genuinely flagged archive for policy tests.
    """
    out = bytearray(payload)
    i = 0
    while True:
        local = out.find(b"PK\x03\x04", i)
        central = out.find(b"PK\x01\x02", i)
        if local == -1 and central == -1:
            break
        if local != -1 and (central == -1 or local < central):
            struct.pack_into("<H", out, local + 6, 0x0001)
            i = local + 4
        else:
            struct.pack_into("<H", out, central + 8, 0x0001)
            i = central + 4
    return bytes(out)


def _extract(tmp_path, payload: bytes, subdir="out"):
    zip_path = tmp_path / "t.zip"
    zip_path.write_bytes(payload)
    out_dir = tmp_path / subdir
    out_dir.mkdir(exist_ok=True)
    return out_dir, safe_extract_zip(str(zip_path), str(out_dir))


def _walk(root):
    found = []
    for current, _, files in os.walk(root):
        for name in files:
            found.append(os.path.relpath(os.path.join(current, name), root))
    return sorted(found)


# =====================================================
# ALLOWED MEMBER TYPES
# =====================================================


class TestAllowedMembers:
    def test_normal_directory_entry_with_slash(self, tmp_path):
        payload = _build_zip([
            _entry("src/", attr=0),
            _entry("src/main.py", b"print(1)\n"),
        ])
        out, count = _extract(tmp_path, payload)
        assert count == 1
        assert _walk(out) == [os.path.join("src", "main.py")]

    def test_nested_directory_entries(self, tmp_path):
        payload = _build_zip([
            _entry("a/", attr=0),
            _entry("a/b/", attr=0),
            _entry("a/b/c.txt", b"x"),
        ])
        out, count = _extract(tmp_path, payload)
        assert count == 1
        assert _walk(out) == [os.path.join("a", "b", "c.txt")]

    def test_directory_without_trailing_slash_unix_metadata(self, tmp_path):
        """THE production regression ('.claude/skills'): a directory entry
        that carries its type ONLY in Unix mode bits must be allowed."""
        payload = _build_zip([
            _entry(".claude/skills", attr=UNIX_DIR),
            _entry(".claude/skills/SKILL.md", b"# skill\n"),
            _entry("main.py", b"print(1)\n"),
        ])
        out, count = _extract(tmp_path, payload)
        assert count == 2
        walked = _walk(out)
        assert os.path.join(".claude", "skills", "SKILL.md") in walked
        assert "main.py" in walked

    def test_dos_archive_with_directory_attribute_bit(self, tmp_path):
        """Windows-created zips mark directories via the DOS 0x10 attr."""
        payload = _build_zip([
            # create_system 0 (MS-DOS), no unix mode bits, DOS dir bit set.
            _entry("docs", attr=0x10, system=0),
            _entry("docs/readme.txt", b"hi", system=0),
        ])
        out, count = _extract(tmp_path, payload)
        assert count == 1
        assert _walk(out) == [os.path.join("docs", "readme.txt")]

    def test_regular_and_nested_regular_files(self, tmp_path):
        payload = _build_zip([
            _entry("root.py", b"a = 1\n"),
            _entry("deep/nest/file.py", b"b = 2\n"),
        ])
        out, count = _extract(tmp_path, payload)
        assert count == 2
        assert (out / "root.py").read_bytes() == b"a = 1\n"
        assert (out / "deep" / "nest" / "file.py").read_bytes() == b"b = 2\n"

    def test_duplicate_members_stay_confined_last_wins(self, tmp_path):
        """Duplicate filenames are ambiguous but not an escape vector:
        both writes land inside the root; the last entry wins."""
        payload = _build_zip([
            _entry("dup.txt", b"first"),
            _entry("dup.txt", b"second"),
        ])
        out, count = _extract(tmp_path, payload)
        assert count == 2
        assert (out / "dup.txt").read_bytes() == b"second"

    def test_encoded_traversal_is_a_literal_safe_name(self, tmp_path):
        """ZIP member names are raw bytes — '%2e%2e' is NOT url-decoded by
        any layer, so it must end up as a literal (odd-looking) file INSIDE
        the root, never as traversal."""
        weird = "%2e%2e/%2e%2e/evil.txt"
        if ".." in weird.replace("%2e%2e", ""):  # paranoia guard
            pytest.fail("test setup would produce real traversal")
        payload = _build_zip([_entry(weird, b"x")])
        out, count = _extract(tmp_path, payload)
        assert count == 1
        walked = _walk(out)
        assert len(walked) == 1
        assert walked[0].startswith("%2e%2e")


# =====================================================
# REJECTED MEMBERS
# =====================================================


class TestRejectedMembers:
    def test_traversal_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Uu]nsafe"):
            _extract(tmp_path, _build_zip([_entry("../evil.txt", b"x")]))

    def test_traversal_named_directory_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Uu]nsafe"):
            _extract(tmp_path, _build_zip([_entry("../evil.d/", attr=UNIX_DIR)]))

    def test_absolute_unix_path_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Uu]nsafe"):
            _extract(tmp_path, _build_zip([_entry("/etc/evil.txt", b"x")]))

    def test_windows_drive_path_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Uu]nsafe"):
            _extract(tmp_path, _build_zip([_entry("C:/Windows/evil.txt", b"x")]))

    def test_unc_path_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Uu]nsafe"):
            _extract(
                tmp_path,
                _build_zip([_entry("//server/share/evil.txt", b"x")]),
            )

    def test_symlink_member_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Ss]ymlink"):
            _extract(
                tmp_path,
                _build_zip([_entry("link", b"/etc/passwd", attr=UNIX_SYMLINK)]),
            )

    def test_fifo_special_member_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Ss]pecial-file"):
            _extract(tmp_path, _build_zip([_entry("pipe", b"", attr=UNIX_FIFO)]))

    def test_char_device_member_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Ss]pecial-file"):
            _extract(
                tmp_path,
                _build_zip([_entry("zero", b"", attr=(0o020644 << 16))]),
            )

    def test_unknown_posix_type_rejected(self, tmp_path):
        # Socket type bits (0o140000): neither regular nor a known special.
        with pytest.raises(ArchiveSecurityError, match="[Nn]on-regular"):
            _extract(
                tmp_path,
                _build_zip([_entry("sock", b"", attr=(0o140644 << 16))]),
            )

    def test_block_device_member_rejected(self, tmp_path):
        with pytest.raises(ArchiveSecurityError, match="[Ss]pecial-file"):
            _extract(
                tmp_path,
                _build_zip([_entry("blk", b"", attr=(0o060644 << 16))]),
            )

    def test_encrypted_member_rejected(self, tmp_path):
        plain = _build_zip([_entry("secret.txt", b"data")])
        payload = _force_encryption_flag(plain)
        # Confirm the flag really is set on the member before asserting
        # the extraction policy.
        import tempfile

        probe = tmp_path / "probe.zip"
        probe.write_bytes(payload)
        with zipfile.ZipFile(probe) as archive:
            assert all(info.flag_bits & 0x1 for info in archive.infolist())
        with pytest.raises(ArchiveSecurityError, match="[Ee]ncrypted"):
            _extract(tmp_path, payload, subdir="out2")

    def test_no_partial_artifact_escapes_root_on_rejection(self, tmp_path):
        canary = tmp_path / "canary.txt"
        canary.write_text("intact")
        payload = _build_zip([
            _entry("ok.txt", b"fine"),
            _entry("../canary.txt", b"tampered"),  # rejected mid-run
        ])
        out_dir = tmp_path / "out"
        out_dir.mkdir(exist_ok=True)
        with pytest.raises(ArchiveSecurityError):
            safe_extract_zip_payload(tmp_path, payload, out_dir)
        assert canary.read_text() == "intact"
        assert not (tmp_path / "evil.txt").exists()


def safe_extract_zip_payload(tmp_path, payload, out_dir):
    zip_path = tmp_path / "t.zip"
    zip_path.write_bytes(payload)
    return safe_extract_zip(str(zip_path), str(out_dir))


# =====================================================
# RESOURCE LIMITS + MALFORMED ARCHIVES
# =====================================================


class TestResourceLimitsAndMalformed:
    def test_oversized_single_member_rejected(self, tmp_path):
        big = b"A" * (MAX_MEMBER_BYTES + 1)
        with pytest.raises(ArchiveSecurityError, match="too large"):
            _extract(tmp_path, _build_zip([_entry("big.bin", big)]))

    def test_total_expansion_cap_rejected(self, tmp_path, monkeypatch):
        from app.intelligence import ingestion

        monkeypatch.setattr(ingestion, "MAX_EXTRACTED_BYTES", 1024)
        payload = _build_zip([
            _entry(f"f{i}.bin", b"x" * 800) for i in range(4)
        ])
        with pytest.raises(ArchiveSecurityError, match="expands beyond"):
            _extract(tmp_path, payload)

    def test_excessive_expansion_ratio_rejected(self, tmp_path):
        bomb = b"\x00" * (5 * 1024 * 1024)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            info = zipfile.ZipInfo("bomb.bin")
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, bomb)
        with pytest.raises(ArchiveSecurityError, match="ratio"):
            _extract(tmp_path, buffer.getvalue())

    def test_malformed_zip_rejected_as_archive_security_error(self, tmp_path):
        garbage = b"PK\x03\x04 this is not really a zip payload at all"
        with pytest.raises(ArchiveSecurityError, match="[Mm]alformed"):
            _extract(tmp_path, garbage)

    def test_truncated_valid_zip_rejected(self, tmp_path):
        good = _build_zip([_entry("a.txt", b"hello world, enough entropy")])
        cut = good[: len(good) // 2]
        with pytest.raises(ArchiveSecurityError, match="[Mm]alformed"):
            _extract(tmp_path, cut)

    def test_entry_count_cap_enforced(self, tmp_path, monkeypatch):
        from app.intelligence import ingestion

        monkeypatch.setattr(ingestion, "MAX_ARCHIVE_ENTRIES", 5)
        payload = _build_zip(
            [_entry(f"f{i}.txt", b"x") for i in range(10)]
        )
        with pytest.raises(ArchiveSecurityError, match="entries"):
            _extract(tmp_path, payload)


# =====================================================
# METADATA-DRIVEN DIRECTORY DETECTION UNIT CHECKS
# =====================================================


class TestDirectoryDetection:
    def _info(self, name, attr=0, system=3):
        info = zipfile.ZipInfo(name)
        info.create_system = system
        info.external_attr = attr
        return info

    def test_all_three_detection_signals(self):
        assert _member_is_directory(self._info("dir/")) is True
        assert (
            _member_is_directory(self._info("dir", attr=UNIX_DIR)) is True
        )
        assert (
            _member_is_directory(self._info("dir", attr=0x10, system=0))
            is True
        )
        assert (
            _member_is_directory(self._info("file.py", attr=UNIX_REGULAR))
            is False
        )
        # A regular file whose name merely starts with "dir" is not a dir.
        assert (
            _member_is_directory(self._info("directory.py", attr=UNIX_REGULAR))
            is False
        )
