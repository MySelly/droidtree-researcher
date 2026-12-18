"""Tests for branch listing with commit metadata."""

import pytest

from droidtree.analyzers.branch_selection import list_branches
from droidtree.core.github import GitHubError, GitHubRateLimitError


def commit_item(days_ago: int, message: str, sha: str = "abc") -> dict:
    from datetime import datetime, timedelta, timezone

    when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return {
        "sha": sha,
        "commit": {"message": message, "committer": {"date": when}},
    }


class FakeBranchClient:
    def __init__(
        self,
        *,
        default_branch: str = "lineage-24.0",
        branches: list[str] | None = None,
        commits: dict[str, list[dict]] | None = None,
        fail: set[str] | None = None,
        rate_limit_at: str | None = None,
    ) -> None:
        self.default_branch = default_branch
        self.branches = branches or ["lineage-24.0"]
        self.commits = commits or {}
        self.fail = fail or set()
        self.rate_limit_at = rate_limit_at
        self.commit_calls: list[str] = []

    def get_repository(self, full_name: str) -> dict:
        return {"default_branch": self.default_branch}

    def get_branches(self, full_name: str) -> list[dict]:
        return [{"name": name, "commit": {"sha": f"sha-{name}"}} for name in self.branches]

    def get_commits(self, full_name: str, ref: str | None = None, *, per_page: int = 1):
        self.commit_calls.append(ref or "")
        if ref == self.rate_limit_at:
            raise GitHubRateLimitError("rate limited")
        if ref in self.fail:
            raise GitHubError(f"boom {ref}")
        return self.commits.get(ref or "", [])[:per_page]


def test_lists_default_first_then_versions_with_dates() -> None:
    client = FakeBranchClient(
        default_branch="lineage-23.0",
        branches=["staging", "lineage-22.2", "lineage-23.0", "lineage-24.0"],
        commits={
            "lineage-23.0": [commit_item(5, "fix camera", sha="deadbeef")],
            "lineage-24.0": [commit_item(50, "bump")],
            "lineage-22.2": [commit_item(200, "old")],
        },
    )
    listing = list_branches("LineageOS/android_device_xiaomi_garnet", client)
    names = [info.name for info in listing.branches]
    assert names[0] == "lineage-23.0"  # default first
    assert names[1:] == ["lineage-24.0", "lineage-22.2", "staging"]
    assert listing.total_branches == 4
    assert listing.default_branch == "lineage-23.0"

    default_info = listing.branches[0]
    assert default_info.is_default is True
    assert default_info.last_commit_subject == "fix camera"
    assert default_info.last_commit_at is not None
    assert default_info.last_commit_sha == "deadbeef"

    staging = listing.branches[-1]
    assert staging.android_version is None
    assert staging.last_commit_at is None


def test_limit_skips_commit_lookups() -> None:
    client = FakeBranchClient(
        branches=["17.0", "16.0", "15.0"],
        default_branch="17.0",
        commits={name: [commit_item(5, "x")] for name in ("17.0", "16.0", "15.0")},
    )
    listing = list_branches("o/r", client, limit=2)
    assert len(client.commit_calls) == 2
    skipped = [info for info in listing.branches if info.commit_lookup_skipped]
    assert len(skipped) == 1
    assert "limit 2 reached" in skipped[0].commit_lookup_skipped
    assert any("2 of 3 branches" in note for note in listing.notes)


def test_rate_limit_marks_remaining_and_stops() -> None:
    client = FakeBranchClient(
        branches=["17.0", "16.0", "15.0"],
        default_branch="17.0",
        commits={"17.0": [commit_item(1, "ok")]},
        rate_limit_at="16.0",
    )
    listing = list_branches("o/r", client, limit=10)
    assert client.commit_calls == ["17.0", "16.0"]
    assert any("Stopped fetching commit dates" in note for note in listing.notes)
    by_name = {info.name: info for info in listing.branches}
    assert by_name["16.0"].commit_lookup_skipped == "skipped due to GitHub error"
    assert by_name["15.0"].commit_lookup_skipped == "skipped due to GitHub error"


def test_single_branch_error_continues() -> None:
    client = FakeBranchClient(
        branches=["17.0", "16.0"],
        default_branch="17.0",
        commits={"16.0": [commit_item(2, "ok")]},
        fail={"17.0"},
    )
    listing = list_branches("o/r", client)
    by_name = {info.name: info for info in listing.branches}
    assert by_name["17.0"].commit_lookup_skipped.startswith("failed:")
    assert by_name["16.0"].last_commit_at is not None
    assert any("Could not fetch commits" in note for note in listing.notes)


def test_default_branch_missing_from_list_is_added() -> None:
    client = FakeBranchClient(default_branch="trunk", branches=["main"])
    listing = list_branches("o/r", client)
    assert listing.branches[0].name == "trunk"
    assert listing.branches[0].is_default is True


def test_invalid_repository_name() -> None:
    with pytest.raises(ValueError):
        list_branches("bad", FakeBranchClient())
