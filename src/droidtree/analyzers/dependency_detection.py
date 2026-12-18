"""Detect relationships between a device tree, kernel, vendor and other repos.

Sources of dependency information (strongest first):
1. ``*.dependencies`` JSON (lineage.dependencies, crdroid.dependencies,
   evolution.dependencies, ...) — explicit repository references.  Entries may
   be ``owner/name`` (crDroid) or a bare repository name resolved against the
   device tree's owner (LineageOS / Evolution X).
2. GitHub URLs mentioned in build configuration files.
3. Build-config path conventions: ``TARGET_KERNEL_SOURCE`` (kernel/...),
   ``inherit-product`` paths for vendor/..., device/..., hardware/... and
   shared platform files.

Explicit references are VERIFIED; path-based matches are INFERRED; paths with
no match in GitHub discovery are UNRESOLVED; shared platform files are marked
PLATFORM_PROVIDED (they come from the ROM/AOSP manifest, not a device repo).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field

from droidtree.analyzers.repository_analysis import analyze_repository
from droidtree.analyzers.version_detection import REPO_NAME_RE, parse_android_products
from droidtree.core.discovery import classify_repository, detect_rom_project
from droidtree.core.evaluation import evaluate_repository
from droidtree.core.github import GitHubClient, GitHubError, GitHubNotFoundError
from droidtree.core.organizations import known_organization
from droidtree.models.analysis import RepositoryAnalysis
from droidtree.models.dependency import (
    Dependency,
    DependencyKind,
    DependencyReport,
    MatchStatus,
)
from droidtree.models.repository import RepoKind, Repository

_DEPENDENCY_FILES = (
    "lineage.dependencies",
    "crdroid.dependencies",
    "evolution.dependencies",
    "pixelos.dependencies",
    "arrow.dependencies",
    "derp.dependencies",
    "aosp.dependencies",
)
# Files scanned for GitHub URLs (product makefiles are added dynamically).
_BUILD_SCAN_FILES = (
    "AndroidProducts.mk",
    "BoardConfig.mk",
    "device.mk",
    "lineage_device.mk",
    "vendorsetup.sh",
)
_MAX_PRODUCT_FILES = 4

_GITHUB_URL_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
_DEVICE_REPO_NAME_RE = re.compile(
    r"^(?:android_)?device_([a-z0-9]+)_([a-z0-9_.-]+)$", re.IGNORECASE
)
_REPO_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

# Second path segment of vendor/... that marks ROM or platform shared code
# rather than a device-specific vendor repository.
_SHARED_VENDOR_SEGMENTS = {
    "lineage",
    "lineageds",
    "crdroid",
    "evolution",
    "evolutionx",
    "pixelos",
    "aosp",
    "arrow",
    "derp",
    "aicp",
    "qcom",
    "google",
}
_PLATFORM_PREFIXES = (
    "frameworks/",
    "build/",
    "packages/",
    "external/",
    "system/",
    "bionic/",
    "art/",
    "hardware/qcom/",
    "vendor/qcom/",
)

_KIND_ORDER = {
    DependencyKind.KERNEL: 0,
    DependencyKind.VENDOR: 1,
    DependencyKind.DEVICE: 2,
    DependencyKind.HARDWARE: 3,
    DependencyKind.PLATFORM: 4,
    DependencyKind.UNKNOWN: 5,
}
_STATUS_ORDER = {
    MatchStatus.VERIFIED: 0,
    MatchStatus.INFERRED: 1,
    MatchStatus.UNRESOLVED: 2,
    MatchStatus.PLATFORM_PROVIDED: 3,
}


@dataclass(frozen=True)
class ParsedDependencyFile:
    """One entry from a *.dependencies JSON file."""

    repository: str
    target_path: str | None


@dataclass
class _Draft:
    """Mutable dependency record used while merging/matching sources."""

    kind: DependencyKind
    target_path: str | None = None
    repository: str | None = None
    allow_name_fallback: bool = False
    sources: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    matched_repository: Repository | None = None
    other_matches: list[str] = field(default_factory=list)
    suggested_repository: str | None = None
    status: MatchStatus | None = None

    def add_source(self, source: str, evidence: str) -> None:
        if source not in self.sources:
            self.sources.append(source)
        if evidence not in self.evidence:
            self.evidence.append(evidence)


# ---------------------------------------------------------------- pure parsers


def parse_dependency_file(text: str) -> tuple[list[ParsedDependencyFile], list[str]]:
    """Parse a ``*.dependencies`` JSON file into entries plus warnings."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        return [], [f"invalid JSON ({exc})"]
    if not isinstance(data, list):
        return [], ["expected a JSON list of objects"]

    entries: list[ParsedDependencyFile] = []
    warnings: list[str] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            warnings.append(f"entry {index} is not an object")
            continue
        repository = item.get("repository")
        if not isinstance(repository, str) or not repository.strip():
            warnings.append(f"entry {index} has no repository name")
            continue
        cleaned = repository.strip().removesuffix(".git")
        parts = cleaned.split("/")
        if len(parts) not in (1, 2) or any(not _REPO_PART_RE.fullmatch(p) for p in parts):
            warnings.append(f"entry {index} has invalid repository name {repository!r}")
            continue
        target = item.get("target_path")
        target_path = target.strip() if isinstance(target, str) and target.strip() else None
        entries.append(ParsedDependencyFile(cleaned, target_path))
    return entries, warnings


