"""Repository ingestion.

Turns a GitHub URL into a normalized, filtered file inventory plus a
content provider, choosing between two strategies:

- API tree mode (default): Git Trees API gives path/size/blob-sha for the
  whole repo in one call; file content is fetched per file on demand.
- Zipball mode (large repos): when the repository is big or the tree API
  response was truncated, download the branch archive once and read
  content from disk. This avoids thousands of rate-limited API calls.

Every file gets: path, language, category, role, size, and (when
available) the GitHub blob sha used for zero-cost change detection.
"""

import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.intelligence.github_client import gh_download_to_file, gh_get_json
from app.intelligence.parsing.languages import (
    DOCUMENTATION_EXTENSIONS,
    detect_language,
    get_extension,
    get_filename,
    is_generated_path,
    is_test_path,
)
from app.services.repository_filter import (
    IGNORED_DIRECTORIES,
    IGNORED_EXTENSIONS,
    IGNORED_FILES,
)

# Repos larger than this (KB) are ingested via zipball.
TARBALL_SIZE_THRESHOLD_KB = 50 * 1024

# More than this many candidate files -> zipball (avoids per-file API calls).
TARBALL_FILE_COUNT_THRESHOLD = 1200

# Files larger than this are never parsed/summarized (generated or vendored).
MAX_PARSE_FILE_BYTES = 300_000

MINIFIED_MARKER = re.compile(r"\.(min|mjs\.min)\.[cm]?js$")

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".tif", ".tiff",
    ".avif", ".heic", ".svgz",
    ".pdf", ".zip", ".gz", ".bz2", ".xz", ".7z", ".rar", ".jar", ".war",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".lib", ".obj",
    ".wasm", ".pyc", ".pyo", ".class", ".apk", ".ipa", ".deb", ".rpm",
    ".mp3", ".mp4", ".mov", ".avi", ".mkv", ".wav", ".ogg", ".flac", ".webm",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".db", ".sqlite", ".sqlite3", ".psd", ".ai", ".sketch", ".blend",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".DS_Store",
}

LOCKFILE_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json",
    "poetry.lock", "Pipfile.lock", "cargo.lock", "composer.lock",
    "gemfile.lock", "packages.lock.json", "go.sum",
}

# Filtered directories split by WHY they are excluded, so the inventory
# ledger can report honest reasons instead of one opaque bucket.
VENDOR_DIRECTORY_NAMES = {
    "node_modules", "vendor", "bower_components", "packages",
    "third_party", "thirdparty", ".venv", "venv", "env",
}
BUILD_DIRECTORY_NAMES = {"dist", "build", "out", "target", ".next", ".nuxt",
                         "__pycache__", ".tox", ".mypy_cache", ".pytest_cache"}


def _exclusion_bucket_for(path_parts: list[str]) -> str:
    if any(part in VENDOR_DIRECTORY_NAMES for part in path_parts):
        return "ignored_vendor"
    if any(part in BUILD_DIRECTORY_NAMES for part in path_parts):
        return "ignored_build_output"
    return "ignored_other"


def new_exclusion_ledger() -> dict[str, int]:
    return {
        "ignored_vendor": 0,
        "ignored_build_output": 0,
        "ignored_generated": 0,
        "ignored_other": 0,
    }


def is_binary_path(path: str) -> bool:
    return get_extension(path) in BINARY_EXTENSIONS


def is_lockfile(path: str) -> bool:
    return get_filename(path).lower() in LOCKFILE_NAMES


def sniff_is_binary(raw: bytes) -> bool:
    """Null-byte sniffing for content whose extension alone is ambiguous."""
    if not raw:
        return False
    return b"\x00" in raw[:8192]


class RepositoryURL:
    def __init__(self, owner: str, repo: str, url: str):
        self.owner = owner
        self.repo = repo
        self.url = url

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"


_GITHUB_HOSTS = {"github.com", "www.github.com"}
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


