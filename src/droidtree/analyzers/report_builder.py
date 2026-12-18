"""Assemble a complete ResearchReport from all analysis stages."""

from __future__ import annotations

from datetime import datetime, timezone

from droidtree.analyzers.dependency_detection import detect_dependencies
from droidtree.analyzers.manifest_generation import build_manifest_plan
from droidtree.analyzers.repository_analysis import analyze_repository
from droidtree.analyzers.rom_research import research_roms
from droidtree.analyzers.version_detection import detect_android_version
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.core.roms import OfficialSupportChecker
from droidtree.core.selections import SelectionStore
from droidtree.models.analysis import RepositoryAnalysis
from droidtree.models.dependency import (
    DependencyKind,
    DependencyReport,
    MatchStatus,
)
from droidtree.models.evaluation import RepoClassification
from droidtree.models.report import (
    CompatibilityIssue,
    ResearchReport,
    SelectedRepository,
)
from droidtree.models.repository import (
    DeviceInfo,
    DiscoveryResult,
    RepoKind,
    Repository,
)
from droidtree.models.rom import RomSupportStatus
from droidtree.models.version import MaintenanceStatus, VersionReport


def build_research_report(
    codename: str,
    client: GitHubClient,
    discovery: DiscoveryResult,
    *,
    device_tree: str | None = None,
    branch_overrides: dict[str, str] | None = None,
    selections: SelectionStore | None = None,
    project_overrides: dict[str, str] | None = None,
    exclude_paths: list[str] | None = None,
    checker: OfficialSupportChecker | None = None,
    check_official: bool = True,
    now: datetime | None = None,
) -> ResearchReport:
    """Run selection, analysis, dependency, version and ROM research."""
    now = now or datetime.now(timezone.utc)
    issues: list[CompatibilityIssue] = []
    code = codename.strip()
    if not code:
        raise ValueError("Codename must not be empty")

    repos_by_name = {repo.full_name.lower(): repo for repo in discovery.repositories}
    for error in discovery.errors:
        issues.append(CompatibilityIssue(severity="warning", category="discovery", message=error))
    if discovery.fatal_error:
        issues.append(
            CompatibilityIssue(
                severity="error",
                category="discovery",
                message=discovery.fatal_error,
            )
        )

    try:
        plan = build_manifest_plan(
            code,
            client,
            discovery,
            device_tree=device_tree,
            branch_overrides=branch_overrides,
            selections=selections,
            project_overrides=project_overrides,
            exclude_paths=exclude_paths,
            verify_branches=False,
        )
    except (ValueError, GitHubError) as exc:
        raise ValueError(str(exc)) from exc

    for conflict in plan.conflicts:
        issues.append(
            CompatibilityIssue(severity="error", category="manifest", message=conflict)
        )
    for warning in plan.warnings:
        issues.append(
            CompatibilityIssue(severity="warning", category="selection", message=warning)
        )

    dt_name = plan.device_tree
    dt_branch = plan.device_tree_branch or None

    analysis: RepositoryAnalysis | None = None
    version_report: VersionReport | None = None
    dependencies: DependencyReport | None = None
    if dt_name:
        try:
            analysis = analyze_repository(dt_name, client, branch=dt_branch)
        except GitHubError as exc:
            issues.append(
                CompatibilityIssue(
                    severity="warning",
                    category="analysis",
                    message=f"Could not analyze device tree '{dt_name}': {exc}",
                )
            )
        if dt_branch:
            try:
                version_report = detect_android_version(
                    dt_name, client, branch=dt_branch, max_branch_lookups=5
                )
            except GitHubError as exc:
                issues.append(
                    CompatibilityIssue(
                        severity="warning",
                        category="version",
                        message=f"Could not detect Android version for '{dt_name}': {exc}",
                    )
                )
        try:
            dependencies = detect_dependencies(
                dt_name,
                client,
                branch=dt_branch,
                analysis=analysis,
                discovered=discovery.repositories,
                codename=plan.codename or code,
            )
        except GitHubError as exc:
            issues.append(
                CompatibilityIssue(
                    severity="warning",
                    category="dependency",
                    message=f"Could not detect dependencies for '{dt_name}': {exc}",
                )
            )

    # ----------------------------------------------------- selected repositories
    selected: list[SelectedRepository] = []
    for project in plan.projects:
        repo_obj = repos_by_name.get(project.name.lower())
        if repo_obj is None:
            try:
                raw = client.get_repository(project.name)
                repo_obj = Repository.from_api(raw)
            except (GitHubError, KeyError, TypeError, ValueError) as exc:
                issues.append(
                    CompatibilityIssue(
                        severity="warning",
                        category="selection",
                        message=f"Could not load metadata for '{project.name}': {exc}",
                    )
                )
                continue
        if project.name.lower() == dt_name.lower():
            selected.append(
                SelectedRepository(
                    role=DependencyKind.DEVICE,
                    repository=repo_obj,
                    branch=project.revision,
                    branch_source=project.branch_source.value,
                    dependency_status="device tree",
                    analysis=analysis,
                    version=version_report,
                    evidence=list(project.evidence),
                )
            )
            continue

        repo_analysis: RepositoryAnalysis | None = None
        if project.kind in (DependencyKind.KERNEL, DependencyKind.VENDOR):
            try:
                repo_analysis = analyze_repository(
                    project.name, client, branch=project.revision
                )
            except GitHubError:
                repo_analysis = None
        selected.append(
            SelectedRepository(
                role=project.kind,
                repository=repo_obj,
                branch=project.revision,
                branch_source=project.branch_source.value,
                dependency_status=project.status,
                analysis=repo_analysis,
                evidence=list(project.evidence),
            )
        )

    # ------------------------------------------------------------ ROM research
    rom_report = research_roms(
        plan.codename or code,
        discovery.repositories,
        checker=checker,
        check_official=bool(check_official and checker is not None),
    )

    # ------------------------------------------------------ compatibility issues
    unresolved: list[str] = []
    if dependencies is not None:
        for dep in dependencies.dependencies:
            if dep.status is MatchStatus.UNRESOLVED:
                target = dep.target_path or dep.repository or "unknown"
                hint = (
                    f" (suggested: {dep.suggested_repository})"
                    if dep.suggested_repository
                    else ""
                )
                label = f"{dep.kind.label}: {target}{hint}"
                unresolved.append(label)
                issues.append(
                    CompatibilityIssue(
                        severity="warning",
                        category="dependency",
                        message=f"Unresolved dependency — {label}",
                    )
                )
            elif dep.status is MatchStatus.INFERRED and dep.matched_repository is not None:
                issues.append(
                    CompatibilityIssue(
                        severity="info",
                        category="dependency",
                        message=(
                            f"Inferred match: {dep.kind.label} '{dep.target_path}' → "
                            f"'{dep.matched_repository.full_name}' (verify manually)."
                        ),
                    )
                )
            elif dep.status is MatchStatus.INFERRED:
                issues.append(
                    CompatibilityIssue(
                        severity="warning",
                        category="dependency",
                        message=f"Inferred dependency without verified match: {dep.target_path}",
                    )
                )

        if dt_name and not any(
            dep.kind is DependencyKind.KERNEL
            for dep in dependencies.dependencies
            if dep.status is not MatchStatus.UNRESOLVED
        ):
            issues.append(
                CompatibilityIssue(
                    severity="warning",
                    category="dependency",
                    message=(
                        "No verified or inferred kernel dependency was found; "
                        "the kernel source may need to be added manually."
                    ),
                )
            )

    if version_report is not None:
        if version_report.outdated and version_report.last_maintained_version is not None:
            issues.append(
                CompatibilityIssue(
                    severity="warning",
                    category="android_version",
                    message=(
                        f"Device tree is outdated: last maintained for Android "
                        f"{version_report.last_maintained_version}; no verified Android "
                        f"{version_report.last_maintained_version + 1} or newer support detected."
                    ),
                )
            )
        if version_report.status is MaintenanceStatus.ABANDONED:
            issues.append(
                CompatibilityIssue(
                    severity="warning",
                    category="maintenance",
                    message=version_report.status_reason,
                )
            )
        elif version_report.status is MaintenanceStatus.STALE:
            issues.append(
                CompatibilityIssue(
                    severity="info",
                    category="maintenance",
                    message=version_report.status_reason,
                )
            )

    dt_entry = next(
        (item for item in selected if item.dependency_status == "device tree"), None
    )
    if dt_entry is not None and dt_entry.repository.evaluation is not None:
        evaluation = dt_entry.repository.evaluation
        if evaluation.classification in (
            RepoClassification.PERSONAL,
            RepoClassification.UNVERIFIED,
        ):
            issues.append(
                CompatibilityIssue(
                    severity="warning",
                    category="trust",
                    message=(
                        f"Selected device tree is classified '{evaluation.classification.label}' "
                        f"with confidence {evaluation.confidence}/100: "
                        f"{evaluation.classification_reason}"
                    ),
                )
            )

    if analysis is not None and analysis.rom_flavor:
        rom_item = next(
            (item for item in rom_report.roms if item.rom.lower() == analysis.rom_flavor.lower()),
            None,
        )
        if rom_item is not None:
            if rom_item.support_status is RomSupportStatus.OFFICIAL_VERIFIED:
                issues.append(
                    CompatibilityIssue(
                        severity="info",
                        category="rom",
                        message=(
                            f"Device tree targets {analysis.rom_flavor}, and official support "
                            f"for '{plan.codename or code}' is verified."
                        ),
                    )
                )
            else:
                issues.append(
                    CompatibilityIssue(
                        severity="warning",
                        category="rom",
                        message=(
                            f"Device tree targets {analysis.rom_flavor}, but official support "
                            f"could not be verified ({rom_item.support_status.label})."
                        ),
                    )
                )

    # --------------------------------------------------------------- device info
    device = discovery.device.model_copy()
    if analysis is not None and analysis.manufacturer:
        device = DeviceInfo(
            codename=analysis.codename or device.codename,
            manufacturer=analysis.manufacturer,
            manufacturer_inferred=False,
            evidence=[
                *device.evidence,
                f"PRODUCT_MANUFACTURER := {analysis.manufacturer} (from device tree build files)",
            ],
        )
    elif analysis is not None and analysis.codename:
        device = device.model_copy(update={"codename": analysis.codename})

    verified = sum(1 for item in rom_report.roms if item.support_status is RomSupportStatus.OFFICIAL_VERIFIED)
    error_count = sum(1 for issue in issues if issue.severity == "error")
    warning_count = sum(1 for issue in issues if issue.severity == "warning")
    version_text = (
        f"Android {version_report.android_version}"
        if version_report is not None and version_report.android_version is not None
        else "unknown Android version"
    )
    summary = (
        f"Device '{plan.codename or code}'"
        + (f" ({device.manufacturer})" if device.manufacturer else "")
        + f": device tree '{dt_name}' targets {version_text}; "
        f"{len(plan.projects)} selected project(s); "
        f"{len(unresolved)} unresolved dependencies; "
        f"{verified} ROM(s) with verified official support; "
        f"{len(issues)} issue(s) ({error_count} error, {warning_count} warning)."
    )

    return ResearchReport(
        generated_at=now,
        codename=plan.codename or code,
        device=device,
        rom_flavor=analysis.rom_flavor if analysis is not None else None,
        summary=summary,
        repositories=discovery.repositories,
        selected_repositories=selected,
        dependencies=dependencies,
        roms=rom_report,
        issues=issues,
        unresolved_dependencies=unresolved,
    )