def dependency_kind_for_path(path: str) -> DependencyKind:
    """Classify a build path such as ``kernel/xiaomi/sm7435`` by prefix."""
    cleaned = path.strip()
    if cleaned.startswith("$(") or cleaned.startswith(_PLATFORM_PREFIXES):
        return DependencyKind.PLATFORM
    if cleaned.startswith("kernel/"):
        return DependencyKind.KERNEL
    if cleaned.startswith("vendor/"):
        segments = cleaned.split("/")
        if len(segments) >= 2 and segments[1] in _SHARED_VENDOR_SEGMENTS:
            return DependencyKind.PLATFORM
        return DependencyKind.VENDOR
    if cleaned.startswith("device/"):
        return DependencyKind.DEVICE
    if cleaned.startswith("hardware/"):
        return DependencyKind.HARDWARE
    return DependencyKind.UNKNOWN


def normalize_target_path(path: str) -> str:
    """Turn an inherited makefile path into its target directory."""
    raw = path.strip()
    segments = [segment for segment in raw.split("/") if segment]
    if segments and "." in segments[-1]:
        # Last segment is a file (foo.mk, bar.py, ...): drop it.
        segments = segments[:-1]
    if not segments:
        return raw

    root = segments[0]
    if root == "device":
        return "/".join(segments[:3]) if len(segments) >= 3 else "/".join(segments)
    if root == "kernel":
        return "/".join(segments[:3]) if len(segments) >= 3 else "/".join(segments)
    if root == "vendor":
        if len(segments) >= 2 and segments[1] in _SHARED_VENDOR_SEGMENTS:
            return "/".join(segments)
        if len(segments) >= 3:
            return "/".join(segments[:3])
        return "/".join(segments)
    if root == "hardware":
        return "/".join(segments)
    return "/".join(segments)


def extract_github_repositories(text: str) -> list[str]:
    """Find ``owner/name`` GitHub repository references inside text."""
    found: list[str] = []
    for match in _GITHUB_URL_RE.finditer(text):
        full_name = match.group(1).rstrip(".,;:)]}\"'")
        if full_name.endswith(".git"):
            full_name = full_name[:-4]
        parts = full_name.split("/")
        if len(parts) != 2 or any(not _REPO_PART_RE.fullmatch(p) for p in parts):
            continue
        if full_name.lower() not in {f.lower() for f in found}:
            found.append(full_name)
    return found


def self_device_path(repository: str, codename: str | None = None) -> tuple[str | None, str]:
    """Derive ``(device/<vendor>/<device>, codename)`` from a device repo name."""
    repo_name = repository.split("/", 1)[1] if "/" in repository else repository
    match = _DEVICE_REPO_NAME_RE.match(repo_name)
    if match:
        vendor, device = match.group(1).lower(), match.group(2).lower()
        return f"device/{vendor}/{device}", device
    if codename:
        return None, codename.lower()
    return None, repo_name.split("_")[-1].lower()