def parse_repo_url(repo_url: str) -> RepositoryURL:
    """Strictly parse a GitHub repository identifier.

    Accepted forms:
      - https://github.com/OWNER/REPO
      - https://github.com/OWNER/REPO.git
      - OWNER/REPO

    Query strings and fragments are discarded. Everything else — other
    hosts (https://evil.com/o/r), extra path segments (/tree/main/...,
    /issues/1), traversal, malformed names — is rejected. Uses a real URL
    parser, not prefix stripping.
    """
    raw = (repo_url or "").strip()
    if not raw or len(raw) > 500:
        raise ValueError("Invalid GitHub repository URL.")

    # Reject obvious traversal before parsing.
    if ".." in raw or "\\" in raw or "\x00" in raw:
        raise ValueError("Invalid GitHub repository URL.")

    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError(
                "Unsupported URL scheme. Use https://github.com/OWNER/REPO."
            )
        host = (parsed.hostname or "").lower()
        if host not in _GITHUB_HOSTS:
            raise ValueError("Only github.com repository URLs are supported.")
        segments = [part for part in parsed.path.split("/") if part]
    else:
        # Bare form: "OWNER/REPO" or "github.com/OWNER/REPO". Never treat
        # the first segment as a network host unless it literally is one.
        segments = [part for part in raw.split("/") if part]
        if segments and segments[0].lower() in _GITHUB_HOSTS:
            segments = segments[1:]

    if len(segments) != 2:
        raise ValueError(
            "Invalid GitHub repository URL. Expected exactly "
            "https://github.com/OWNER/REPO"
        )

    owner, repo = segments
    return _validated(owner, repo, raw)


def _validated(owner: str, repo: str, original_url: str) -> RepositoryURL:
    if repo.endswith(".git"):
        repo = repo[: -len(".git")]
    if (
        not _NAME_RE.match(owner)
        or not _NAME_RE.match(repo)
        or owner.startswith((".", "-"))
        or repo.startswith(".")
        or "." in owner
    ):
        raise ValueError("Invalid GitHub owner or repository name.")
    return RepositoryURL(owner=owner, repo=repo, url=original_url)


# =====================================================
# CONTENT PROVIDERS
# =====================================================

class ApiContentProvider:
    """Fetches file content through the GitHub Contents/Blob API."""

    def __init__(self, repo: RepositoryURL, max_concurrency: int = 6):
        from app.services.repository_service import fetch_file_content

        self._fetch_file_content = fetch_file_content
        self.repo = repo
        self._semaphore = None
        self._max_concurrency = max_concurrency
        self.mode = "api"

    def _get_semaphore(self):
        import asyncio

        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self._max_concurrency)
        return self._semaphore

    async def get_content(self, path: str, max_chars: int | None = None) -> str | None:
        """Fetch one file's text content.

        Error contract (deliberately NOT a blanket except):
          - GitHubError subclasses propagate so the indexer can classify
            the outcome precisely (rate_limited / not_found / server...).
          - A genuinely empty file returns "".
          - Any other exception also propagates — silent None values are
            what previously turned real failures into invisible ones.
        """
        import asyncio

        async with self._get_semaphore():
            data = await self._fetch_file_content(
                repo_url=f"{self.repo.owner}/{self.repo.repo}",
                file_path=path,
            )
            content = data.get("content") or ""
            if not content.strip():
                return ""
            if max_chars and len(content) > max_chars:
                content = content[:max_chars]
            return content

    async def cleanup(self) -> None:
        return None


class DiskContentProvider:
    """Reads file content from an extracted repository archive."""

    def __init__(self, root_dir: str, cleanup_on_close: bool = True):
        self.root_dir = root_dir
        self.cleanup_on_close = cleanup_on_close
        self.mode = "zipball"

    def _resolve(self, path: str) -> str | None:
        candidate = os.path.join(self.root_dir, *path.replace("\\", "/").split("/"))
        if os.path.isfile(candidate):
            return candidate
        return None

    async def get_content(self, path: str, max_chars: int | None = None) -> str | None:
        resolved = self._resolve(path)
        if not resolved:
            return None
        try:
            with open(resolved, "rb") as handle:
                raw = handle.read(max_chars * 4 if max_chars else MAX_PARSE_FILE_BYTES * 4)
            text = raw.decode("utf-8", errors="replace")
        except OSError:
            return None
        if not text.strip():
            return None
        if max_chars and len(text) > max_chars:
            text = text[:max_chars]
        return text

    async def cleanup(self) -> None:
        if self.cleanup_on_close and self.root_dir and os.path.isdir(self.root_dir):
            shutil.rmtree(self.root_dir, ignore_errors=True)


# =====================================================
# METADATA + TREE
# =====================================================

async def fetch_repository_metadata(repo: RepositoryURL) -> dict[str, Any]:
    return await gh_get_json(
        f"https://api.github.com/repos/{repo.owner}/{repo.repo}"
    )


