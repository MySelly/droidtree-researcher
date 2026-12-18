"""Load, save and apply persisted device configurations."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from pydantic import ValidationError

from droidtree.analyzers.dependency_detection import candidate_repository_names
from droidtree.analyzers.manifest_generation import build_manifest_plan
from droidtree.core.config import Settings
from droidtree.core.github import GitHubClient
from droidtree.models.branch import BranchInfo
from droidtree.models.dependency import DependencyKind, DependencyReport
from droidtree.models.manifest import ManifestPlan
from droidtree.models.menuconfig import (
    BranchChoice,
    ConfigProject,
    DeviceConfig,
    RepositoryCandidate,
)
from droidtree.models.repository import DiscoveryResult, RepoKind, Repository


def default_config_path(settings: Settings, codename: str) -> Path:
    return settings.data_dir / "configs" / f"{codename}.config.json"


def save_device_config(config: DeviceConfig, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(config.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(path)


def load_device_config(path: Path) -> DeviceConfig:
    if not path.exists():
        raise ValueError(f"Configuration file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return DeviceConfig.model_validate(data)
    except (OSError, ValueError, ValidationError) as exc:
        raise ValueError(f"Invalid configuration file '{path}': {exc}") from exc


def config_from_plan(plan: ManifestPlan) -> DeviceConfig:
    """Create a default configuration from an auto-generated manifest plan."""
    projects = [
        ConfigProject(
            path=project.path,
            repository=project.name,
            branch=project.revision,
            kind=project.kind,
            enabled=True,
            branch_source=project.branch_source.value,
        )
        for project in plan.projects
        if project.status != "device tree"
    ]
    return DeviceConfig(
        codename=plan.codename,
        device_tree=plan.device_tree,
        device_tree_branch=plan.device_tree_branch or None,
        projects=projects,
    )


def merge_config_with_overrides(
    config: DeviceConfig | None,
    codename: str,
    *,
    device_tree: str | None,
    branch_overrides: dict[str, str],
    project_overrides: dict[str, str],
    exclude_paths: list[str],
) -> tuple[str | None, dict[str, str], dict[str, str], list[str]]:
    """Merge explicit CLI overrides on top of a saved device configuration."""
    if config is None:
        return device_tree, branch_overrides, project_overrides, list(exclude_paths)
    if config.codename.lower() != codename.lower():
        raise ValueError(
            f"Configuration file is for codename '{config.codename}', not '{codename}'."
        )
    merged_device_tree = device_tree or config.device_tree
    merged_branch = {**config.branch_overrides(), **branch_overrides}
    merged_project = {**config.project_overrides(), **project_overrides}
    merged_exclude = list(dict.fromkeys([*config.exclude_paths(), *exclude_paths]))
    return merged_device_tree, merged_branch, merged_project, merged_exclude


def apply_config_to_plan(
    config: DeviceConfig,
    client: GitHubClient,
    discovery: DiscoveryResult,
    *,
    verify_branches: bool = False,
) -> ManifestPlan:
    """Build a manifest plan using the selections stored in ``config``."""
    return build_manifest_plan(
        config.codename,
        client,
        discovery,
        device_tree=config.device_tree,
        branch_overrides=config.branch_overrides(),
        project_overrides=config.project_overrides(),
        exclude_paths=config.exclude_paths(),
        verify_branches=verify_branches,
    )


# ------------------------------------------------------------ menu helpers


def _repo_detail(repo: Repository | None) -> str:
    if repo is None:
        return ""
    parts: list[str] = []
    if repo.evaluation is not None:
        parts.append(
            f"{repo.evaluation.classification.short_label}, {repo.evaluation.confidence}"
        )
    if repo.archived:
        parts.append("archived")
    return ", ".join(parts)


def build_device_tree_candidates(
    repositories: list[Repository],
    current: str,
    current_branch: str | None,
) -> list[RepositoryCandidate]:
    """Discoverable device tree repositories with the current one first."""
    candidates: list[RepositoryCandidate] = []
    seen: set[str] = set()
    for repo in repositories:
        if repo.kind is not RepoKind.DEVICE_TREE and repo.full_name.lower() != current.lower():
            continue
        if repo.full_name.lower() in seen:
            continue
        seen.add(repo.full_name.lower())
        candidates.append(
            RepositoryCandidate(
                full_name=repo.full_name,
                default_branch=repo.default_branch
                or (current_branch if repo.full_name.lower() == current.lower() else None),
                detail=_repo_detail(repo),
            )
        )
    if current.lower() not in seen:
        candidates.insert(
            0,
            RepositoryCandidate(
                full_name=current, default_branch=current_branch, detail="configured"
            ),
        )
    return candidates


def build_project_candidates(
    plan: ManifestPlan,
    dependency_report: DependencyReport | None,
    repositories: list[Repository],
    codename: str,
) -> dict[str, list[RepositoryCandidate]]:
    """Candidate repositories per dependency destination path."""
    index_full = {repo.full_name.lower(): repo for repo in repositories}
    index_name: dict[str, list[Repository]] = defaultdict(list)
    for repo in repositories:
        index_name[repo.name.lower()].append(repo)

    dependencies = dependency_report.dependencies if dependency_report else []
    result: dict[str, list[RepositoryCandidate]] = {}

    for project in plan.projects:
        if project.status == "device tree":
            continue
        ordered: list[str] = []
        seen: set[str] = set()

        def add_full_name(full_name: str | None) -> None:
            if full_name and full_name.lower() not in seen:
                seen.add(full_name.lower())
                ordered.append(full_name)

        add_full_name(project.name)
        dependency = next(
            (
                dep
                for dep in dependencies
                if dep.kind is project.kind
                and dep.target_path
                and dep.target_path.lower() == project.path.lower()
            ),
            None,
        )
        if dependency is not None:
            add_full_name(dependency.repository)
            if dependency.matched_repository is not None:
                add_full_name(dependency.matched_repository.full_name)
            for other in dependency.other_matches:
                add_full_name(other)

        if project.path:
            for candidate_name in candidate_repository_names(
                project.kind, project.path, codename
            ):
                for repo in index_name.get(candidate_name.lower(), []):
                    add_full_name(repo.full_name)

        kind_preference = {
            DependencyKind.KERNEL: RepoKind.KERNEL,
            DependencyKind.VENDOR: RepoKind.VENDOR,
            DependencyKind.DEVICE: RepoKind.DEVICE_TREE,
        }.get(project.kind)
        if kind_preference is not None:
            for repo in repositories:
                if repo.kind is kind_preference:
                    add_full_name(repo.full_name)

        candidates: list[RepositoryCandidate] = []
        for full_name in ordered:
            repo_obj = index_full.get(full_name.lower())
            is_current = full_name.lower() == project.name.lower()
            candidates.append(
                RepositoryCandidate(
                    full_name=full_name,
                    default_branch=(
                        repo_obj.default_branch
                        if repo_obj is not None and repo_obj.default_branch
                        else (project.revision if is_current else None)
                    ),
                    detail=_repo_detail(repo_obj) or ("current" if is_current else ""),
                )
            )
        result[project.path.lower()] = candidates
    return result


def format_branch_label(branch: BranchInfo) -> str:
    """Compact label for a branch choice: Android version, date and subject."""
    parts: list[str] = []
    if branch.android_version is not None:
        parts.append(f"Android {branch.android_version}")
    if branch.last_commit_at is not None:
        parts.append(branch.last_commit_at.strftime("%Y-%m-%d"))
    if branch.last_commit_subject:
        subject = branch.last_commit_subject
        parts.append(subject[:48] + ("…" if len(subject) > 48 else ""))
    return f"({', '.join(parts)})" if parts else ""


def format_dependency_rows(dependency_report: DependencyReport | None) -> list[str]:
    """Read-only rows for the dependency report submenu."""
    if dependency_report is None:
        return ["No dependency report available."]
    rows: list[str] = []
    for dep in dependency_report.dependencies:
        target = dep.target_path or dep.repository or "?"
        matched = (
            dep.matched_repository.full_name
            if dep.matched_repository is not None
            else (dep.suggested_repository or "—")
        )
        line = f"[{dep.kind.label}] [{dep.status.short_label}] {target} → {matched}"
        rows.append(line)
    return rows or ["No dependencies detected."]


def make_branch_choices(branches: list[BranchInfo]) -> list[BranchChoice]:
    return [
        BranchChoice(name=branch.name, label=format_branch_label(branch))
        for branch in branches
    ]
