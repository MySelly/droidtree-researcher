"""Generate and validate Android Repo local manifests.

The manifest is built only from verified/inferred dependency links of the
chosen device tree; shared platform files are ignored and unresolved
dependencies are reported as warnings.  Every project is validated (naming,
destination path, uniqueness, optionally branch existence) before anything is
written, and an existing manifest is never overwritten without approval.
"""

from __future__ import annotations

import difflib
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from droidtree.analyzers.dependency_detection import (
    dependency_kind_for_path,
    detect_dependencies,
    self_device_path,
)
from droidtree.analyzers.repository_analysis import analyze_repository
from droidtree.analyzers.version_detection import REPO_NAME_RE
from droidtree.core.discovery import classify_repository, detect_rom_project
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.core.selections import SelectionStore
from droidtree.models.dependency import (
    DependencyKind,
    DependencyReport,
    MatchStatus,
)
from droidtree.models.manifest import (
    BranchSource,
    ManifestPlan,
    ManifestProject,
    ManifestWriteResult,
    ManifestWriteStatus,
)
from droidtree.models.repository import DiscoveryResult, RepoKind, Repository

REMOTE_NAME = "droidtree-github"
GITHUB_FETCH_URL = "https://github.com/"

_DEVICE_RE = re.compile(r"^(?:android_)?device_([a-z0-9]+)_([a-z0-9_.-]+)$", re.IGNORECASE)
_VENDOR_RE = re.compile(
    r"^(?:android_|proprietary_)?vendor_([a-z0-9]+)_([a-z0-9_.-]+)$", re.IGNORECASE
)
_KERNEL_RE = re.compile(r"^(?:android_)?kernel_([a-z0-9]+)_([a-z0-9_.-]+)$", re.IGNORECASE)
_KERNEL_ALT_RE = re.compile(r"^android_([a-z0-9]+)_kernel_([a-z0-9_.-]+)$", re.IGNORECASE)
_HARDWARE_RE = re.compile(r"^(?:android_)?hardware_([a-z0-9_.-]+)$", re.IGNORECASE)

_SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")


def infer_target_path_from_repo_name(full_name: str) -> str | None:
    """Infer the local destination path from standard Android repo naming."""
    repo_name = full_name.split("/", 1)[-1]

    match = _DEVICE_RE.match(repo_name)
    if match:
        return f"device/{match.group(1)}/{match.group(2)}"

    match = _VENDOR_RE.match(repo_name)
    if match:
        return f"vendor/{match.group(1)}/{match.group(2)}"

    match = _KERNEL_RE.match(repo_name)
    if match:
        return f"kernel/{match.group(1)}/{match.group(2)}"

    match = _KERNEL_ALT_RE.match(repo_name)
    if match:
        return f"kernel/{match.group(1)}/{match.group(2)}"

    match = _HARDWARE_RE.match(repo_name)
    if match:
        return f"hardware/{match.group(1)}"

    return None


def parse_branch_overrides(values: list[str]) -> dict[str, str]:
    """Parse repeatable ``owner/name=branch`` CLI overrides."""
    overrides: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            raise ValueError(
                f"Invalid branch override {raw!r}: expected owner/name=branch"
            )
        repository, branch = raw.split("=", 1)
        repository = repository.strip()
        branch = branch.strip()
        if not REPO_NAME_RE.fullmatch(repository):
            raise ValueError(
                f"Invalid repository in branch override {raw!r}: expected owner/name"
            )
        if not branch or any(char.isspace() for char in branch):
            raise ValueError(f"Invalid branch name in override {raw!r}")
        overrides[repository.lower()] = branch
    return overrides