async def fetch_repository_tree(repo: RepositoryURL) -> dict[str, Any]:
    """Returns {repository, tree_sha, items, truncated}."""
    metadata = await fetch_repository_metadata(repo)
    default_branch = metadata.get("default_branch") or "main"

    tree_data = await gh_get_json(
        f"https://api.github.com/repos/{repo.owner}/{repo.repo}"
        f"/git/trees/{default_branch}?recursive=1"
    )

    items = tree_data.get("tree", [])
    return {
        "repository": metadata,
        "tree_sha": tree_data.get("sha"),
        "items": items,
        "truncated": bool(tree_data.get("truncated")),
    }


def decide_ingestion_strategy(
    metadata: dict[str, Any],
    tree_items: list[dict],
    truncated: bool,
) -> str:
    """Choose 'api' or 'zipball' before doing any heavy work."""
    size_kb = int(metadata.get("size") or 0)
    if truncated or size_kb > TARBALL_SIZE_THRESHOLD_KB:
        return "zipball"

    candidate_count = 0
    for item in tree_items:
        if item.get("type") != "blob":
            continue
        path = item.get("path", "")
        if _is_relevant_candidate(path):
            candidate_count += 1
            if candidate_count > TARBALL_FILE_COUNT_THRESHOLD:
                return "zipball"
    return "api"


def _is_relevant_candidate(path: str) -> bool:
    """Inventory relevance filter.

    Vendor/dependency directories and junk filenames are excluded, but
    binary/asset extensions are KEPT: they become first-class inventory
    records (category=asset, skip_reason=binary_asset) so coverage can
    account for them instead of pretending they do not exist.
    """
    parts = path.replace("\\", "/").split("/")
    if any(part in IGNORED_DIRECTORIES for part in parts):
        return False
    filename = parts[-1].lower()
    if filename in IGNORED_FILES and not is_lockfile(path):
        # Lockfiles are junk to parse but valuable dependency evidence —
        # keep them in the inventory.
        return False
    extension = get_extension(path)
    if extension and extension not in BINARY_EXTENSIONS and extension in IGNORED_EXTENSIONS:
        return False
    return True


# =====================================================
# ZIPBALL INGESTION (hardened extraction)
# =====================================================

# Archive resource limits — a malicious/absurd repository must never
# exhaust disk or memory during ingestion.
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024        # 2 GiB compressed
MAX_EXTRACTED_BYTES = 4 * 1024 * 1024 * 1024      # 4 GiB decompressed
MAX_ARCHIVE_ENTRIES = 100_000
MAX_MEMBER_BYTES = 50 * 1024 * 1024               # per-file cap
MIN_COMPRESSION_RATIO = 200                       # > this = zip bomb suspect


class ArchiveSecurityError(ValueError):
    """Raised when an archive fails safety validation."""


def _safe_member_name(name: str) -> bool:
    """Reject absolute paths, traversal, and backslashes outright."""
    if not name or "\\" in name:
        return False
    if name.startswith("/") or ":" in name.split("/")[0]:
        return False
    parts = [part for part in name.split("/")]
    return all(part not in {"", ".", ".."} for part in parts)


def _member_is_encrypted(info) -> bool:
    return bool(getattr(info, "flag_bits", 0) & 0x1)


