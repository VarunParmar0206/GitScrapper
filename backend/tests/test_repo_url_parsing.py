"""Security tests: strict GitHub URL parsing."""

import pytest

from app.intelligence.ingestion import parse_repo_url


class TestValidUrls:
    @pytest.mark.parametrize("raw,owner,repo", [
        ("https://github.com/vercel/next.js", "vercel", "next.js"),
        ("https://github.com/owner/repo.git", "owner", "repo"),
        ("http://github.com/Owner/Repo", "Owner", "Repo"),
        ("github.com/owner/repo", "owner", "repo"),
        ("owner/repo", "owner", "repo"),
        ("https://github.com/o-r/lib.io", "o-r", "lib.io"),
    ])
    def test_accepts(self, raw, owner, repo):
        parsed = parse_repo_url(raw)
        assert parsed.owner == owner
        assert parsed.repo == repo

    def test_query_and_fragment_discarded(self):
        parsed = parse_repo_url("https://github.com/owner/repo?tab=readme#section")
        assert (parsed.owner, parsed.repo) == ("owner", "repo")


class TestRejectedUrls:
    @pytest.mark.parametrize("raw", [
        # Non-GitHub hosts must never be accepted...
        "https://gitlab.com/owner/repo",
        "https://evil.com/owner/repo",
        "https://github.com.evil.com/owner/repo",
        # ...extra path segments...
        "https://github.com/owner/repo/tree/main/src",
        "https://github.com/owner/repo/issues/123",
        "owner/repo/extra",
        # ...traversal and injection...
        "../../etc/passwd",
        "https://github.com/../secrets",
        "owner/repo?..",
        # ...bad schemes...
        "file://github.com/owner/repo",
        "ftp://github.com/owner/repo",
        "javascript:alert(1)",
        # ...and malformed names.
        "/owner/",
        "justone",
        "",
        "   ",
    ])
    def test_rejects(self, raw):
        with pytest.raises(ValueError):
            parse_repo_url(raw)

    def test_dot_dot_owner_rejected(self):
        with pytest.raises(ValueError):
            parse_repo_url(".. /repo")

    def test_dotted_owner_rejected(self):
        with pytest.raises(ValueError):
            parse_repo_url("some.org/repo")
