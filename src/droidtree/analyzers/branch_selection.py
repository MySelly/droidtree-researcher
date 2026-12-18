"""List repository branches with latest commit dates and Android versions.

Branch names and conventions differ between repositories, so every repository
is queried separately and each branch is interpreted on its own.
"""

from __future__ import annotations

import re

from droidtree.analyzers.version_detection import parse_commit
from droidtree.core.android_versions import infer_android_version_from_branch
from droidtree.core.github import (
    GitHubAuthError,
    GitHubClient,
    GitHubError,
    GitHubRateLimitError,
)
from droidtree.models.branch import BranchListing
from droidtree.models.version import BranchInfo

REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def list_branches(
    full_name: str,
    client: GitHubClient,
    *,
    limit: int = 20,
) -> BranchListing:
    """Return branches ordered default-first, then newest Android version."""
    if not REPO_NAME_RE.fullmatch(full_name):
        raise ValueError(f"Invalid repository name {full_name!r}: expected owner/name")

    repo_data = client.get_repository(full_name)
    default_branch = repo_data.get("default_branch")

    raw_branches = client.get_branches(full_name)
    infos: list[BranchInfo] = []
    seen: set[str] = set()
    for item in raw_branches:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name or name in seen:
            continue
        seen.add(name)
        version, explanation = infer_android_version_from_branch(name)
        commit = item.get("commit") if isinstance(item.get("commit"), dict) else {}
        infos.append(
            BranchInfo(
                name=name,
                android_version=version,
                branch_inference=explanation,
                is_default=(name == default_branch),
                last_commit_sha=commit.get("sha"),
            )
        )

    if default_branch and default_branch not in seen:
        version, explanation = infer_android_version_from_branch(default_branch)
        infos.append(
            BranchInfo(
                name=default_branch,
                android_version=version,
                branch_inference=explanation,
                is_default=True,
            )
        )

    infos.sort(
        key=lambda info: (not info.is_default, -(info.android_version or -1), info.name.lower())
    )

    notes: list[str] = []
    attempted = 0
    for index, info in enumerate(infos):
        if attempted >= limit:
            info.commit_lookup_skipped = f"not fetched (limit {limit} reached)"
            continue
        attempted += 1
        try:
            raw_commits = client.get_commits(full_name, ref=info.name, per_page=1)
        except (GitHubRateLimitError, GitHubAuthError) as exc:
            notes.append(f"Stopped fetching commit dates: {exc}")
            for remaining in infos[index:]:
                if remaining.last_commit_at is None:
                    remaining.commit_lookup_skipped = "skipped due to GitHub error"
            break
        except GitHubError as exc:
            notes.append(f"Could not fetch commits for branch '{info.name}': {exc}")
            info.commit_lookup_skipped = f"failed: {exc}"
            continue

        commits = [parse_commit(item) for item in raw_commits if isinstance(item, dict)]
        if commits:
            latest = commits[0]
            info.last_commit_at = latest.committed_at
            info.last_commit_subject = latest.subject
            if latest.sha:
                info.last_commit_sha = latest.sha

    if len(infos) > limit:
        notes.append(
            f"Latest commit dates fetched for {limit} of {len(infos)} branches; "
            "use --limit to fetch more."
        )

    return BranchListing(
        repository=full_name,
        default_branch=default_branch,
        total_branches=len(infos),
        branches=infos,
        notes=notes,
    )