def candidate_repository_names(
    kind: DependencyKind, target_path: str | None, codename: str | None
) -> list[str]:
    """Generate likely GitHub repository names for a path-based dependency."""
    if not target_path:
        return []
    segments = target_path.split("/")
    names: list[str] = []

    def add(name: str) -> None:
        if name and name.lower() not in {existing.lower() for existing in names}:
            names.append(name)

    if kind is DependencyKind.KERNEL and len(segments) >= 3 and segments[0] == "kernel":
        vendor, leaf = segments[1], segments[2]
        add(f"android_kernel_{vendor}_{leaf}")
        add(f"kernel_{vendor}_{leaf}")
        code = (codename or "").lower()
        if code and code not in {vendor.lower(), leaf.lower()}:
            add(f"android_kernel_{vendor}_{code}")
            add(f"kernel_{vendor}_{code}")
            add(f"android_{vendor}_kernel_{code}")
            add(f"android_{vendor}_kernel_{leaf}")
    elif kind is DependencyKind.VENDOR and len(segments) >= 3 and segments[0] == "vendor":
        vendor, leaf = segments[1], segments[2]
        add(f"proprietary_vendor_{vendor}_{leaf}")
        add(f"vendor_{vendor}_{leaf}")
        add(f"android_vendor_{vendor}_{leaf}")
    elif kind is DependencyKind.HARDWARE and len(segments) >= 2 and segments[0] == "hardware":
        leaf = "_".join(segments[1:])
        add(f"android_hardware_{leaf}")
        add(f"hardware_{leaf}")
        if "-" in leaf:
            alternate = leaf.replace("-", "_")
            add(f"android_hardware_{alternate}")
            add(f"hardware_{alternate}")
    elif kind is DependencyKind.DEVICE and len(segments) >= 3 and segments[0] == "device":
        vendor, leaf = segments[1], segments[2]
        add(f"android_device_{vendor}_{leaf}")
        add(f"device_{vendor}_{leaf}")
    return names


def _lookup_explicit_repository(client: GitHubClient, draft: _Draft) -> Repository | None:
    """Verify an explicitly referenced repository via the GitHub API."""
    if not draft.repository:
        return None
    try:
        raw = client.get_repository(draft.repository)
        repo = Repository.from_api(raw)
    except GitHubNotFoundError:
        draft.evidence.append(
            f"GitHub API lookup for '{draft.repository}' returned 404 (not found or private)."
        )
        return None
    except GitHubError as exc:
        draft.evidence.append(
            f"Could not verify '{draft.repository}' via the GitHub API: {exc}"
        )
        return None
    except (KeyError, TypeError, ValueError):
        draft.evidence.append(
            f"GitHub API returned unexpected metadata for '{draft.repository}'."
        )
        return None
    repo.kind = classify_repository(repo.name, repo.topics)
    repo.rom_project = detect_rom_project(repo.owner)
    repo.evaluation = evaluate_repository(repo)
    draft.evidence.append("Verified directly via GitHub repository API lookup.")
    return repo


def _kind_from_repository_name(full_name: str) -> DependencyKind:
    repo_name = full_name.split("/", 1)[-1]
    kind = classify_repository(repo_name)
    return {
        RepoKind.KERNEL: DependencyKind.KERNEL,
        RepoKind.VENDOR: DependencyKind.VENDOR,
        RepoKind.DEVICE_TREE: DependencyKind.DEVICE,
    }.get(kind, DependencyKind.UNKNOWN)


def _kind_from_target_path(path: str | None) -> DependencyKind | None:
    if not path:
        return None
    kind = dependency_kind_for_path(path)
    return None if kind is DependencyKind.UNKNOWN else kind


# -------------------------------------------------------------------- analysis


