"""Rich console renderers for the DroidTree CLI.

Keeping display code separate from Typer command definitions keeps both files
small and lets HTML rendering reuse the same model helpers later.
"""

from __future__ import annotations

from datetime import datetime

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from droidtree.models.analysis import RepositoryAnalysis
from droidtree.models.branch import BranchListing
from droidtree.models.clone import CloneAction, ClonePlan
from droidtree.models.dependency import DependencyReport, MatchStatus
from droidtree.models.evaluation import RepoClassification
from droidtree.models.manifest import ManifestPlan
from droidtree.models.repository import DiscoveryResult, RepoKind, Repository
from droidtree.models.rom import RomResearchReport, RomSupportStatus
from droidtree.models.sync import PathAction, SyncInspection
from droidtree.models.version import EvidenceLevel, MaintenanceStatus, VersionReport

console = Console()

_CLASS_STYLES = {
    RepoClassification.OFFICIAL: "green",
    RepoClassification.COMMUNITY: "cyan",
    RepoClassification.PERSONAL: "yellow",
    RepoClassification.UNVERIFIED: "red",
}
_STATUS_STYLES = {
    MaintenanceStatus.ACTIVE: "green",
    MaintenanceStatus.STALE: "yellow",
    MaintenanceStatus.ABANDONED: "red",
    MaintenanceStatus.UNKNOWN: "dim",
}
_EVIDENCE_STYLES = {
    EvidenceLevel.VERIFIED: "green",
    EvidenceLevel.INFERRED_BRANCH: "cyan",
    EvidenceLevel.INFERRED_BUILD_FILE: "yellow",
    EvidenceLevel.ESTIMATED: "magenta",
}
_DEPENDENCY_STATUS_STYLES = {
    MatchStatus.VERIFIED: "green",
    MatchStatus.INFERRED: "cyan",
    MatchStatus.UNRESOLVED: "red",
    MatchStatus.PLATFORM_PROVIDED: "blue",
}


def fmt_value(value: object | None) -> str:
    if value is None or value == "" or value == []:
        return "[dim]—[/dim]"
    if isinstance(value, list):
        return escape(", ".join(str(item) for item in value))
    return escape(str(value))


