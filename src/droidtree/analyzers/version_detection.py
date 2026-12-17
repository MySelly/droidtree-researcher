"""Android version detection from branch names, build files and commit history.

Evidence hierarchy (strongest first):
1. Explicit version declaration in a build file (e.g. TARGET_PLATFORM_VERSION).
2. Branch-name convention corroborated by a build fingerprint.
3. Branch-name convention alone (LineageOS/crDroid/Evolution X naming).
4. Build-file fingerprint alone (fingerprints can be stale copies).
5. Commit messages (always treated as an estimate).

Repository push activity is deliberately kept separate from Android version
support: a recently pushed repo that only has Android 14 branches is outdated.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from droidtree.core.android_versions import (
    NEWEST_TRACKED_ANDROID,
    android_version_from_api_level,
    infer_android_version_from_branch,
)
from droidtree.core.github import (
    GitHubAuthError,
    GitHubClient,
    GitHubError,
    GitHubRateLimitError,
)
from droidtree.models.version import (
    BranchInfo,
    EvidenceLevel,
    MaintenanceStatus,
    VersionEvidence,
    VersionReport,
)

REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

ACTIVE_DAYS = 183  # ~6 months
STALE_DAYS = 365  # 1 year

# Files worth trying at a device tree / kernel / vendor repo root.
_COMMON_BUILD_FILES = ("AndroidProducts.mk", "BoardConfig.mk", "device.mk", "lineage_device.mk")
_MAX_BUILD_FILES = 8

_PRODUCT_MK_RE = re.compile(r"\$\(LOCAL_DIR\)/([A-Za-z0-9_./\-]+\.mk)")
_FINGERPRINT_LINE_RE = re.compile(
    r"(?:BuildFingerprint|ro\.build\.fingerprint)[^\n]*?=\s*[\"']?([^\"'\n]+)"
)
_FINGERPRINT_RELEASE_RE = re.compile(r"(?:^|/)[^/\s:]+:([0-9]{1,2})/")
_EXPLICIT_VERSION_RE = re.compile(
    r"\b(TARGET_PLATFORM_VERSION|TARGET_ANDROID_VERSION|ANDROID_PLATFORM_VERSION|ANDROID_VERSION)"
    r"\s*[:?]?=\s*[\"']?([0-9]{1,2})(?:\.[0-9]+)?\b"
)
_RO_RELEASE_RE = re.compile(r"\bro\.build\.version\.release\s*=\s*[\"']?([0-9]{1,2})\b")
_RO_SDK_RE = re.compile(r"\bro\.build\.version\.sdk\s*=\s*[\"']?([0-9]{2})\b")
_SHIPPING_API_RE = re.compile(r"\bPRODUCT_SHIPPING_API_LEVEL\s*[:?]?=\s*([0-9]{2})\b")

_COMMIT_VERSION_PATTERNS = (
    re.compile(r"(?i)\b(?:android|aosp)\s*(?:version\s*)?[-_]?\s*(\d{1,2})\b"),
    re.compile(r"(?i)\b(?:bringup|bring[- ]?up)\s+(?:for|on)\s+(?:android\s+)?(\d{1,2})\b"),
    re.compile(r"(?i)\b(\d{1,2})\s*QPR\s*\d\b"),
    re.compile(r"(?i)\bA(1[0-9])\b"),
)


@dataclass(frozen=True)
class BuildHint:
    """A version clue extracted from a build file."""

    version: int
    file: str
    detail: str


@dataclass
class BuildHints:
    """All version-related clues found across the fetched build files."""

    explicit: list[BuildHint] = field(default_factory=list)
    fingerprints: list[BuildHint] = field(default_factory=list)
    shipping_api_level: int | None = None
    shipping_api_file: str | None = None


@dataclass(frozen=True)
class CommitSummary:
    sha: str
    committed_at: datetime | None
    subject: str
    message: str


# --------------------------------------------------------------------- parsing


def parse_android_products(text: str) -> list[str]:
    """Extract product makefile names referenced from AndroidProducts.mk."""
    files: list[str] = []
    for match in _PRODUCT_MK_RE.finditer(text):
        name = match.group(1)
        if name not in files:
            files.append(name)
    return files


def parse_build_hints(file_name: str, text: str) -> BuildHints:
    """Extract explicit version markers, fingerprints and shipping API level."""
    hints = BuildHints()
    for line in text.splitlines():
        excerpt = line.strip()[:160]

        fp_match = _FINGERPRINT_LINE_RE.search(line)
        if fp_match:
            release = _FINGERPRINT_RELEASE_RE.search(fp_match.group(1))
            if release:
                version = int(release.group(1))
                if 9 <= version <= 20:
                    hints.fingerprints.append(
                        BuildHint(version, file_name, f"BuildFingerprint release '{version}' — {excerpt}")
                    )

        explicit_match = _EXPLICIT_VERSION_RE.search(line)
        if explicit_match:
            version = int(explicit_match.group(2))
            if 9 <= version <= 20:
                hints.explicit.append(
                    BuildHint(
                        version,
                        file_name,
                        f"{explicit_match.group(1)}={version} — {excerpt}",
                    )
                )

        ro_release = _RO_RELEASE_RE.search(line)
        if ro_release:
            version = int(ro_release.group(1))
            if 9 <= version <= 20:
                hints.explicit.append(
                    BuildHint(version, file_name, f"ro.build.version.release={version} — {excerpt}")
                )

        ro_sdk = _RO_SDK_RE.search(line)
        if ro_sdk:
            api_level = int(ro_sdk.group(1))
            mapped = android_version_from_api_level(api_level)
            if mapped is not None:
                hints.explicit.append(
                    BuildHint(
                        mapped,
                        file_name,
                        f"ro.build.version.sdk={api_level} (API {api_level} = Android {mapped}) — {excerpt}",
                    )
                )

        shipping = _SHIPPING_API_RE.search(line)
        if shipping and hints.shipping_api_level is None:
            hints.shipping_api_level = int(shipping.group(1))
            hints.shipping_api_file = file_name

    return hints


def infer_version_from_commit(message: str) -> tuple[int, str] | None:
    """Look for an Android version mentioned in a commit message."""
    for pattern in _COMMIT_VERSION_PATTERNS:
        match = pattern.search(message)
        if match:
            version = int(match.group(1))
            if 9 <= version <= 20:
                return version, match.group(0).strip()
    return None


def parse_commit(raw: dict) -> CommitSummary:
    """Convert a raw GitHub commit object into a CommitSummary."""
    commit = raw.get("commit") or {}
    dates = commit.get("committer", {}).get("date") or commit.get("author", {}).get("date")
    committed_at = _parse_datetime(dates)
    message = commit.get("message") or ""
    subject = message.splitlines()[0] if message else ""
    return CommitSummary(
        sha=str(raw.get("sha") or ""),
        committed_at=committed_at,
        subject=subject,
        message=message,
    )


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


# -------------------------------------------------------------------- analysis


def detect_android_version(
    full_name: str,
    client: GitHubClient,
    *,
    branch: str | None = None,
    now: datetime | None = None,
    max_branch_lookups: int = 10,
) -> VersionReport:
    """Analyze a repository and determine target Android version and status."""
    if not REPO_NAME_RE.fullmatch(full_name):
        raise ValueError(f"Invalid repository name {full_name!r}: expected owner/name")
    now = _ensure_aware(now) or datetime.now(timezone.utc)
    notes: list[str] = []

    repo_data = client.get_repository(full_name)
    default_branch = repo_data.get("default_branch")

    branches_raw = client.get_branches(full_name)
    branch_names: list[str] = []
    for item in branches_raw:
        name = item.get("name") if isinstance(item, dict) else None
        if name and name not in branch_names:
            branch_names.append(name)

    selected = branch or default_branch or (branch_names[0] if branch_names else None)
    if selected is None:
        raise GitHubError(f"Repository {full_name} has no branches to analyze.")
    if branch and branch_names and branch not in branch_names:
        notes.append(
            f"Requested branch '{branch}' is not in the branch list; analyzing it anyway."
        )

    infos: list[BranchInfo] = []
    for name in branch_names:
        version, explanation = infer_android_version_from_branch(name)
        infos.append(
            BranchInfo(
                name=name,
                android_version=version,
                branch_inference=explanation,
                is_default=(name == default_branch),
            )
        )
    if selected not in branch_names:
        version, explanation = infer_android_version_from_branch(selected)
        infos.append(
            BranchInfo(
                name=selected,
                android_version=version,
                branch_inference=explanation,
                is_default=(selected == default_branch),
            )
        )

    hints = _collect_build_hints(client, full_name, selected, notes)
    selected_commits = _lookup_branch_commits(
        client,
        full_name,
        infos,
        selected=selected,
        max_branch_lookups=max_branch_lookups,
        notes=notes,
    )

    selected_info = next(info for info in infos if info.name == selected)

    evidences: list[VersionEvidence] = []
    branch_version = selected_info.android_version
    if branch_version is not None:
        evidences.append(
            VersionEvidence(
                level=EvidenceLevel.INFERRED_BRANCH,
                source=f"branch name '{selected}'",
                detail=selected_info.branch_inference or f"branch '{selected}' encodes Android {branch_version}",
                android_version=branch_version,
            )
        )
    for hint in hints.explicit:
        evidences.append(
            VersionEvidence(
                level=EvidenceLevel.VERIFIED,
                source=hint.file,
                detail=hint.detail,
                android_version=hint.version,
            )
        )
    for hint in hints.fingerprints:
        evidences.append(
            VersionEvidence(
                level=EvidenceLevel.INFERRED_BUILD_FILE,
                source=hint.file,
                detail=hint.detail,
                android_version=hint.version,
            )
        )

    primary_version, primary_level = _determine_primary(
        branch_version,
        hints,
        selected_commits,
        notes,
        evidences,
    )

    latest_branch_version = _latest_version(infos, evidences, primary_version)

    last_maintained_version, last_maintained_at = _last_maintained(
        infos, selected, primary_version, latest_branch_version
    )

    status, status_reason = _maintenance_status(selected, selected_info.last_commit_at, now)

    outdated = False
    outdated_reason: str | None = None
    if latest_branch_version is not None and latest_branch_version < NEWEST_TRACKED_ANDROID:
        outdated = True
        outdated_reason = (
            f"Latest detected version is Android {latest_branch_version}, behind Android "
            f"{NEWEST_TRACKED_ANDROID} (newest in tracked branch conventions); no evidence of "
            f"Android {latest_branch_version + 1} or newer support."
        )
        pushed_at = _parse_datetime(repo_data.get("pushed_at"))
        if pushed_at is not None and (now - _ensure_aware(pushed_at)).days <= 90:
            notes.append(
                f"GitHub repository metadata shows a recent push ({pushed_at.strftime('%Y-%m-%d')}), "
                "but repository activity does not mean newer Android versions are supported."
            )

    shipping_note = None
    if hints.shipping_api_level is not None:
        mapped = android_version_from_api_level(hints.shipping_api_level)
        mapped_text = f" (Android {mapped})" if mapped is not None else ""
        shipping_note = (
            f"PRODUCT_SHIPPING_API_LEVEL={hints.shipping_api_level}{mapped_text} in "
            f"{hints.shipping_api_file} is the device's original shipping API level, not the "
            "branch's current build target; it is not used for version detection."
        )

    summary = _build_summary(
        selected,
        primary_version,
        primary_level,
        latest_branch_version,
        last_maintained_version,
        outdated,
        status,
        status_reason,
        selected_info.last_commit_at,
    )

    infos.sort(
        key=lambda b: (not b.is_default, -(b.android_version or -1), b.name.lower())
    )
    return VersionReport(
        repository=full_name,
        selected_branch=selected,
        default_branch=default_branch,
        android_version=primary_version,
        evidence_level=primary_level,
        evidences=evidences,
        branches=infos,
        latest_branch_android_version=latest_branch_version,
        last_maintained_version=last_maintained_version,
        last_maintained_at=last_maintained_at,
        last_commit_at=selected_info.last_commit_at,
        last_commit_subject=selected_info.last_commit_subject,
        status=status,
        status_reason=status_reason,
        outdated=outdated,
        outdated_reason=outdated_reason,
        shipping_api_level=hints.shipping_api_level,
        shipping_api_note=shipping_note,
        summary=summary,
        notes=notes,
    )


def _collect_build_hints(
    client: GitHubClient, full_name: str, ref: str, notes: list[str]
) -> BuildHints:
    files: dict[str, str] = {}

    def fetch(path: str) -> str | None:
        try:
            return client.get_raw_file(full_name, ref, path)
        except GitHubError as exc:
            notes.append(f"Could not fetch {path}: {exc}")
            return None

    android_products = fetch("AndroidProducts.mk")
    candidates = list(_COMMON_BUILD_FILES)
    if android_products:
        files["AndroidProducts.mk"] = android_products
        for product_file in parse_android_products(android_products):
            if product_file not in candidates:
                candidates.append(product_file)
    candidates = candidates[:_MAX_BUILD_FILES]

    combined = BuildHints()
    for path in candidates:
        text = files.get(path) if path == "AndroidProducts.mk" else fetch(path)
        if text is None:
            continue
        parsed = parse_build_hints(path, text)
        combined.explicit.extend(parsed.explicit)
        combined.fingerprints.extend(parsed.fingerprints)
        if combined.shipping_api_level is None and parsed.shipping_api_level is not None:
            combined.shipping_api_level = parsed.shipping_api_level
            combined.shipping_api_file = parsed.shipping_api_file
    return combined


def _lookup_branch_commits(
    client: GitHubClient,
    full_name: str,
    infos: list[BranchInfo],
    *,
    selected: str,
    max_branch_lookups: int,
    notes: list[str],
) -> list[CommitSummary]:
    """Fetch latest commit info for selected + versioned branches (bounded)."""
    by_name = {info.name: info for info in infos}
    versioned = sorted(
        (info for info in infos if info.android_version is not None and info.name != selected),
        key=lambda b: (-(b.android_version or 0), b.name.lower()),
    )
    queue: list[BranchInfo] = [by_name[selected], *versioned]
    selected_commits: list[CommitSummary] = []
    attempted = 0

    for index, info in enumerate(queue):
        if attempted >= max_branch_lookups:
            if info.android_version is not None:
                info.commit_lookup_skipped = (
                    f"not fetched (branch lookup limit {max_branch_lookups} reached)"
                )
            continue
        attempted += 1
        per_page = 10 if info.name == selected else 1
        try:
            raw_commits = client.get_commits(full_name, ref=info.name, per_page=per_page)
        except (GitHubRateLimitError, GitHubAuthError) as exc:
            notes.append(f"Stopped fetching branch commit dates: {exc}")
            for remaining in queue[index:]:
                if remaining.android_version is not None:
                    remaining.commit_lookup_skipped = "skipped due to GitHub error"
            break
        except GitHubError as exc:
            notes.append(f"Could not fetch commits for branch '{info.name}': {exc}")
            if info.android_version is not None:
                info.commit_lookup_skipped = f"failed: {exc}"
            continue

        commits = [parse_commit(item) for item in raw_commits if isinstance(item, dict)]
        if info.name == selected:
            selected_commits = commits
        if commits:
            latest = commits[0]
            info.last_commit_at = latest.committed_at
            info.last_commit_sha = latest.sha
            info.last_commit_subject = latest.subject

    return selected_commits


def _determine_primary(
    branch_version: int | None,
    hints: BuildHints,
    selected_commits: list[CommitSummary],
    notes: list[str],
    evidences: list[VersionEvidence],
) -> tuple[int | None, EvidenceLevel | None]:
    if hints.explicit:
        versions = Counter(h.version for h in hints.explicit)
        version = sorted(versions.items(), key=lambda item: (-item[1], -item[0]))[0][0]
        if len(versions) > 1:
            notes.append(
                "Build files contain conflicting explicit Android versions: "
                + ", ".join(str(v) for v in sorted(versions))
                + f"; using Android {version} (most frequent)."
            )
        if branch_version is not None and branch_version != version:
            notes.append(
                f"Branch name suggests Android {branch_version}, but an explicit build variable "
                f"declares Android {version}; the explicit declaration is used."
            )
        return version, EvidenceLevel.VERIFIED

    fingerprint_versions = {h.version for h in hints.fingerprints}
    if branch_version is not None and branch_version in fingerprint_versions:
        evidences.append(
            VersionEvidence(
                level=EvidenceLevel.VERIFIED,
                source="corroborated",
                detail=(
                    "Branch name mapping and build fingerprint both indicate "
                    f"Android {branch_version}"
                ),
                android_version=branch_version,
            )
        )
        return branch_version, EvidenceLevel.VERIFIED

    if branch_version is not None:
        if fingerprint_versions:
            fp_text = ", ".join(f"Android {v}" for v in sorted(fingerprint_versions))
            notes.append(
                f"Build fingerprint indicates {fp_text}, which disagrees with branch inference "
                f"Android {branch_version}; fingerprints can be stale, so branch inference is used."
            )
        return branch_version, EvidenceLevel.INFERRED_BRANCH

    if fingerprint_versions:
        counts = Counter(h.version for h in hints.fingerprints)
        version = sorted(counts.items(), key=lambda item: (-item[1], -item[0]))[0][0]
        if len(fingerprint_versions) > 1:
            notes.append(
                "Build files contain conflicting fingerprint versions: "
                + ", ".join(str(v) for v in sorted(fingerprint_versions))
                + f"; using Android {version}."
            )
        return version, EvidenceLevel.INFERRED_BUILD_FILE

    for commit in selected_commits:
        found = infer_version_from_commit(commit.message)
        if found is not None:
            version, snippet = found
            evidences.append(
                VersionEvidence(
                    level=EvidenceLevel.ESTIMATED,
                    source="commit history",
                    detail=f"Commit {commit.sha[:7]} \"{commit.subject}\" mentions '{snippet}'",
                    android_version=version,
                )
            )
            return version, EvidenceLevel.ESTIMATED

    return None, None


def _latest_version(
    infos: list[BranchInfo],
    evidences: list[VersionEvidence],
    primary_version: int | None,
) -> int | None:
    versions = [info.android_version for info in infos if info.android_version is not None]
    versions.extend(ev.android_version for ev in evidences if ev.android_version is not None)
    if primary_version is not None:
        versions.append(primary_version)
    return max(versions) if versions else None


def _last_maintained(
    infos: list[BranchInfo],
    selected: str,
    primary_version: int | None,
    latest_branch_version: int | None,
) -> tuple[int | None, datetime | None]:
    dated_versioned = [
        info for info in infos if info.last_commit_at is not None and info.android_version is not None
    ]
    if dated_versioned:
        newest = max(dated_versioned, key=lambda b: (b.last_commit_at, b.android_version or 0))
        return newest.android_version, newest.last_commit_at

    selected_info = next(info for info in infos if info.name == selected)
    if primary_version is not None and selected_info.last_commit_at is not None:
        return primary_version, selected_info.last_commit_at

    dated = [info for info in infos if info.last_commit_at is not None]
    latest_date = max((info.last_commit_at for info in dated), default=None)
    return latest_branch_version, latest_date


def _maintenance_status(
    branch: str, last_commit_at: datetime | None, now: datetime
) -> tuple[MaintenanceStatus, str]:
    if last_commit_at is None:
        return (
            MaintenanceStatus.UNKNOWN,
            f"No commit date available for branch '{branch}'.",
        )
    last_commit_at = _ensure_aware(last_commit_at)
    days = max(0, (now - last_commit_at).days)
    months = days // 30
    date = last_commit_at.strftime("%Y-%m-%d")
    if days <= ACTIVE_DAYS:
        return (
            MaintenanceStatus.ACTIVE,
            f"Branch '{branch}' is actively maintained (last commit {date}, {days} day(s) ago).",
        )
    if days <= STALE_DAYS:
        return (
            MaintenanceStatus.STALE,
            f"No commits on branch '{branch}' for {days} days (last commit {date}, about "
            f"{months} months) — maintenance appears to have slowed or stalled.",
        )
    return (
        MaintenanceStatus.ABANDONED,
        f"No commits on branch '{branch}' since {date} (about {months} months) — development "
        f"appears to have stopped around {date}.",
    )


def _build_summary(
    selected: str,
    primary_version: int | None,
    primary_level: EvidenceLevel | None,
    latest_branch_version: int | None,
    last_maintained_version: int | None,
    outdated: bool,
    status: MaintenanceStatus,
    status_reason: str,
    last_commit_at: datetime | None,
) -> str:
    parts: list[str] = []
    if primary_version is not None and primary_level is not None:
        parts.append(
            f"Branch '{selected}' targets Android {primary_version} "
            f"({primary_level.label.lower()})."
        )
    else:
        parts.append(
            f"Could not determine an Android version for branch '{selected}' from branch name, "
            "build files or commit history."
        )

    if outdated:
        version = last_maintained_version or latest_branch_version
        if version is not None:
            parts.append(
                f"Last maintained for Android {version}. No verified Android {version + 1} or "
                "newer support detected."
            )
    elif latest_branch_version is not None:
        parts.append(
            f"Latest Android version detected across branches: Android {latest_branch_version}."
        )

    if status is MaintenanceStatus.ACTIVE and last_commit_at is not None:
        parts.append(f"Last commit on '{selected}': {last_commit_at.strftime('%Y-%m-%d')}.")
    elif status in (MaintenanceStatus.STALE, MaintenanceStatus.ABANDONED):
        parts.append(status_reason)

    return " ".join(parts)


def _ensure_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
