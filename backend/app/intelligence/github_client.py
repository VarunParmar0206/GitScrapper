"""Shared GitHub REST client.

Single place that owns HTTP semantics for GitHub:
auth headers, timeouts, retries with backoff, rate-limit friendly errors.
All other modules must go through this client so tokens, retry policy and
error handling stay consistent.
"""

import asyncio
from typing import Any

import httpx

from app.config.settings import settings

GITHUB_API_URL = "https://api.github.com"

USER_AGENT = "GitScrapper"

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

MAX_RETRIES = 2


class GitHubError(Exception):
    """Raised for any non-successful GitHub API interaction."""

    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


class NotFoundError(GitHubError):
    pass


class RateLimitError(GitHubError):
    pass


_client: httpx.AsyncClient | None = None
_client_lock = asyncio.Lock()


async def get_http_client() -> httpx.AsyncClient:
    """Shared async client (connection pooling across requests)."""
    global _client
    if _client is None or _client.is_closed:
        async with _client_lock:
            if _client is None or _client.is_closed:
                _client = httpx.AsyncClient(
                    timeout=httpx.Timeout(60.0, connect=15.0),
                    follow_redirects=True,
                )
    return _client


async def close_http_client() -> None:
    global _client
    if _client and not _client.is_closed:
        await _client.aclose()
    _client = None


def github_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    if extra:
        headers.update(extra)
    return headers


def _friendly_error(status_code: int, body: str) -> GitHubError:
    if status_code == 404:
        return NotFoundError(
            status_code,
            "Repository or resource not found. Make sure the repository "
            "exists, is public, and the URL is correct.",
        )
    if status_code == 403:
        body_lower = body.lower()
        if "rate limit" in body_lower:
            return RateLimitError(
                status_code,
                "GitHub API rate limit exceeded. Configure GITHUB_TOKEN to "
                "raise the limit.",
            )
        return RateLimitError(
            status_code,
            "GitHub API access denied (403). The token may lack required "
            "scopes or the rate limit was hit.",
        )
    if status_code == 401:
        return GitHubError(
            status_code,
            "GitHub rejected the configured token (401). Check GITHUB_TOKEN.",
        )
    return GitHubError(
        status_code,
        f"GitHub API returned status {status_code}: {body[:300]}",
    )


async def gh_get_json(url: str) -> Any:
    """GET a JSON endpoint with retries and friendly error mapping."""
    client = await get_http_client()
    last_error: Exception | None = None

    for attempt in range(MAX_RETRIES + 1):
        try:
            response = await client.get(url, headers=github_headers())
        except httpx.HTTPError as error:
            last_error = error
            if attempt >= MAX_RETRIES:
                raise GitHubError(0, f"Network error talking to GitHub: {error}")
            await asyncio.sleep(2**attempt)
            continue

        if response.status_code == 200:
            return response.json()

        error = _friendly_error(response.status_code, response.text)

        if response.status_code in RETRYABLE_STATUS_CODES and attempt < MAX_RETRIES:
            reset_wait = response.headers.get("retry-after")
            wait_seconds = float(reset_wait) if reset_wait else float(2**attempt)
            await asyncio.sleep(min(wait_seconds, 10.0))
            last_error = error
            continue

        raise error

    raise last_error or GitHubError(0, "GitHub request failed.")


async def gh_download_to_file(
    url: str,
    dest_path: str,
    max_bytes: int | None = None,
) -> int:
    """Stream-download an asset (e.g. zipball) to disk. Returns bytes written.

    When max_bytes is set, an oversized asset is aborted as soon as it is
    detected — via the Content-Length header before the transfer starts,
    and via a running byte count while streaming — so a huge archive can
    never be fully downloaded just to be rejected afterwards.
    """
    client = await get_http_client()
    last_error: Exception | None = None

    for attempt in range(MAX_RETRIES + 1):
        try:
            async with client.stream(
                "GET", url, headers=github_headers()
            ) as response:
                if response.status_code == 200:
                    if max_bytes is not None:
                        declared = response.headers.get("content-length")
                        if declared and declared.isdigit() and int(declared) > max_bytes:
                            raise GitHubError(
                                413,
                                f"Asset is {declared} bytes, above the "
                                f"maximum allowed {max_bytes} bytes.",
                            )
                    written = 0
                    with open(dest_path, "wb") as handle:
                        async for chunk in response.aiter_bytes(chunk_size=1024 * 256):
                            written += len(chunk)
                            if max_bytes is not None and written > max_bytes:
                                raise GitHubError(
                                    413,
                                    f"Asset exceeded the maximum allowed "
                                    f"{max_bytes} bytes during download.",
                                )
                            handle.write(chunk)
                    return written

                body = (await response.aread()).decode("utf-8", errors="replace")
                error = _friendly_error(response.status_code, body)

                if response.status_code in RETRYABLE_STATUS_CODES and attempt < MAX_RETRIES:
                    await asyncio.sleep(float(2**attempt))
                    last_error = error
                    continue

                raise error

        except httpx.HTTPError as error:
            last_error = error
            if attempt >= MAX_RETRIES:
                break
            await asyncio.sleep(2**attempt)

    raise last_error or GitHubError(0, "Failed to download from GitHub.")