def render_analysis(analysis: RepositoryAnalysis) -> None:
    files = f"{len(analysis.files_fetched)} fetched"
    if analysis.files_fetched:
        files += f" ({', '.join(analysis.files_fetched)})"

    identity = [
        f"Repository: [bold]{escape(analysis.repository)}[/bold]",
        f"Branch: [bold]{escape(analysis.branch)}[/bold]",
        f"Files analyzed: {escape(files)}",
        f"Codename: {fmt_value(analysis.codename)}",
        f"Manufacturer: {fmt_value(analysis.manufacturer)}",
        f"Brand: {fmt_value(analysis.brand)}",
        f"Model: {fmt_value(analysis.model)}",
        f"Product name: {fmt_value(analysis.product_name)}",
        f"Characteristics: {fmt_value(analysis.characteristics)}",
        f"Lunch targets: {fmt_value(analysis.lunch_targets)}",
    ]
    console.print(Panel("\n".join(identity), title="Device / Product", expand=False))

    arch = analysis.target_arch
    if arch and analysis.target_arch_variant:
        arch_text = f"{escape(arch)} ({escape(analysis.target_arch_variant)})"
    else:
        arch_text = fmt_value(arch)

    platform = [
        f"SoC platform: {fmt_value(analysis.soc_platform)}",
        f"SoC GPU platform: {fmt_value(analysis.soc_platform_gpu)}",
        f"Target architecture: {arch_text}",
        f"Secondary architecture: {fmt_value(analysis.secondary_arch)}",
        f"ABIs: {fmt_value(analysis.abis)}",
    ]
    console.print(Panel("\n".join(platform), title="Platform", expand=False))

    kernel = [
        f"Kernel source reference: {fmt_value(analysis.kernel_source)}",
        f"Kernel configs: {fmt_value(analysis.kernel_configs)}",
        f"Kernel clang version: {fmt_value(analysis.kernel_clang_version)}",
        f"Kernel image name: {fmt_value(analysis.kernel_image_name)}",
    ]
    if analysis.kernel_version:
        release = (
            f" ({escape(analysis.kernel_release_name)})" if analysis.kernel_release_name else ""
        )
        kernel.append(f"Kernel version (from Makefile): [bold]{escape(analysis.kernel_version)}[/bold]{release}")
    console.print(Panel("\n".join(kernel), title="Kernel", expand=False))

    rom_lines = [f"ROM flavor: {fmt_value(analysis.rom_flavor)}"]
    if analysis.rom_evidence:
        rom_lines.append("ROM evidence:")
        rom_lines.extend(f"  - {escape(item)}" for item in analysis.rom_evidence)
    rom_lines.append(f"Inherited product makefiles: {fmt_value(analysis.inherit_product)}")
    rom_lines.append(f"Shipping API level: {fmt_value(analysis.shipping_api_level)}")
    rom_lines.append(f"Proprietary files listed: {fmt_value(analysis.proprietary_file_count)}")
    rom_lines.append(f"Proprietary path prefixes: {fmt_value(analysis.proprietary_path_prefixes)}")
    console.print(Panel("\n".join(rom_lines), title="ROM / Vendor", expand=False))

    def _module_summary(count: int, names: list[str]) -> str:
        if count == 0 and not names:
            return "[dim]—[/dim]"
        shown = ", ".join(escape(name) for name in names[:15])
        suffix = f" (+{count - 15} more)" if count > 15 else ""
        return f"{count}: {shown}{suffix}"

    modules = [
        f"Android.bp modules: {_module_summary(analysis.android_bp_module_count, analysis.android_bp_modules)}",
        f"Soong namespace declared: {'yes' if analysis.soong_namespace else 'no'}",
        f"Android.mk modules: {_module_summary(analysis.android_mk_module_count, analysis.android_mk_modules)}",
    ]
    console.print(Panel("\n".join(modules), title="Modules", expand=False))

    if analysis.notes:
        console.print(
            Panel(
                "\n".join(f"- {escape(note)}" for note in analysis.notes),
                title="Analysis Notes",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )


def render_branch_listing(listing: BranchListing) -> None:
    selection = (
        f"[green]{escape(listing.stored_selection)}[/green]"
        if listing.stored_selection
        else "[dim]none[/dim]"
    )
    lines = [
        f"Repository: [bold]{escape(listing.repository)}[/bold]",
        f"Default branch: {fmt_value(listing.default_branch)}",
        f"Total branches: {listing.total_branches}",
        f"Saved selection: {selection}",
    ]
    console.print(Panel("\n".join(lines), title="Branch Selection", expand=False))

    table = Table(title="Available Branches", title_justify="left")
    table.add_column("#", justify="right")
    table.add_column("Branch", no_wrap=True)
    table.add_column("Android Version", no_wrap=True)
    table.add_column("Last Commit", no_wrap=True)
    table.add_column("Last Commit Subject", overflow="fold")
    for index, info in enumerate(listing.branches, start=1):
        name = escape(info.name)
        tags: list[str] = []
        if info.is_default:
            tags.append("default")
        if listing.stored_selection == info.name:
            tags.append("selected")
        if tags:
            name += f" [dim]({', '.join(tags)})[/dim]"
        version = (
            f"Android {info.android_version}" if info.android_version else "[dim]—[/dim]"
        )
        if info.last_commit_at is not None:
            last_commit = info.last_commit_at.strftime("%Y-%m-%d")
        elif info.commit_lookup_skipped:
            last_commit = f"[dim]{escape(info.commit_lookup_skipped)}[/dim]"
        else:
            last_commit = "[dim]—[/dim]"
        subject = (
            escape(info.last_commit_subject) if info.last_commit_subject else "[dim]—[/dim]"
        )
        table.add_row(str(index), name, version, last_commit, subject)
    console.print(table)

    if listing.notes:
        console.print(
            Panel(
                "\n".join(f"- {escape(note)}" for note in listing.notes),
                title="Notes",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )


def render_dependency_report(report: DependencyReport) -> None:
    dep_files = ", ".join(report.dependency_files) if report.dependency_files else "none found"
    if report.searched_codename is not None:
        discovery_line = (
            f"searched codename '{escape(report.searched_codename)}' — "
            f"{report.discovery_repository_count or 0} repositories compared"
        )
    else:
        discovery_line = "GitHub discovery skipped or unavailable"

    lines = [
        f"Repository: [bold]{escape(report.repository)}[/bold]",
        f"Branch: [bold]{escape(report.branch)}[/bold]",
        f"Codename: {fmt_value(report.codename)}",
        f"ROM flavor: {fmt_value(report.rom_flavor)}",
        f"Dependency files parsed: {escape(dep_files)}",
        f"Build files scanned: {len(report.scanned_files)}",
        f"Repository matching: {discovery_line}",
    ]
    console.print(Panel("\n".join(lines), title="Dependencies", expand=False))

    if report.dependencies:
        table = Table(title="Detected Dependencies", title_justify="left")
        table.add_column("Kind", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        table.add_column("Target path / Reference", overflow="fold")
        table.add_column("Matched / suggested repository", overflow="fold")
        table.add_column("Evidence", overflow="fold")

        for dep in report.dependencies:
            status_style = _DEPENDENCY_STATUS_STYLES[dep.status]
            status_cell = f"[{status_style}]{dep.status.label}[/{status_style}]"

            target_lines: list[str] = []
            if dep.target_path:
                target_lines.append(escape(dep.target_path))
            if dep.repository:
                target_lines.append(f"repo: {escape(dep.repository)}")
            target_cell = "\n".join(target_lines) if target_lines else "[dim]—[/dim]"

            matched_lines: list[str] = []
            if dep.matched_repository is not None:
                matched = dep.matched_repository
                label = escape(matched.full_name)
                if matched.evaluation is not None:
                    cls_style = _CLASS_STYLES[matched.evaluation.classification]
                    label += (
                        f" [dim][[/dim][{cls_style}]{matched.evaluation.classification.short_label}"
                        f"[/{cls_style}], {matched.evaluation.confidence}[dim]][/dim]"
                    )
                matched_lines.append(label)
            elif dep.suggested_repository:
                matched_lines.append(
                    f"[dim]suggested: {escape(dep.suggested_repository)}[/dim]"
                )
            if dep.other_matches:
                shown = dep.other_matches[:5]
                extra = len(dep.other_matches) - len(shown)
                suffix = f" (+{extra} more)" if extra > 0 else ""
                matched_lines.append(
                    "[dim]other matches: " + escape(", ".join(shown)) + escape(suffix) + "[/dim]"
                )
            matched_cell = "\n".join(matched_lines) if matched_lines else "[dim]—[/dim]"

            evidence_lines = []
            if dep.sources:
                evidence_lines.append(f"[dim]{escape(', '.join(dep.sources))}[/dim]")
            evidence_lines.extend(escape(item) for item in dep.evidence)
            evidence_cell = "\n".join(evidence_lines) if evidence_lines else "[dim]—[/dim]"

            table.add_row(
                escape(dep.kind.label),
                status_cell,
                target_cell,
                matched_cell,
                evidence_cell,
            )
        console.print(table)
    else:
        console.print("[yellow]No dependencies detected in the inspected files.[/yellow]")

    if report.notes:
        console.print(
            Panel(
                "\n".join(f"- {escape(note)}" for note in report.notes),
                title="Notes",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )
    console.print(Panel(escape(report.summary), title="Summary", border_style="cyan", expand=False))


def render_version_report(report: VersionReport) -> None:
    lines = [f"Repository: [bold]{escape(report.repository)}[/bold]"]
    default_tag = " (default)" if report.selected_branch == report.default_branch else ""
    lines.append(f"Selected branch: [bold]{escape(report.selected_branch)}[/bold]{default_tag}")

    if report.android_version is not None and report.evidence_level is not None:
        style = _EVIDENCE_STYLES[report.evidence_level]
        target = (
            f"[bold]Android {report.android_version}[/bold] — "
            f"[{style}]{report.evidence_level.label}[/{style}]"
        )
    else:
        target = "[yellow]Could not determine[/yellow]"
    lines.append(f"Target Android version: {target}")

    if report.latest_branch_android_version is not None:
        lines.append(
            f"Latest Android version across branches: Android {report.latest_branch_android_version}"
        )

    if report.last_maintained_version is not None:
        when = (
            f" (last commit {report.last_maintained_at.strftime('%Y-%m-%d')})"
            if report.last_maintained_at
            else ""
        )
        lines.append(f"Last maintained: Android {report.last_maintained_version}{when}")

    status_style = _STATUS_STYLES[report.status]
    lines.append(
        f"Maintenance status: [{status_style}]{report.status.label}[/{status_style}] — "
        f"{escape(report.status_reason)}"
    )
    if report.outdated:
        lines.append(
            f"Outdated: [yellow]yes[/yellow] — {escape(report.outdated_reason or '')}"
        )
    else:
        lines.append("Outdated: no" if report.latest_branch_android_version is not None else "Outdated: unknown")

    if report.last_commit_at is not None:
        subject = escape(report.last_commit_subject) if report.last_commit_subject else ""
        lines.append(
            f"Last commit on selected branch: {report.last_commit_at.strftime('%Y-%m-%d')}"
            + (f" — {subject}" if subject else "")
        )
    console.print(Panel("\n".join(lines), title="Version Assessment", expand=False))

    table = Table(title="Branches", title_justify="left")
    table.add_column("Branch", no_wrap=True)
    table.add_column("Android Version", no_wrap=True)
    table.add_column("Version Evidence", overflow="fold")
    table.add_column("Last Commit", no_wrap=True)
    table.add_column("Last Commit Subject", overflow="fold")
    for info in report.branches:
        name = escape(info.name) + (" [dim](default)[/dim]" if info.is_default else "")
        version = f"Android {info.android_version}" if info.android_version else "[dim]—[/dim]"
        evidence = (
            escape(info.branch_inference) if info.branch_inference else "[dim]—[/dim]"
        )
        if info.last_commit_at is not None:
            last_commit = info.last_commit_at.strftime("%Y-%m-%d")
        elif info.commit_lookup_skipped:
            last_commit = f"[dim]{escape(info.commit_lookup_skipped)}[/dim]"
        else:
            last_commit = "[dim]—[/dim]"
        subject = (
            escape(info.last_commit_subject) if info.last_commit_subject else "[dim]—[/dim]"
        )
        table.add_row(name, version, evidence, last_commit, subject)
    console.print(table)

    if report.evidences:
        evidence_lines: list[str] = []
        for evidence in report.evidences:
            style = _EVIDENCE_STYLES[evidence.level]
            version = (
                f"Android {evidence.android_version} — " if evidence.android_version else ""
            )
            evidence_lines.append(
                f"[{style}]{evidence.level.label}[/{style}] ({escape(evidence.source)}): "
                f"{version}{escape(evidence.detail)}"
            )
        console.print(
            Panel("\n".join(evidence_lines), title="Evidence", title_align="left", expand=False)
        )

    all_notes = []
    if report.shipping_api_note:
        all_notes.append(report.shipping_api_note)
    all_notes.extend(report.notes)
    if all_notes:
        console.print(
            Panel(
                "\n".join(f"- {escape(note)}" for note in all_notes),
                title="Notes",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )

    console.print(Panel(escape(report.summary), title="Summary", border_style="cyan", expand=False))


def render_discovery(result: DiscoveryResult, *, explain: bool = False) -> None:
    device = result.device
    lines = [f"Codename: [bold]{escape(device.codename)}[/bold]"]
    if device.manufacturer:
        lines.append(
            f"Manufacturer (inferred from repo names): [bold]{escape(device.manufacturer)}[/bold]"
        )
    else:
        lines.append("Manufacturer: not determined from repository names")
    lines.append(f"Repositories found: {len(result.repositories)}")
    console.print(Panel("\n".join(lines), title="Device", expand=False))

    if result.errors:
        console.print(
            Panel(
                "\n".join(f"- {escape(err)}" for err in result.errors),
                title="Warnings",
                border_style="yellow",
                expand=False,
            )
        )

    if not result.repositories:
        console.print("[yellow]No repositories found.[/yellow]")
        return

    for kind in RepoKind:
        repos = result.by_kind(kind)
        if not repos:
            continue
        if kind is RepoKind.OTHER:
            # Repos that could not be classified by name/topics may still be ROM
            # sources hosted under known ROM organisations.
            rom_repos = [r for r in repos if r.rom_project]
            plain = [r for r in repos if not r.rom_project]
            if rom_repos:
                _print_repo_table(f"Other — hosted by ROM organisations ({len(rom_repos)})", rom_repos)
            if plain:
                _print_repo_table(f"Other / unclassified ({len(plain)})", plain)
        else:
            _print_repo_table(f"{kind.label} ({len(repos)})", repos)

    console.print(
        "[dim]Confidence is a heuristic from repository metadata, not a guarantee of safety. "
        "Use --explain for the reasons behind each classification and score.[/dim]"
    )
    if explain:
        for repo in result.repositories:
            _print_explanation(repo)


def _print_repo_table(title: str, repos: list[Repository]) -> None:
    table = Table(title=title, title_justify="left", show_lines=False)
    table.add_column("Repository", no_wrap=True)
    table.add_column("ROM", no_wrap=True)
    table.add_column("Class", no_wrap=True)
    table.add_column("Score", justify="right")
    table.add_column("Stars", justify="right")
    table.add_column("Forks", justify="right")
    table.add_column("Updated", no_wrap=True)
    table.add_column("Description", overflow="fold")

    for repo in repos:
        name = escape(repo.full_name)
        if repo.archived:
            name += " [dim](archived)[/dim]"
        if repo.is_fork:
            name += " [dim](fork)[/dim]"
        description = escape(repo.description) if repo.description else "[dim]—[/dim]"
        cls_cell, score_cell = _evaluation_cells(repo)
        table.add_row(
            name,
            escape(repo.rom_project) if repo.rom_project else "[dim]—[/dim]",
            cls_cell,
            score_cell,
            str(repo.stars),
            str(repo.forks),
            _format_date(repo.updated_at),
            description,
        )
    console.print(table)


def _evaluation_cells(repo: Repository) -> tuple[str, str]:
    evaluation = repo.evaluation
    if evaluation is None:
        return "[dim]—[/dim]", "[dim]—[/dim]"
    style = _CLASS_STYLES[evaluation.classification]
    return (
        f"[{style}]{evaluation.classification.short_label}[/{style}]",
        f"[{style}]{evaluation.confidence}[/{style}]",
    )


def _print_explanation(repo: Repository) -> None:
    evaluation = repo.evaluation
    if evaluation is None:
        return
    style = _CLASS_STYLES[evaluation.classification]
    lines = [
        f"[bold]Why:[/bold] {escape(evaluation.classification_reason)}",
        "[bold]Score factors:[/bold]",
    ]
    for factor in evaluation.factors:
        sign = f"{factor.points:+d}" if factor.points else " 0"
        lines.append(f"  [bold]{sign:>3}[/bold]  {escape(factor.label)} — {escape(factor.detail)}")
    total = sum(f.points for f in evaluation.factors)
    clamped = max(0, min(100, total))
    lines.append(f"Total: {total} → confidence {clamped}/100 (clamped to 0–100)")
    console.print(
        Panel(
            "\n".join(lines),
            title=(
                f"{escape(repo.full_name)} — {evaluation.classification.label} "
                f"— confidence {evaluation.confidence}/100"
            ),
            title_align="left",
            border_style=style,
            expand=False,
        )
    )


def _format_date(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d") if value else "—"



def render_manifest_plan(plan: ManifestPlan) -> None:
    lines = [
        f"Codename: [bold]{escape(plan.codename)}[/bold]",
        f"Device tree: [bold]{escape(plan.device_tree)}[/bold]",
        f"Device tree branch: [bold]{escape(plan.device_tree_branch or '—')}[/bold]",
        f"ROM flavor: {fmt_value(plan.rom_flavor)}",
        f"Projects: {len(plan.projects)}",
    ]
    console.print(Panel("\n".join(lines), title="Local Manifest Plan", expand=False))

    if plan.projects:
        table = Table(title="Projects", title_justify="left")
        table.add_column("Kind", no_wrap=True)
        table.add_column("Destination path", no_wrap=True)
        table.add_column("Repository", overflow="fold")
        table.add_column("Revision", no_wrap=True)
        table.add_column("Branch source", no_wrap=True)
        table.add_column("Dependency status", no_wrap=True)
        for project in plan.projects:
            table.add_row(
                escape(project.kind.label),
                escape(project.path),
                escape(project.name),
                escape(project.revision),
                escape(project.branch_source.label),
                escape(project.status or "—"),
            )
        console.print(table)

    if plan.conflicts:
        console.print(
            Panel(
                "\n".join(f"- {escape(item)}" for item in plan.conflicts),
                title="Conflicts (manifest not generated)",
                border_style="red",
                title_align="left",
                expand=False,
            )
        )
    if plan.warnings:
        console.print(
            Panel(
                "\n".join(f"- {escape(item)}" for item in plan.warnings),
                title="Warnings",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )


def render_sync_inspection(inspection: SyncInspection) -> None:
    if not inspection.manifest_exists:
        manifest_state = "[cyan]new local manifest[/cyan]"
    elif inspection.manifest_changed:
        manifest_state = "[yellow]changed (approval required)[/yellow]"
    else:
        manifest_state = "[green]unchanged[/green]"
    sync_state = (
        "[green]ready[/green]" if inspection.can_sync else "[red]blocked by conflicts[/red]"
    )
    lines = [
        f"Workspace: [bold]{escape(inspection.workspace)}[/bold]",
        f"Codename: [bold]{escape(inspection.codename)}[/bold]",
        f"Device tree: {escape(inspection.device_tree)}",
        f"Target local manifest: {escape(inspection.manifest_path)}",
        f"Manifest state: {manifest_state}",
        f"Sync readiness: {sync_state}",
    ]
    console.print(Panel("\n".join(lines), title="Workspace Inspection", expand=False))

    if inspection.project_inspections:
        table = Table(title="Destination Paths", title_justify="left")
        table.add_column("Action", no_wrap=True)
        table.add_column("Path", no_wrap=True)
        table.add_column("Repository", overflow="fold")
        table.add_column("Branch", no_wrap=True)
        table.add_column("Details", overflow="fold")
        for item in inspection.project_inspections:
            style = {
                PathAction.CREATE: "green",
                PathAction.UPDATE: "cyan",
                PathAction.CONFLICT: "red",
            }[item.action]
            table.add_row(
                f"[{style}]{item.action.label}[/{style}]",
                escape(item.path),
                escape(item.repository),
                escape(item.branch),
                escape(item.message),
            )
        console.print(table)

    if inspection.manifest_diff:
        console.print(
            Panel(
                escape(inspection.manifest_diff),
                title="Proposed manifest changes",
                border_style="cyan",
                title_align="left",
                expand=False,
            )
        )
    if inspection.conflicts:
        console.print(
            Panel(
                "\n".join(f"- {escape(item)}" for item in inspection.conflicts),
                title="Conflicts (sync blocked)",
                border_style="red",
                title_align="left",
                expand=False,
            )
        )
    if inspection.warnings:
        console.print(
            Panel(
                "\n".join(f"- {escape(item)}" for item in inspection.warnings),
                title="Warnings",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )


def _summary_list(names: list[str], limit: int = 5) -> str:
    if not names:
        return "[dim]—[/dim]"
    shown = ", ".join(escape(name) for name in names[:limit])
    extra = len(names) - limit
    return shown + (f" (+{extra} more)" if extra > 0 else "")


def render_rom_report(report: RomResearchReport) -> None:
    console.print(
        Panel(
            f"Codename: [bold]{escape(report.codename)}[/bold]\n{escape(report.summary)}",
            title="ROM Compatibility",
            expand=False,
        )
    )

    table = Table(title="ROM Projects", title_justify="left")
    table.add_column("ROM", no_wrap=True)
    table.add_column("Support status", overflow="fold")
    table.add_column("Official org repos", overflow="fold")
    table.add_column("Community / unofficial repos", overflow="fold")
    table.add_column("Support check", overflow="fold")
    status_styles = {
        RomSupportStatus.OFFICIAL_VERIFIED: "green",
        RomSupportStatus.OFFICIAL_ORG_REPO: "yellow",
        RomSupportStatus.NOT_FOUND: "red",
        RomSupportStatus.UNKNOWN: "dim",
    }
    for item in report.roms:
        style = status_styles[item.support_status]
        community_all = item.community_repositories + item.unofficial_repositories
        detail_lines = [escape(item.support_detail)]
        for note in item.notes:
            detail_lines.append(f"[dim]- {escape(note)}[/dim]")
        table.add_row(
            escape(item.rom),
            f"[{style}]{escape(item.support_status.label)}[/{style}]",
            _summary_list(item.official_repositories),
            _summary_list(community_all),
            "\n".join(detail_lines),
        )
    console.print(table)

    if report.community_builds:
        console.print(
            Panel(
                "\n".join(f"- {escape(name)}" for name in report.community_builds),
                title=f"Community-maintained device trees ({len(report.community_builds)})",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )
    if report.unofficial_ports:
        console.print(
            Panel(
                "\n".join(f"- {escape(name)}" for name in report.unofficial_ports),
                title=f"Unofficial personal ports ({len(report.unofficial_ports)})",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )
    if report.related_code_repositories:
        console.print(
            Panel(
                "\n".join(
                    f"- {escape(name)}" for name in report.related_code_repositories[:15]
                )
                + (
                    f"\n... and {len(report.related_code_repositories) - 15} more"
                    if len(report.related_code_repositories) > 15
                    else ""
                ),
                title=(
                    "Related source repositories (not device support claims) "
                    f"({len(report.related_code_repositories)})"
                ),
                border_style="dim",
                title_align="left",
                expand=False,
            )
        )
    if report.notes:
        console.print(
            Panel(
                "\n".join(f"- {escape(note)}" for note in report.notes),
                title="Notes",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )


def render_clone_plan(plan: ClonePlan) -> None:
    clone_count = sum(1 for item in plan.items if item.action is CloneAction.CLONE)
    update_count = sum(1 for item in plan.items if item.action is CloneAction.UPDATE)
    lines = [
        f"Workspace: [bold]{escape(plan.workspace)}[/bold]",
        f"Projects: {len(plan.items)} ({clone_count} to clone, {update_count} to update)",
        "Readiness: "
        + (
            "[green]ready[/green]"
            if plan.can_clone
            else "[red]blocked by conflicts[/red]"
        ),
    ]
    console.print(Panel("\n".join(lines), title="Auto Clone Plan", expand=False))
    if plan.items:
        table = Table(title="Repositories", title_justify="left")
        table.add_column("Action", no_wrap=True)
        table.add_column("Destination path", no_wrap=True)
        table.add_column("Repository", overflow="fold")
        table.add_column("Branch", no_wrap=True)
        table.add_column("URL", overflow="fold")
        styles = {
            CloneAction.CLONE: "green",
            CloneAction.UPDATE: "cyan",
            CloneAction.CONFLICT: "red",
        }
        for item in plan.items:
            table.add_row(
                f"[{styles[item.action]}]{escape(item.action.label)}[/{styles[item.action]}]",
                escape(item.project.path),
                escape(item.project.repository),
                escape(item.project.revision),
                escape(item.project.url),
            )
        console.print(table)
    if plan.conflicts:
        console.print(
            Panel(
                "\n".join(f"- {escape(item)}" for item in plan.conflicts),
                title="Conflicts (clone blocked)",
                border_style="red",
                title_align="left",
                expand=False,
            )
        )
    if plan.warnings:
        console.print(
            Panel(
                "\n".join(f"- {escape(item)}" for item in plan.warnings),
                title="Warnings",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )
