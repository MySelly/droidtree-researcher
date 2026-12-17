"""Discover Android development repositories for a device codename.

The classifier is intentionally conservative: it only labels a repository as
device tree / kernel / vendor when its *name* (or GitHub topics) says so.
Anything else is ``OTHER`` — we would rather miss a classification than invent
one.  ROM ownership is only attributed to known ROM organisations.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Iterable

from droidtree.core.github import GitHubAuthError, GitHubClient, GitHubError, GitHubRateLimitError
from droidtree.models.repository import DeviceInfo, DiscoveryResult, RepoKind, Repository

CODENAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Known ROM organisation accounts (lowercase login -> display name).
# Extended by the ROM research stage; kept conservative here.
ROM_OWNERS: dict[str, str] = {
    "lineageos": "LineageOS",
    "crdroidandroid": "crDroid",
    "evolution-x": "Evolution X",
    "pixelos-aosp": "PixelOS",
}

_DEVICE_TOPICS = {"device-tree", "android-device-tree"}
_KERNEL_TOPICS = {"kernel", "android-kernel"}
_VENDOR_TOPICS = {"vendor", "proprietary-vendor", "android-vendor"}


def normalize_codename(codename: str) -> str:
    """Validate and normalise a device codename."""
    cleaned = codename.strip()
    if not cleaned or not CODENAME_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid codename {codename!r}: use letters, digits, '.', '_' or '-'."
        )
    return cleaned


def build_queries(codename: str) -> list[str]:
    """Search queries issued for one codename.

    GitHub repository search treats space-separated terms as AND.  We keep
    queries focused so each one returns relevant results, plus one broad query
    to catch repositories that do not use the standard naming scheme.
    """
    return [
        f"{codename} in:name,description device",
        f"{codename} in:name,description kernel",
        f"{codename} in:name,description vendor",
        f"{codename} in:name,description,topics",
    ]


def classify_repository(name: str, topics: Iterable[str] = ()) -> RepoKind:
    """Infer a repository's role from its name, falling back to topics."""
    tokens = set(re.split(r"[^a-z0-9]+", name.lower())) - {""}
    if "vendor" in tokens:
        return RepoKind.VENDOR
    if "kernel" in tokens:
        return RepoKind.KERNEL
    if "device" in tokens:
        return RepoKind.DEVICE_TREE

    lowered_topics = {t.lower() for t in topics}
    if lowered_topics & _VENDOR_TOPICS:
        return RepoKind.VENDOR
    if lowered_topics & _KERNEL_TOPICS:
        return RepoKind.KERNEL
    if lowered_topics & _DEVICE_TOPICS:
        return RepoKind.DEVICE_TREE
    return RepoKind.OTHER


def detect_rom_project(owner: str) -> str | None:
    """Return the ROM project if ``owner`` is a known ROM organisation."""
    return ROM_OWNERS.get(owner.lower())


def vendor_from_repo_name(name: str, codename: str) -> str | None:
    """Extract the vendor token from ``android_device_<vendor>_<codename>`` etc.

    Returns ``None`` when the name does not follow a recognised pattern, so we
    never guess a manufacturer from arbitrary repository names.
    """
    lowered = name.lower()
    code = re.escape(codename.lower())
    patterns = (
        rf"^(?:android_|proprietary_)?(?:device|vendor)_([a-z0-9]+)_{code}$",
        rf"^(?:device|vendor)_([a-z0-9]+)_{code}_",
    )
    for pattern in patterns:
        match = re.match(pattern, lowered)
        if match:
            return match.group(1)
    return None


def infer_device_info(codename: str, repositories: Iterable[Repository]) -> DeviceInfo:
    """Infer the manufacturer from repository names, keeping the evidence."""
    votes: Counter[str] = Counter()
    evidence: list[str] = []
    for repo in repositories:
        vendor = vendor_from_repo_name(repo.name, codename)
        if vendor:
            votes[vendor] += 1
            evidence.append(f"{repo.full_name} → vendor '{vendor}'")

    manufacturer = None
    if votes:
        # Deterministic choice: most cited, then alphabetical on a tie.
        manufacturer = sorted(votes.items(), key=lambda item: (-item[1], item[0]))[0][0]

    return DeviceInfo(
        codename=codename,
        manufacturer=manufacturer,
        manufacturer_inferred=True,
        evidence=evidence,
    )


def discover_device(
    codename: str,
    client: GitHubClient,
    *,
    per_page: int = 50,
) -> DiscoveryResult:
    """Search GitHub for all repositories related to ``codename``."""
    clean = normalize_codename(codename)
    found: dict[int, Repository] = {}
    errors: list[str] = []
    fatal_error: str | None = None

    for query in build_queries(clean):
        try:
            items = client.search_repositories(query, per_page=per_page)
        except (GitHubAuthError, GitHubRateLimitError) as exc:
            errors.append(str(exc))
            fatal_error = str(exc)
            break  # global condition: remaining queries would fail the same way
        except GitHubError as exc:
            errors.append(f"Query {query!r} failed: {exc}")
            continue

        for item in items:
            if "id" not in item or "full_name" not in item:
                continue
            try:
                repo = Repository.from_api(item)
            except (KeyError, TypeError, ValueError):
                continue
            if repo.id in found:
                continue
            repo.kind = classify_repository(repo.name, repo.topics)
            repo.rom_project = detect_rom_project(repo.owner)
            found[repo.id] = repo

    repositories = sorted(
        found.values(),
        key=lambda r: (_KIND_ORDER[r.kind], -r.stars, r.full_name.lower()),
    )
    device = infer_device_info(clean, repositories)
    return DiscoveryResult(
        device=device,
        repositories=repositories,
        errors=errors,
        fatal_error=fatal_error,
    )


_KIND_ORDER = {
    RepoKind.DEVICE_TREE: 0,
    RepoKind.KERNEL: 1,
    RepoKind.VENDOR: 2,
    RepoKind.ROM: 3,
    RepoKind.OTHER: 4,
}