def detect_dependencies(
    full_name: str,
    client: GitHubClient,
    *,
    branch: str | None = None,
    analysis: RepositoryAnalysis | None = None,
    discovered: list[Repository] | None = None,
    codename: str | None = None,
) -> DependencyReport:
    """Detect and match dependencies of a device tree (or other) repository."""
    if not REPO_NAME_RE.fullmatch(full_name):
        raise ValueError(f"Invalid repository name {full_name!r}: expected owner/name")

    if analysis is None:
        analysis = analyze_repository(full_name, client, branch=branch)
    selected = analysis.branch
    owner = full_name.split("/", 1)[0]
    self_path, guessed_codename = self_device_path(full_name, analysis.codename)
    code = (codename or analysis.codename or guessed_codename or "").lower() or None

    notes: list[str] = []
    scanned_files: list[str] = []
    draft_map: dict[tuple[str, str], _Draft] = {}

    def add_draft(
        kind: DependencyKind,
        *,
        target_path: str | None,
        repository: str | None,
        source: str,
        evidence: str,
        allow_name_fallback: bool = False,
    ) -> None:
        if target_path:
            key = (kind.value, f"path:{target_path.lower()}")
            existing = draft_map.get(key)
            if (
                repository
                and existing is not None
                and existing.repository
                and existing.repository.lower() != repository.lower()
            ):
                # Two different explicit repos claim the same target path:
                # keep them separate instead of silently overwriting one.
                key = (kind.value, f"path:{target_path.lower()}:repo:{repository.lower()}")
        elif repository:
            key = (kind.value, f"repo:{repository.lower()}")
        else:
            return
        draft = draft_map.get(key)
        if draft is None:
            draft = _Draft(kind=kind)
            draft_map[key] = draft
        if target_path and draft.target_path is None:
            draft.target_path = target_path
        if repository and draft.repository is None:
            draft.repository = repository
            draft.allow_name_fallback = allow_name_fallback
        draft.add_source(source, evidence)

    def read_file(path: str) -> str | None:
        try:
            text = client.get_raw_file(full_name, selected, path)
        except GitHubError as exc:
            notes.append(f"Could not fetch {path}: {exc}")
            return None
        if text is not None and path not in scanned_files:
            scanned_files.append(path)
        return text

    # 1. Explicit *.dependencies JSON files.
    dependency_files: list[str] = []
    product_files: list[str] = []
    for dep_file in _DEPENDENCY_FILES:
        text = read_file(dep_file)
        if text is None:
            continue
        entries, warnings = parse_dependency_file(text)
        for warning in warnings:
            notes.append(f"{dep_file}: {warning}")
        if not entries:
            notes.append(f"{dep_file}: no usable dependency entries")
            continue
        dependency_files.append(dep_file)
        for entry in entries:
            relative = "/" not in entry.repository
            resolved = f"{owner}/{entry.repository}" if relative else entry.repository
            kind = (
                _kind_from_target_path(entry.target_path)
                or _kind_from_repository_name(resolved)
            )
            evidence = (
                f"Relative repository name '{entry.repository}' resolved against device tree "
                f"owner '{owner}'"
                if relative
                else f"Explicit repository reference '{entry.repository}'"
            )
            if entry.target_path:
                evidence += f" for target path '{entry.target_path}'"
            add_draft(
                kind,
                target_path=entry.target_path,
                repository=resolved,
                source=dep_file,
                evidence=evidence,
                allow_name_fallback=relative,
            )

    # 2. Kernel source directory from BoardConfig.mk.
    if analysis.kernel_source:
        kernel_target = normalize_target_path(analysis.kernel_source)
        add_draft(
            DependencyKind.KERNEL,
            target_path=kernel_target,
            repository=None,
            source="BoardConfig.mk (TARGET_KERNEL_SOURCE)",
            evidence=f"TARGET_KERNEL_SOURCE := {analysis.kernel_source}",
        )

    # 3. Inherited product makefiles.
    for inherited in analysis.inherit_product:
        target = normalize_target_path(inherited)
        kind = dependency_kind_for_path(target)
        if target.lower().startswith("device/") and self_path and target.lower() == self_path.lower():
            notes.append(
                f"Ignored self-reference '{inherited}' (the analyzed repository itself)."
            )
            continue
        if kind is DependencyKind.PLATFORM:
            evidence = f"$(call inherit-product, {inherited}) — shared platform/ROM file, not a device repository"
        else:
            evidence = f"$(call inherit-product, {inherited})"
        add_draft(
            kind,
            target_path=target,
            repository=None,
            source="inherit-product",
            evidence=evidence,
        )

    # 4. GitHub URLs mentioned in build files.
    build_texts: dict[str, str] = {}
    products_text = read_file("AndroidProducts.mk")
    if products_text is not None:
        build_texts["AndroidProducts.mk"] = products_text
        product_files = parse_android_products(products_text)[:_MAX_PRODUCT_FILES]
    for path in _BUILD_SCAN_FILES:
        if path not in build_texts:
            text = read_file(path)
            if text is not None:
                build_texts[path] = text
    for product_file in product_files:
        if product_file not in build_texts:
            text = read_file(product_file)
            if text is not None:
                build_texts[product_file] = text

    for path, text in build_texts.items():
        for url_repo in extract_github_repositories(text):
            if url_repo.lower() == full_name.lower():
                notes.append(f"Ignored GitHub URL referring to the analyzed repository itself ({path}).")
                continue
            kind = _kind_from_repository_name(url_repo)
            add_draft(
                kind,
                target_path=None,
                repository=url_repo,
                source=path,
                evidence=f"GitHub URL https://github.com/{url_repo} mentioned in {path}",
            )

    # 5. Match against discovered repositories.
    discovered_list = discovered or []
    discovery_ran = discovered is not None
    index_full = {repo.full_name.lower(): repo for repo in discovered_list}
    index_name: dict[str, list[Repository]] = defaultdict(list)
    for repo in discovered_list:
        index_name[repo.name.lower()].append(repo)

    # Coalesce drafts that point at the same explicit repository (e.g., a
    # dependencies JSON entry and a GitHub URL mention of the same repo).
    drafts: list[_Draft] = []
    by_repository: dict[str, _Draft] = {}
    for draft in draft_map.values():
        if draft.repository:
            existing = by_repository.get(draft.repository.lower())
            if existing is not None:
                if existing.target_path is None and draft.target_path:
                    existing.target_path = draft.target_path
                if draft.repository is not None and existing.repository is None:
                    existing.repository = draft.repository
                existing.allow_name_fallback = (
                    existing.allow_name_fallback or draft.allow_name_fallback
                )
                for source in draft.sources:
                    if source not in existing.sources:
                        existing.sources.append(source)
                for evidence in draft.evidence:
                    if evidence not in existing.evidence:
                        existing.evidence.append(evidence)
                continue
            by_repository[draft.repository.lower()] = draft
        drafts.append(draft)

    def _rank(repo: Repository, candidate_index: int = 0) -> tuple:
        same_owner = repo.owner.lower() == owner.lower()
        is_known_org = known_organization(repo.owner) is not None
        confidence = repo.evaluation.confidence if repo.evaluation else 0
        return (
            not same_owner,
            not is_known_org,
            candidate_index,
            -confidence,
            -repo.stars,
            repo.full_name.lower(),
        )

    for draft in drafts:
        if draft.repository:
            matched = index_full.get(draft.repository.lower())
            if matched is None and draft.allow_name_fallback:
                # A relative name resolves against the device tree owner.  If
                # that exact repo was not discovered, report same-named repos
                # under other owners as candidates — never assume one of them
                # is the referenced repository.
                target_name = draft.repository.split("/", 1)[1].lower()
                same_name = sorted(index_name.get(target_name, []), key=_rank)
                if same_name:
                    draft.other_matches = [repo.full_name for repo in same_name]
                    draft.evidence.append(
                        "Same repository name exists under other discovered owner(s): "
                        + ", ".join(repo.full_name for repo in same_name)
                        + " (not assumed to be the referenced repository)."
                    )
            if matched is None:
                # Explicit references can be verified directly, even when the
                # codename search did not return them (e.g. kernel repos named
                # after the SoC platform rather than the codename).
                matched = _lookup_explicit_repository(client, draft)
            if matched is not None:
                draft.matched_repository = matched
                draft.status = MatchStatus.VERIFIED
            else:
                draft.status = MatchStatus.VERIFIED
                if discovery_ran:
                    draft.evidence.append(
                        "Explicitly referenced, but not found in GitHub discovery results "
                        "(may be private, renamed, or missed by search)."
                    )
            continue

        if draft.kind is DependencyKind.PLATFORM:
            draft.status = MatchStatus.PLATFORM_PROVIDED
            continue

        candidate_names = candidate_repository_names(draft.kind, draft.target_path, code)
        if not discovery_ran:
            draft.status = MatchStatus.UNRESOLVED
            draft.suggested_repository = (
                f"{owner}/{candidate_names[0]}" if candidate_names else None
            )
            draft.evidence.append("GitHub discovery was not run; repository matching skipped.")
            continue

        matches: list[tuple[Repository, int]] = []
        for candidate_index, candidate in enumerate(candidate_names):
            for repo in index_name.get(candidate.lower(), []):
                matches.append((repo, candidate_index))
        if matches:
            ranked = sorted(matches, key=lambda item: _rank(item[0], item[1]))
            best_repo = ranked[0][0]
            draft.matched_repository = best_repo
            seen = {best_repo.full_name}
            draft.other_matches = []
            for repo, _ in ranked[1:]:
                if repo.full_name not in seen:
                    seen.add(repo.full_name)
                    draft.other_matches.append(repo.full_name)
            draft.status = MatchStatus.INFERRED
            if best_repo.owner.lower() != owner.lower():
                draft.evidence.append(
                    f"Inferred from path '{draft.target_path}' and matched discovered repository "
                    f"'{best_repo.full_name}'"
                )
            else:
                draft.evidence.append(
                    f"Inferred from path '{draft.target_path}' using candidate name(s): "
                    + ", ".join(candidate_names)
                )
        else:
            draft.status = MatchStatus.UNRESOLVED
            draft.suggested_repository = (
                f"{owner}/{candidate_names[0]}" if candidate_names else None
            )
            if candidate_names:
                draft.evidence.append(
                    "No matching repository in GitHub discovery results for candidate name(s): "
                    + ", ".join(candidate_names)
                )
            else:
                draft.evidence.append(
                    f"Path '{draft.target_path}' has no inferable repository naming convention."
                )

    if not discovery_ran:
        notes.append(
            "GitHub discovery was not run; dependencies were only extracted and not matched."
        )

    dependencies = [
        Dependency(
            kind=draft.kind,
            target_path=draft.target_path,
            repository=draft.repository,
            matched_repository=draft.matched_repository,
            other_matches=draft.other_matches,
            suggested_repository=draft.suggested_repository,
            status=draft.status or MatchStatus.UNRESOLVED,
            sources=draft.sources,
            evidence=draft.evidence,
        )
        for draft in drafts
    ]
    dependencies.sort(
        key=lambda dep: (
            _KIND_ORDER[dep.kind],
            _STATUS_ORDER[dep.status],
            (dep.target_path or dep.repository or "").lower(),
        )
    )

    counts = {status: 0 for status in MatchStatus}
    for dep in dependencies:
        counts[dep.status] += 1
    discovery_text = (
        f"Compared against {len(discovered_list)} repositories discovered for codename "
        f"'{code or 'unknown'}'."
        if discovery_ran
        else "GitHub discovery skipped; matches were not verified."
    )
    summary = (
        f"{len(dependencies)} dependencies found: {counts[MatchStatus.VERIFIED]} verified, "
        f"{counts[MatchStatus.INFERRED]} inferred, {counts[MatchStatus.UNRESOLVED]} unresolved, "
        f"{counts[MatchStatus.PLATFORM_PROVIDED]} shared-platform references. {discovery_text}"
    )

    return DependencyReport(
        repository=full_name,
        branch=selected,
        codename=code,
        rom_flavor=analysis.rom_flavor,
        dependency_files=dependency_files,
        scanned_files=scanned_files,
        searched_codename=code if discovery_ran else None,
        discovery_repository_count=len(discovered_list) if discovery_ran else None,
        dependencies=dependencies,
        summary=summary,
        notes=notes,
    )