def safe_extract_zip(zip_path: str, extract_dir: str) -> int:
    """Extract an archive with traversal/symlink/bomb protections.

    Check order matters: cheap metadata gates first, expansion-ratio
    analysis last (meaningless for STORED members). Raises
    ArchiveSecurityError on any violation.
    """
    total_bytes = 0
    extracted_files = 0

    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise ArchiveSecurityError(
                f"Archive contains {len(infos)} entries "
                f"(limit {MAX_ARCHIVE_ENTRIES})."
            )

        real_root = os.path.realpath(extract_dir)

        for info in infos:
            if info.is_dir():
                continue

            # 1. Name safety (traversal / absolute / backslash).
            if not _safe_member_name(info.filename):
                raise ArchiveSecurityError(
                    f"Unsafe archive member path: {info.filename!r}"
                )

            # 2. Symlinks and special members must never materialize.
            mode = (info.external_attr >> 16) & 0o170000
            if mode != 0 and mode != 0o100000:
                raise ArchiveSecurityError(
                    f"Non-regular-file member rejected: {info.filename!r}"
                )
            if _member_is_encrypted(info):
                raise ArchiveSecurityError(
                    f"Encrypted member rejected: {info.filename!r}"
                )

            # 3. Declared per-member size cap (authoritative metadata).
            if info.file_size > MAX_MEMBER_BYTES:
                raise ArchiveSecurityError(
                    f"Archive member too large: {info.filename!r} "
                    f"({info.file_size} bytes)."
                )

            total_bytes += info.file_size
            if total_bytes > MAX_EXTRACTED_BYTES:
                raise ArchiveSecurityError(
                    "Archive expands beyond the maximum allowed size."
                )

            # 4. Path-containment double-check against the real root.
            target = os.path.join(extract_dir, *info.filename.split("/"))
            final_target = os.path.realpath(target)
            if os.path.commonpath([final_target, real_root]) != real_root:
                raise ArchiveSecurityError(
                    f"Member escapes extraction directory: {info.filename!r}"
                )

            # 5. Compression-amplification guard (only meaningful when
            # actually compressed — STORED members have ratio 1 by design).
            if (
                info.compress_size
                and info.compress_type != zipfile.ZIP_STORED
            ):
                ratio = info.file_size / max(1, info.compress_size)
                if ratio > MIN_COMPRESSION_RATIO:
                    raise ArchiveSecurityError(
                        f"Suspicious compression ratio ({ratio:.0f}x) for "
                        f"{info.filename!r}."
                    )

            os.makedirs(os.path.dirname(final_target), exist_ok=True)
            with (
                archive.open(info) as source,
                open(final_target, "wb") as target_handle,
            ):
                copied = 0
                while chunk := source.read(1024 * 256):
                    copied += len(chunk)
                    if copied > MAX_MEMBER_BYTES:
                        raise ArchiveSecurityError(
                            f"Member exceeded declared size: {info.filename!r}"
                        )
                    target_handle.write(chunk)
            extracted_files += 1

    return extracted_files


async def download_repository_zipball(repo: RepositoryURL, branch: str) -> str:
    """Download and safely extract the branch archive. Returns the dir."""
    extract_dir = tempfile.mkdtemp(prefix="gitscrapper_repo_")
    zip_path = extract_dir + ".zip"
    try:
        written = await gh_download_to_file(
            f"https://api.github.com/repos/{repo.owner}/{repo.repo}"
            f"/zipball/{branch}",
            zip_path,
        )
        if written > MAX_ARCHIVE_BYTES:
            raise ArchiveSecurityError(
                f"Repository archive too large ({written} bytes)."
            )
        safe_extract_zip(zip_path, extract_dir)
        _strip_root_folder(extract_dir)
        return extract_dir
    except Exception:
        shutil.rmtree(extract_dir, ignore_errors=True)
        if os.path.isfile(zip_path):
            os.remove(zip_path)
        raise
    finally:
        if os.path.isfile(zip_path):
            os.remove(zip_path)

def _strip_root_folder(extract_dir: str) -> None:
    """GitHub archives extract into a single 'repo-branch' folder; flatten it."""
    entries = [e for e in os.listdir(extract_dir) if not e.startswith(".")]
    if len(entries) == 1:
        single = os.path.join(extract_dir, entries[0])
        if os.path.isdir(single):
            inner = extract_dir + "__inner"
            os.rename(single, inner)
            for entry in os.listdir(inner):
                os.rename(
                    os.path.join(inner, entry),
                    os.path.join(extract_dir, entry),
                )
            os.rmdir(inner)


# =====================================================
# NORMALIZED FILE RECORDS
# =====================================================

ENTRY_POINT_FILENAMES = {
    "main.py", "app.py", "manage.py", "wsgi.py", "asgi.py", "server.py",
    "run.py", "__main__.py", "cli.py",
    "index.js", "index.ts", "index.jsx", "index.tsx",
    "app.js", "app.ts", "app.jsx", "app.tsx",
    "server.js", "server.ts", "main.js", "main.ts", "main.jsx", "main.tsx",
    "main.go", "main.rs", "program.cs",
}

ROLE_DIR_HINTS = [
    ("route", {"routes", "routers", "api", "apis", "endpoints", "urls", "views"}),
    ("controller", {"controllers", "handlers", "resources"}),
    ("service", {"services", "usecases", "use_cases", "domain", "business", "core"}),
    ("model", {"models", "entities", "schemas", "repositories", "dao", "store"}),
    ("middleware", {"middleware", "middlewares", "guards", "interceptors", "filters"}),
    ("component", {"components", "ui", "widgets", "pages", "views", "screens", "layouts"}),
    ("config", {"config", "configuration", "settings", "conf"}),
    ("util", {"utils", "helpers", "lib", "common", "shared"}),
]

