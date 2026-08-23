"""Backwards-compatible GitHub fetchers.

Thin wrappers over the intelligence GitHub client so existing endpoints
(/repositories/tree, /repositories/file) keep their contracts while HTTP
semantics live in exactly one place.
"""

import base64
import mimetypes

from app.config.settings import settings
from app.intelligence.github_client import gh_get_json
from app.intelligence.ingestion import parse_repo_url

GITHUB_API_URL = "https://api.github.com"

# Canonical detail for every "cannot see this repository" outcome. Private
# and nonexistent repositories MUST be indistinguishable to callers.
REPOSITORY_NOT_FOUND_DETAIL = "Repository not found."


class RepositoryNotAccessible(Exception):
    """Raised when a repository violates the public-only product rule.

    GitScrapper analyzes PUBLIC GitHub repositories only; the shared server
    token may be able to see private repositories, so privacy is rejected
    with the same generic response as a nonexistent repository.
    """


def ensure_public_repository(metadata: dict) -> dict:
    """Single choke point for the public-visibility authorization model.

    Any code path that has just resolved repository metadata must pass it
    through here BEFORE storing records, starting jobs, or returning data.
    Private repositories raise RepositoryNotAccessible (mapped to the same
    generic 404 as a nonexistent repository).
    """
    if isinstance(metadata, dict) and metadata.get("private"):
        raise RepositoryNotAccessible(REPOSITORY_NOT_FOUND_DETAIL)
    return metadata

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico",
    ".tif", ".tiff", ".avif", ".heic",
    ".pdf", ".zip", ".gz", ".bz2", ".xz", ".tar", ".rar", ".7z",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".lib",
    ".wasm", ".pyc", ".class", ".jar", ".apk",
    ".mp3", ".mp4", ".mov", ".avi", ".mkv", ".wav", ".ogg", ".webm", ".flac",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".db", ".sqlite", ".sqlite3", ".psd", ".ai", ".sketch", ".blend",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
}


def looks_binary(file_path: str, raw_bytes: bytes) -> bool:
    name = file_path.rsplit("/", 1)[-1]

    if "." in name:
        extension = f".{name.rsplit('.', 1)[1].lower()}"

        if extension in BINARY_EXTENSIONS:
            return True

    # Null byte sniffing catches unknown binary formats.
    return b"\x00" in raw_bytes[:8192]


def extract_repo_info(repo_url: str) -> tuple[str, str]:
    repo = parse_repo_url(repo_url)
    return repo.owner, repo.repo


def validate_file_path(file_path: str) -> str:
    """Reject file paths that could escape the repository contents prefix.

    The path is interpolated into a GitHub API URL; traversal segments would
    let /repos/A/B/contents/<path> normalize into another repository's
    namespace (readable with the shared server token). Mirrors the rules
    used by parse_repo_url and the zip member safety checks: no absolute
    paths, no backslashes, and every slash-separated segment must be a real
    name (this also rejects "//" and any leading slash).
    """
    cleaned = (file_path or "").strip()
    if (
        not cleaned
        or len(cleaned) > 500
        or ".." in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or any(part in {"", ".", ".."} for part in cleaned.split("/"))
    ):
        raise ValueError("Invalid file path.")
    return cleaned


async def fetch_github_repository(repo_url: str) -> dict:
    repo = parse_repo_url(repo_url)
    return await gh_get_json(f"{GITHUB_API_URL}/repos/{repo.owner}/{repo.repo}")


async def fetch_repository_tree(repo_url: str) -> dict:
    repo = parse_repo_url(repo_url)
    repository = await fetch_github_repository(repo_url)
    default_branch = repository.get("default_branch") or "main"

    tree_data = await gh_get_json(
        f"{GITHUB_API_URL}/repos/{repo.owner}/{repo.repo}"
        f"/git/trees/{default_branch}?recursive=1"
    )

    return {
        "repository": repository,
        "tree": tree_data,
    }


async def fetch_file_content(repo_url: str, file_path: str) -> dict:
    repo = parse_repo_url(repo_url)
    file_path = validate_file_path(file_path)

    data = await gh_get_json(
        f"{GITHUB_API_URL}/repos/{repo.owner}/{repo.repo}"
        f"/contents/{file_path}"
    )

    if data.get("type") != "file":
        raise ValueError("The requested path is not a file.")

    encoded_content = data.get("content")
    sha = data.get("sha")

    # The Contents API omits content for files it cannot return inline;
    # fall back to the Git Blob API using the file SHA.
    if not encoded_content and sha:
        blob_data = await gh_get_json(
            f"{GITHUB_API_URL}/repos/{repo.owner}/{repo.repo}/git/blobs/{sha}"
        )
        encoded_content = blob_data.get("content")

    if not encoded_content:
        raise ValueError("GitHub did not return file content.")

    encoded_content = encoded_content.replace("\n", "").replace("\r", "")
    try:
        raw_bytes = base64.b64decode(encoded_content)
    except Exception as error:
        raise ValueError(f"Failed to decode file content: {error}") from error

    file_path = data.get("path") or file_path
    is_binary = looks_binary(file_path, raw_bytes)

    content = None
    content_base64 = None
    encoding = "text"

    if is_binary:
        encoding = "base64"
        content_base64 = base64.b64encode(raw_bytes).decode("ascii")
    else:
        content = raw_bytes.decode("utf-8", errors="replace")

    return {
        "path": file_path,
        "name": data.get("name"),
        "size": data.get("size", 0),
        "sha": sha,
        "content": content,
        "is_binary": is_binary,
        "encoding": encoding,
        "content_base64": content_base64,
        "media_type": mimetypes.guess_type(data.get("name") or file_path)[0]
        or "application/octet-stream",
        "html_url": data.get("html_url"),
    }