def parse_project_overrides(values: list[str]) -> dict[str, str]:
    """Parse repeatable ``path=owner/repo`` repository selection overrides."""
    overrides: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            raise ValueError(
                f"Invalid project override {raw!r}: expected path=owner/name"
            )
        path, repository = raw.split("=", 1)
        path = path.strip().strip("/")
        repository = repository.strip()
        if not _SAFE_PATH_RE.fullmatch(path) or ".." in path.split("/"):
            raise ValueError(f"Invalid destination path in override {raw!r}")
        if not REPO_NAME_RE.fullmatch(repository):
            raise ValueError(
                f"Invalid repository in override {raw!r}: expected owner/name"
            )
        overrides[path.lower()] = repository
    return overrides


def build_manifest_plan(
    codename: str,
    client: GitHubClient,
    discovery: DiscoveryResult,
    *,
    device_tree: str | None = None,
    branch_overrides: dict[str, str] | None = None,
    selections: SelectionStore | None = None,
    project_overrides: dict[str, str] | None = None,
    exclude_paths: list[str] | None = None,
    verify_branches: bool = True,
) -> ManifestPlan:
    """Choose a device tree, resolve dependencies and build a manifest plan."""
    code = codename.strip()
    if not code:
        raise ValueError("Codename must not be empty")
    overrides = {
        key.lower(): value for key, value in (branch_overrides or {}).items()
    }
    project_overrides = {
        key.strip("/").lower(): value for key, value in (project_overrides or {}).items()
    }
    excluded = {path.strip("/").lower() for path in (exclude_paths or [])}
    conflicts: list[str] = []
    warnings: list[str] = []

    repos_by_name: dict[str, Repository] = {
        repo.full_name.lower(): repo for repo in discovery.repositories
    }

    # ---------------------------------------------------------- device tree
    if device_tree:
        if not REPO_NAME_RE.fullmatch(device_tree):
            raise ValueError(
                f"Invalid device tree repository {device_tree!r}: expected owner/name"
            )
        dt_repo = repos_by_name.get(device_tree.lower())
        if dt_repo is None:
            try:
                raw = client.get_repository(device_tree)
                dt_repo = Repository.from_api(raw)
                dt_repo.kind = classify_repository(dt_repo.name, dt_repo.topics)
                dt_repo.rom_project = detect_rom_project(dt_repo.owner)
            except (GitHubError, KeyError, TypeError, ValueError) as exc:
                raise GitHubError(
                    f"Could not load device tree repository '{device_tree}': {exc}"
                ) from exc
            repos_by_name[dt_repo.full_name.lower()] = dt_repo
    else:
        candidates = [
            repo for repo in discovery.repositories if repo.kind is RepoKind.DEVICE_TREE
        ]
        if not candidates:
            raise ValueError(
                f"No device tree repositories found for codename '{code}'; "
                "pass --device-tree owner/name."
            )
        dt_repo = candidates[0]
        confidence = (
            dt_repo.evaluation.confidence if dt_repo.evaluation is not None else "?"
        )
        classification = (
            dt_repo.evaluation.classification.short_label
            if dt_repo.evaluation is not None
            else "unclassified"
        )
        warnings.append(
            f"Auto-selected device tree '{dt_repo.full_name}' ({classification}, "
            f"confidence {confidence}); use --device-tree to choose another."
        )

    dt_full_name = dt_repo.full_name
    dt_branch, dt_source = _resolve_branch(
        dt_repo, dt_full_name, overrides, selections, client, conflicts
    )
    if dt_branch is None:
        conflicts.append(
            f"Could not determine a branch for device tree '{dt_full_name}'."
        )
        return ManifestPlan(
            codename=code,
            device_tree=dt_full_name,
            device_tree_branch="",
            projects=[],
            conflicts=conflicts,
            warnings=warnings,
        )

    try:
        analysis = analyze_repository(dt_full_name, client, branch=dt_branch)
    except GitHubError as exc:
        raise GitHubError(
            f"Could not analyze device tree '{dt_full_name}': {exc}"
        ) from exc

    dt_path, derived_codename = self_device_path(dt_full_name, analysis.codename)
    if dt_path is None:
        dt_path = infer_target_path_from_repo_name(dt_full_name)
    code = analysis.codename or derived_codename or code

    projects: list[ManifestProject] = []
    if dt_path is None:
        conflicts.append(
            f"Cannot determine destination path for device tree repository '{dt_full_name}'."
        )
    else:
        projects.append(
            ManifestProject(
                path=dt_path,
                name=dt_full_name,
                revision=dt_branch,
                kind=DependencyKind.DEVICE,
                branch_source=dt_source,
                status="device tree",
                evidence=[f"Selected device tree branch '{dt_branch}'"],
            )
        )

    # ----------------------------------------------------------- dependencies
    dep_report: DependencyReport = detect_dependencies(
        dt_full_name,
        client,
        branch=dt_branch,
        analysis=analysis,
        discovered=discovery.repositories,
        codename=code,
    )
    for dep in dep_report.dependencies:
        if dep.kind is DependencyKind.PLATFORM:
            continue
        if dep.status is MatchStatus.UNRESOLVED:
            target = dep.target_path or dep.repository or "unknown dependency"
            hint = (
                f" (suggested: {dep.suggested_repository})"
                if dep.suggested_repository
                else ""
            )
            warnings.append(
                f"Skipped unresolved {dep.kind.label.lower()} dependency '{target}'{hint}."
            )
            continue

        repo_name: str | None = None
        repo_obj: Repository | None = None
        if dep.repository:
            repo_name = dep.repository
            if dep.matched_repository is not None and (
                dep.matched_repository.full_name.lower() == dep.repository.lower()
            ):
                repo_obj = dep.matched_repository
        elif dep.matched_repository is not None:
            repo_name = dep.matched_repository.full_name
            repo_obj = dep.matched_repository
        if repo_name is None:
            warnings.append(
                f"Skipped dependency without a verified repository: "
                f"{dep.target_path or dep.kind.label}."
            )
            continue
        if repo_obj is None:
            repo_obj = repos_by_name.get(repo_name.lower())

        path = dep.target_path or infer_target_path_from_repo_name(repo_name)
        if path is None:
            warnings.append(
                f"Skipped '{repo_name}': cannot determine a destination path."
            )
            continue

        conflicts_before = len(conflicts)
        if repo_obj is not None:
            revision, source = _resolve_branch(
                repo_obj, repo_name, overrides, selections, client, conflicts
            )
        else:
            revision = overrides.get(repo_name.lower()) or (
                selections.get(repo_name) if selections is not None else None
            )
            source = (
                BranchSource.OVERRIDE
                if repo_name.lower() in overrides
                else BranchSource.SELECTED
                if revision is not None
                else BranchSource.DEFAULT
            )
            if revision is None:
                try:
                    raw_meta = client.get_repository(repo_name)
                    revision = raw_meta.get("default_branch")
                except GitHubError as exc:
                    conflicts.append(
                        f"Could not fetch metadata for '{repo_name}': {exc}"
                    )
        if revision is None:
            if len(conflicts) == conflicts_before:
                conflicts.append(f"Could not determine a branch for '{repo_name}'.")
            continue

        if (
            dep.status is MatchStatus.INFERRED
            and dep.matched_repository is not None
            and dep.matched_repository.owner.lower() != dt_repo.owner.lower()
        ):
            warnings.append(
                f"Inferred {dep.kind.label.lower()} dependency '{dep.target_path}' matched "
                f"repository '{repo_name}' under a different owner "
                f"('{dep.matched_repository.owner}') than the device tree; verify it is "
                "the intended source before syncing."
            )

        projects.append(
            ManifestProject(
                path=path,
                name=repo_name,
                revision=revision,
                kind=dep.kind,
                branch_source=source,
                status=dep.status.value,
                evidence=list(dep.evidence),
            )
        )

    # ------------------------------------------------ manual selection overrides
    if excluded:
        kept: list[ManifestProject] = []
        for project in projects:
            if project.path.lower() in excluded:
                warnings.append(
                    f"Excluded project '{project.path}' ({project.name}) by user request."
                )
            else:
                kept.append(project)
        projects = kept

    for path_key, repo_name in project_overrides.items():
        existing = next(
            (project for project in projects if project.path.lower() == path_key), None
        )
        path = existing.path if existing is not None else path_key
        repo_obj = repos_by_name.get(repo_name.lower())
        if repo_obj is None:
            try:
                raw_meta = client.get_repository(repo_name)
                repo_obj = Repository.from_api(raw_meta)
                repo_obj.kind = classify_repository(repo_obj.name, repo_obj.topics)
                repo_obj.rom_project = detect_rom_project(repo_obj.owner)
            except (GitHubError, KeyError, TypeError, ValueError) as exc:
                conflicts.append(
                    f"Could not load manually selected repository '{repo_name}': {exc}"
                )
                continue
            repos_by_name[repo_obj.full_name.lower()] = repo_obj
        revision, source = _resolve_branch(
            repo_obj, repo_name, overrides, selections, client, conflicts
        )
        if revision is None:
            continue
        if existing is not None:
            kind = existing.kind
        else:
            prefix_kind = dependency_kind_for_path(path)
            kind = (
                prefix_kind
                if prefix_kind is not DependencyKind.UNKNOWN
                else DependencyKind.UNKNOWN
            )
        new_project = ManifestProject(
            path=path,
            name=repo_name,
            revision=revision,
            kind=kind,
            branch_source=source,
            status="manual override",
            evidence=[f"Repository chosen manually via --project {path}={repo_name}"],
        )
        if existing is not None:
            projects[projects.index(existing)] = new_project
        else:
            projects.append(new_project)

    projects, path_conflicts = _validate_projects(projects)
    conflicts.extend(path_conflicts)

    if verify_branches:
        for project in projects:
            try:
                branches = client.get_branches(project.name)
            except GitHubError as exc:
                warnings.append(
                    f"Could not verify branch '{project.revision}' for "
                    f"'{project.name}': {exc}"
                )
                continue
            names = {
                item.get("name")
                for item in branches
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
            if names and project.revision not in names:
                conflicts.append(
                    f"Branch '{project.revision}' does not exist in repository "
                    f"'{project.name}'."
                )

    # Keep a deterministic, readable order: device tree, kernel, vendor, ...
    projects.sort(
        key=lambda project: (
            0 if project.status == "device tree" else 1,
            project.kind.order,
            project.path.lower(),
        )
    )

    return ManifestPlan(
        codename=code,
        device_tree=dt_full_name,
        device_tree_branch=dt_branch,
        rom_flavor=analysis.rom_flavor,
        projects=projects,
        conflicts=conflicts,
        warnings=warnings,
    )


def _resolve_branch(
    repo: Repository | None,
    full_name: str,
    overrides: dict[str, str],
    selections: SelectionStore | None,
    client: GitHubClient,
    conflicts: list[str],
) -> tuple[str | None, BranchSource]:
    key = full_name.lower()
    if key in overrides:
        return overrides[key], BranchSource.OVERRIDE
    if selections is not None:
        stored = selections.get(full_name)
        if stored:
            return stored, BranchSource.SELECTED
    if repo is not None and repo.default_branch:
        return repo.default_branch, BranchSource.DEFAULT
    try:
        meta = client.get_repository(full_name)
    except GitHubError as exc:
        conflicts.append(f"Could not fetch metadata for '{full_name}': {exc}")
        return None, BranchSource.DEFAULT
    branch = meta.get("default_branch")
    return (branch, BranchSource.DEFAULT) if branch else (None, BranchSource.DEFAULT)


def _validate_projects(
    projects: list[ManifestProject],
) -> tuple[list[ManifestProject], list[str]]:
    """Deduplicate exact entries and detect path/repository conflicts."""
    conflicts: list[str] = []
    accepted: list[ManifestProject] = []
    by_path: dict[str, ManifestProject] = {}
    by_name: dict[str, ManifestProject] = {}

    for project in projects:
        if not REPO_NAME_RE.fullmatch(project.name):
            conflicts.append(
                f"Invalid repository name '{project.name}' for path '{project.path}'."
            )
            continue
        if not _SAFE_PATH_RE.fullmatch(project.path) or ".." in project.path.split("/"):
            conflicts.append(
                f"Unsafe or invalid destination path '{project.path}' for '{project.name}'."
            )
            continue
        if not project.revision.strip():
            conflicts.append(f"Empty branch/revision for '{project.name}'.")
            continue

        path_key = project.path.lower()
        name_key = project.name.lower()

        existing_path = by_path.get(path_key)
        if existing_path is not None:
            if (
                existing_path.name.lower() == name_key
                and existing_path.revision == project.revision
            ):
                # Exact duplicate: merge sources and keep one entry.
                for item in project.evidence:
                    if item not in existing_path.evidence:
                        existing_path.evidence.append(item)
                continue
            conflicts.append(
                f"Conflicting repository path '{project.path}': claimed by "
                f"'{existing_path.name}' @ '{existing_path.revision}' and "
                f"'{project.name}' @ '{project.revision}'."
            )
            continue

        existing_name = by_name.get(name_key)
        if existing_name is not None:
            conflicts.append(
                f"Repository '{project.name}' is mapped to multiple paths: "
                f"'{existing_name.path}' and '{project.path}'."
            )
            continue

        by_path[path_key] = project
        by_name[name_key] = project
        accepted.append(project)

    return accepted, conflicts


def render_local_manifest(plan: ManifestPlan) -> str:
    """Render a Repo-compatible XML local manifest for a valid plan."""
    if plan.conflicts:
        raise ValueError("Cannot render manifest: plan has conflicts.")

    root = ET.Element("manifest")
    root.append(
        ET.Comment(
            f" Generated by DroidTree Researcher for {plan.codename}. "
            "Review before syncing. "
        )
    )
    ET.SubElement(root, "remote", {"name": REMOTE_NAME, "fetch": GITHUB_FETCH_URL})

    current_kind: DependencyKind | None = None
    for project in plan.projects:
        if project.kind is not current_kind:
            current_kind = project.kind
            root.append(ET.Comment(f" {project.kind.label} "))
        ET.SubElement(
            root,
            "project",
            {
                "path": project.path,
                "name": project.name,
                "remote": REMOTE_NAME,
                "revision": project.revision,
            },
        )

    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'


def save_manifest(
    plan: ManifestPlan, path: Path, *, force: bool = False
) -> ManifestWriteResult:
    """Write the manifest, refusing to overwrite a differing file without force."""
    xml = render_local_manifest(plan)
    existing: str | None = None
    if path.exists():
        existing = path.read_text(encoding="utf-8", errors="replace")
        if existing == xml:
            return ManifestWriteResult(
                status=ManifestWriteStatus.UNCHANGED, path=str(path)
            )
        if not force:
            diff = "\n".join(
                difflib.unified_diff(
                    existing.splitlines(),
                    xml.splitlines(),
                    fromfile=str(path),
                    tofile=f"{path} (new)",
                    lineterm="",
                )
            )
            return ManifestWriteResult(
                status=ManifestWriteStatus.REFUSED, path=str(path), diff=diff
            )

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(xml, encoding="utf-8")
    tmp.replace(path)
    diff = None
    if existing is not None:
        diff = "\n".join(
            difflib.unified_diff(
                existing.splitlines(),
                xml.splitlines(),
                fromfile=str(path),
                tofile=f"{path} (new)",
                lineterm="",
            )
        )
    return ManifestWriteResult(
        status=ManifestWriteStatus.WRITTEN, path=str(path), diff=diff
    )