CONFIG_FILENAME_MARKERS = (
    "package.json", "requirements.txt", "pyproject.toml", "setup.py",
    "setup.cfg", "pipfile", "poetry.lock", "go.mod", "pom.xml",
    "build.gradle", "build.gradle.kts", "cargo.toml", "composer.json",
    "gemfile", "dockerfile", ".dockerignore",
    "docker-compose.yml", "docker-compose.yaml",
    "makefile", "cmakelists.txt",
    "tsconfig.json", "jsconfig.json", "babel.config.js", "webpack.config.js",
    "vite.config.js", "vite.config.ts", "next.config.js", "next.config.mjs",
    "nuxt.config.ts", "tailwind.config.js", "tailwind.config.ts",
    "postcss.config.js", "eslint.config.js", ".eslintrc", ".prettierrc",
    ".env.example", ".gitignore", ".gitattributes", ".editorconfig",
    "readme.md", "contributing.md", "architecture.md", "license",
)

CI_CD_MARKERS = (
    ".github/workflows/", ".gitlab-ci.yml", "jenkinsfile", ".circleci/",
    ".travis.yml", "bitbucket-pipelines.yml", "azure-pipelines.yml",
)


def classify_role(path: str, extension: str) -> str:
    normalized = path.replace("\\", "/").lower()
    filename = get_filename(path).lower()

    if normalized.startswith(".github/workflows/") or any(
        marker in normalized for marker in CI_CD_MARKERS
    ):
        return "cicd"

    if filename in CONFIG_FILENAME_MARKERS or filename.startswith(".env"):
        return "config"

    if extension in DOCUMENTATION_EXTENSIONS or filename in {
        "changelog", "authors", "contributors"
    }:
        return "documentation"

    parts = normalized.split("/")[:-1]
    part_set = set(parts)
    for role, hints in ROLE_DIR_HINTS:
        if part_set & hints:
            return role

    if filename in ENTRY_POINT_FILENAMES:
        return "entry_point"

    return "source"


def build_file_records_from_tree(items: list[dict]) -> list[dict]:
    """Normalized inventory from Git Trees API items."""
    records: list[dict] = []
    for item in items:
        if item.get("type") != "blob":
            continue
        path = item.get("path", "")
        if not path or not _is_relevant_candidate(path):
            continue

        size = int(item.get("size") or 0)
        extension = get_extension(path)
        language = detect_language(path)
        category = _category(path, extension, language)
        parse_eligible, skip_reason = parse_disposition(category, size, path)

        records.append(
            {
                "path": path,
                "filename": get_filename(path),
                "extension": extension,
                "language": language,
                "category": category,
                "role": classify_role(path, extension),
                "size": size,
                "sha": item.get("sha"),
                "is_test": is_test_path(path),
                "is_generated": is_generated_path(path),
                "is_binary": is_binary_path(path),
                "parse_eligible": parse_eligible,
                "skip_reason": skip_reason,
                "source": "tree",
            }
        )
    return records


def build_file_records_from_disk(root_dir: str) -> tuple[list[dict], dict[str, int]]:
    """Normalized inventory from an extracted archive (no blob shas).

    Also returns an exclusion ledger so filtered files remain visible in
    coverage reporting instead of silently disappearing.
    """
    records: list[dict] = []
    excluded = new_exclusion_ledger()
    for current_dir, dir_names, file_names in os.walk(root_dir):
        pruned: list[str] = []
        for directory in dir_names:
            rel_dir = os.path.relpath(
                os.path.join(current_dir, directory), root_dir
            ).replace("\\", "/")
            if directory in IGNORED_DIRECTORIES:
                excluded[_exclusion_bucket_for(rel_dir.split("/"))] += _count_files_under(
                    os.path.join(current_dir, directory)
                )
            else:
                pruned.append(directory)
        dir_names[:] = pruned

        for filename in file_names:
            full_path = os.path.join(current_dir, filename)
            rel_path = os.path.relpath(full_path, root_dir).replace("\\", "/")

            if not _is_relevant_candidate(rel_path):
                bucket = _exclusion_bucket_for(rel_path.split("/")[:-1])
                if is_generated_path(rel_path):
                    excluded["ignored_generated"] += 1
                else:
                    excluded[bucket] += 1
                continue
            try:
                size = os.path.getsize(full_path)
            except OSError:
                size = 0

            extension = get_extension(rel_path)
            language = detect_language(rel_path)
            category = _category(rel_path, extension, language)

            # Extension alone can lie (e.g. a .txt that is really a binary);
            # sniff the first bytes before deciding it is text.
            binary_override = False
            if not is_binary_path(rel_path) and size > 0:
                try:
                    with open(full_path, "rb") as handle:
                        binary_override = sniff_is_binary(handle.read(8192))
                except OSError:
                    pass

            if binary_override:
                category = "asset"

            parse_eligible, skip_reason = parse_disposition(category, size, rel_path)

            records.append(
                {
                    "path": rel_path,
                    "filename": get_filename(rel_path),
                    "extension": extension,
                    "language": language,
                    "category": category,
                    "role": classify_role(rel_path, extension),
                    "size": size,
                    "sha": None,
                    "is_test": is_test_path(rel_path),
                    "is_generated": is_generated_path(rel_path),
                    "is_binary": is_binary_path(rel_path) or binary_override,
                    "parse_eligible": parse_eligible,
                    "skip_reason": skip_reason,
                    "source": "disk",
                }
            )
    return records, excluded


def _count_files_under(directory: str) -> int:
    total = 0
    for _, _, file_names in os.walk(directory):
        total += len(file_names)
        if total > 100_000:
            break
    return total


def summarize_excluded_from_tree(items: list[dict]) -> dict[str, int]:
    """Exclusion ledger for API-mode ingestion from raw tree items."""
    excluded = new_exclusion_ledger()
    for item in items:
        if item.get("type") != "blob":
            continue
        path = item.get("path", "")
        if not path or _is_relevant_candidate(path):
            continue
        parts = path.split("/")
        if any(part in IGNORED_DIRECTORIES for part in parts):
            excluded[_exclusion_bucket_for(parts)] += 1
        elif is_generated_path(path):
            excluded["ignored_generated"] += 1
        else:
            excluded["ignored_other"] += 1
    return excluded


def _category(path: str, extension: str, language: str) -> str:
    filename = get_filename(path).lower()
    if is_generated_path(path):
        return "generated"
    if is_binary_path(path):
        return "asset"
    if is_lockfile(path):
        return "lockfile"
    if extension in DOCUMENTATION_EXTENSIONS:
        return "documentation"
    if filename in CONFIG_FILENAME_MARKERS or filename.startswith(".env"):
        return "config"
    if extension in {".json", ".yml", ".yaml", ".toml", ".xml", ".ini", ".conf", ".cfg"}:
        return "config"
    if is_test_path(path):
        return "test"
    if language != "Other":
        return "source"
    return "other"


def parse_disposition(category: str, size: int, path: str) -> tuple[bool, str | None]:
    """Decide whether a file enters the parse pipeline, with a reason if not.

    Every exclusion is explicit so coverage reporting can account for it.
    """
    if category == "asset":
        return False, "binary_asset"
    if category == "generated":
        return False, "generated_code"
    if size > MAX_PARSE_FILE_BYTES:
        return False, "too_large"
    if MINIFIED_MARKER.search(path.lower()):
        return False, "minified"
    return True, None


# =====================================================
# MODULE GROUPING
# =====================================================

def group_into_modules(records: list[dict]) -> dict[str, list[str]]:
    """Group files into logical modules.

    A module is the top-level directory (or a meaningful second-level
    directory for repos with a thin root, e.g. src/<module>/...).
    """
    paths = [record["path"] for record in records]
    top_level_dirs = {path.split("/")[0] for path in paths if "/" in path}
    root_files = [path for path in paths if "/" not in path]

    # Thin-root repos: src/app/... -> group by second level under src/.
    thin_root = len(top_level_dirs) <= 2 and any(
        directory in {"src", "lib", "app", "backend", "server"}
        for directory in top_level_dirs
    )

    modules: dict[str, list[str]] = {}
    for path in paths:
        parts = path.split("/")
        if thin_root and len(parts) >= 3:
            module = f"{parts[0]}/{parts[1]}"
        elif "/" in path:
            module = parts[0]
        else:
            module = "__root__"
        modules.setdefault(module, []).append(path)

    if root_files:
        modules.setdefault("__root__", []).extend(root_files)

    return modules
