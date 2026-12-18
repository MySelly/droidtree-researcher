"""Command-line entry point for DroidTree Researcher."""

from __future__ import annotations

from datetime import datetime

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from droidtree import __version__
from droidtree.analyzers.branch_selection import REPO_NAME_RE as BRANCH_REPO_NAME_RE
from droidtree.analyzers.branch_selection import list_branches
from droidtree.analyzers.dependency_detection import (
    detect_dependencies,
    self_device_path,
)
from droidtree.analyzers.repository_analysis import analyze_repository
from droidtree.analyzers.version_detection import detect_android_version
from droidtree.core.cache import JsonCache
from droidtree.core.config import Settings
from droidtree.core.discovery import discover_device, normalize_codename
from droidtree.core.evaluation import evaluate_discovery
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.core.selections import SelectionStore
from droidtree.models.analysis import RepositoryAnalysis
from droidtree.models.branch import BranchListing
from droidtree.models.dependency import DependencyReport, MatchStatus
from droidtree.models.evaluation import RepoClassification
from droidtree.models.repository import DiscoveryResult, RepoKind, Repository
from droidtree.models.version import (
    EvidenceLevel,
    MaintenanceStatus,
    VersionReport,
)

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

app = typer.Typer(
    name="droidtree",
    help="Android development research assistant: discover, evaluate and sync device trees, kernels and vendors.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err_console = Console(stderr=True)


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"droidtree {__version__}")
        raise typer.Exit()


@app.callback()
def root(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show the application version and exit.",
    ),
) -> None:
    """DroidTree Researcher."""


@app.command()
def info() -> None:
    """Show configuration, data paths and whether a GitHub token is set."""
    settings = Settings.load()

    table = Table(title=f"DroidTree Researcher {__version__}", show_header=False)
    table.add_column("Setting", style="bold cyan")
    table.add_column("Value")
    table.add_row("Data directory", str(settings.data_dir))
    table.add_row("Database", str(settings.db_path))
    table.add_row("Cache", str(settings.cache_dir))
    table.add_row("Reports", str(settings.reports_dir))
    table.add_row("Manifests", str(settings.manifests_dir))
    table.add_row(
        "GitHub token",
        "[green]configured[/green]" if settings.github_token else "[yellow]not set[/yellow] (lower rate limit)",
    )
    console.print(table)


@app.command()
def search(
    codename: str = typer.Argument(..., help="Device codename, for example: garnet"),
    limit: int = typer.Option(
        50, "--limit", "-n", min=1, max=100, help="Results requested per GitHub search query."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
    explain: bool = typer.Option(
        False, "--explain", "-e", help="Show why each repository got its classification and score."
    ),
) -> None:
    """Discover and evaluate device tree, kernel, vendor and other repositories for a codename."""
    try:
        clean = normalize_codename(codename)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            result = discover_device(clean, client, per_page=limit)
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    result = evaluate_discovery(result)
    _render_discovery(result, explain=explain)
    if result.fatal_error:
        err_console.print(f"[red]GitHub error:[/red] {escape(result.fatal_error)}")
        raise typer.Exit(1)


@app.command("versions")
def versions(
    repository: str = typer.Argument(
        ..., help="Repository as owner/name, e.g. LineageOS/android_device_xiaomi_garnet"
    ),
    branch: str | None = typer.Option(
        None, "--branch", "-b", help="Branch to analyze (default: repository default branch)."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
    max_branch_lookups: int = typer.Option(
        10,
        "--max-branch-lookups",
        min=1,
        max=50,
        help="Maximum branches whose latest commit is fetched (GitHub API budget).",
    ),
) -> None:
    """Detect a repository's target Android version, branch versions and maintenance status."""
    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            report = detect_android_version(
                repository,
                client,
                branch=branch,
                max_branch_lookups=max_branch_lookups,
            )
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    _render_version_report(report)


@app.command("analyze")
def analyze(
    repository: str = typer.Argument(
        ..., help="Repository as owner/name (device tree, kernel or vendor repo)"
    ),
    branch: str | None = typer.Option(
        None, "--branch", "-b", help="Branch to analyze (default: repository default branch)."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
    max_branch_lookups: int = typer.Option(
        10,
        "--max-branch-lookups",
        min=1,
        max=50,
        help="Maximum branches whose latest commit is fetched (GitHub API budget).",
    ),
) -> None:
    """Analyze build configuration files and Android version support of a repository."""
    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            version_report = detect_android_version(
                repository,
                client,
                branch=branch,
                max_branch_lookups=max_branch_lookups,
            )
            analysis = analyze_repository(
                repository,
                client,
                branch=branch,
                version_report=version_report,
            )
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    _render_version_report(version_report)
    _render_analysis(analysis)


def _fmt_value(value: object | None) -> str:
    if value is None or value == "" or value == []:
        return "[dim]—[/dim]"
    if isinstance(value, list):
        return escape(", ".join(str(item) for item in value))
    return escape(str(value))


def _render_analysis(analysis: RepositoryAnalysis) -> None:
    files = f"{len(analysis.files_fetched)} fetched"
    if analysis.files_fetched:
        files += f" ({', '.join(analysis.files_fetched)})"

    identity = [
        f"Repository: [bold]{escape(analysis.repository)}[/bold]",
        f"Branch: [bold]{escape(analysis.branch)}[/bold]",
        f"Files analyzed: {escape(files)}",
        f"Codename: {_fmt_value(analysis.codename)}",
        f"Manufacturer: {_fmt_value(analysis.manufacturer)}",
        f"Brand: {_fmt_value(analysis.brand)}",
        f"Model: {_fmt_value(analysis.model)}",
        f"Product name: {_fmt_value(analysis.product_name)}",
        f"Characteristics: {_fmt_value(analysis.characteristics)}",
        f"Lunch targets: {_fmt_value(analysis.lunch_targets)}",
    ]
    console.print(Panel("\n".join(identity), title="Device / Product", expand=False))

    arch = analysis.target_arch
    if arch and analysis.target_arch_variant:
        arch_text = f"{escape(arch)} ({escape(analysis.target_arch_variant)})"
    else:
        arch_text = _fmt_value(arch)

    platform = [
        f"SoC platform: {_fmt_value(analysis.soc_platform)}",
        f"SoC GPU platform: {_fmt_value(analysis.soc_platform_gpu)}",
        f"Target architecture: {arch_text}",
        f"Secondary architecture: {_fmt_value(analysis.secondary_arch)}",
        f"ABIs: {_fmt_value(analysis.abis)}",
    ]
    console.print(Panel("\n".join(platform), title="Platform", expand=False))

    kernel = [
        f"Kernel source reference: {_fmt_value(analysis.kernel_source)}",
        f"Kernel configs: {_fmt_value(analysis.kernel_configs)}",
        f"Kernel clang version: {_fmt_value(analysis.kernel_clang_version)}",
        f"Kernel image name: {_fmt_value(analysis.kernel_image_name)}",
    ]
    if analysis.kernel_version:
        release = (
            f" ({escape(analysis.kernel_release_name)})" if analysis.kernel_release_name else ""
        )
        kernel.append(f"Kernel version (from Makefile): [bold]{escape(analysis.kernel_version)}[/bold]{release}")
    console.print(Panel("\n".join(kernel), title="Kernel", expand=False))

    rom_lines = [f"ROM flavor: {_fmt_value(analysis.rom_flavor)}"]
    if analysis.rom_evidence:
        rom_lines.append("ROM evidence:")
        rom_lines.extend(f"  - {escape(item)}" for item in analysis.rom_evidence)
    rom_lines.append(f"Inherited product makefiles: {_fmt_value(analysis.inherit_product)}")
    rom_lines.append(f"Shipping API level: {_fmt_value(analysis.shipping_api_level)}")
    rom_lines.append(f"Proprietary files listed: {_fmt_value(analysis.proprietary_file_count)}")
    rom_lines.append(f"Proprietary path prefixes: {_fmt_value(analysis.proprietary_path_prefixes)}")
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


@app.command("branches")
def branches_cmd(
    repository: str = typer.Argument(
        ..., help="Repository as owner/name"
    ),
    select: str | None = typer.Option(
        None,
        "--select",
        "-s",
        help="Save BRANCH as the selected branch for this repository.",
    ),
    pick: bool = typer.Option(
        False, "--pick", "-p", help="Interactively choose a branch and save the selection."
    ),
    clear: bool = typer.Option(
        False, "--clear", help="Clear the saved branch selection for this repository."
    ),
    limit: int = typer.Option(
        20, "--limit", "-n", min=1, max=100, help="Maximum branches whose latest commit is fetched."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
) -> None:
    """List branches with latest commits and save a per-repository branch selection."""
    if select is not None and pick:
        err_console.print("[red]Error:[/red] --select and --pick cannot be used together.")
        raise typer.Exit(2)
    if not BRANCH_REPO_NAME_RE.fullmatch(repository):
        err_console.print(
            f"[red]Error:[/red] Invalid repository name {escape(repository)}: expected owner/name"
        )
        raise typer.Exit(2)

    settings = Settings.load()
    store = SelectionStore(settings.selections_path)

    if clear:
        if store.clear(repository):
            console.print(f"Cleared saved branch selection for {escape(repository)}.")
        else:
            console.print(f"No saved branch selection for {escape(repository)}.")
        if select is None and not pick:
            return

    cache = JsonCache(settings.cache_dir)
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            listing = list_branches(repository, client, limit=limit)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    listing.stored_selection = store.get(repository)
    chosen: str | None = select

    if pick:
        _render_branch_listing(listing)
        answer = typer.prompt(
            "Select a branch (number or exact name)",
            default=listing.default_branch or "",
        ).strip()
        if answer.isdigit():
            index = int(answer) - 1
            if not 0 <= index < len(listing.branches):
                err_console.print(
                    f"[red]Error:[/red] Selection {answer} is out of range (1-{len(listing.branches)})."
                )
                raise typer.Exit(2)
            chosen = listing.branches[index].name
        else:
            chosen = answer

    if chosen is not None:
        names = {info.name for info in listing.branches}
        if chosen not in names:
            err_console.print(
                f"[red]Error:[/red] Branch '{escape(chosen)}' not found in {escape(repository)}."
            )
            raise typer.Exit(2)
        store.set(repository, chosen)
        listing.stored_selection = chosen
        console.print(
            f"[green]Selected branch '{escape(chosen)}' for {escape(repository)} (saved).[/green]"
        )

    _render_branch_listing(listing)


def _render_branch_listing(listing: BranchListing) -> None:
    selection = (
        f"[green]{escape(listing.stored_selection)}[/green]"
        if listing.stored_selection
        else "[dim]none[/dim]"
    )
    lines = [
        f"Repository: [bold]{escape(listing.repository)}[/bold]",
        f"Default branch: {_fmt_value(listing.default_branch)}",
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


@app.command("dependencies")
def dependencies_cmd(
    repository: str = typer.Argument(
        ..., help="Device tree (or kernel/vendor) repository as owner/name"
    ),
    branch: str | None = typer.Option(
        None, "--branch", "-b", help="Branch to analyze (default: repository default branch)."
    ),
    codename: str | None = typer.Option(
        None, "--codename", "-c", help="Override codename used for GitHub discovery matching."
    ),
    no_search: bool = typer.Option(
        False, "--no-search", help="Skip GitHub discovery; only extract dependency references."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
) -> None:
    """Detect kernel, vendor, hardware and platform dependencies of a device tree."""
    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)
    fatal_discovery_error: str | None = None
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            analysis = analyze_repository(repository, client, branch=branch)
            code = codename or analysis.codename or self_device_path(repository)[1]
            discovered: list[Repository] | None = None
            discovery_notes: list[str] = []
            if not no_search and code:
                discovery = discover_device(code, client)
                evaluation = evaluate_discovery(discovery)
                discovered = evaluation.repositories
                if discovery.fatal_error:
                    fatal_discovery_error = discovery.fatal_error
                for error in discovery.errors:
                    discovery_notes.append(f"GitHub discovery: {error}")
            report = detect_dependencies(
                repository,
                client,
                branch=branch,
                analysis=analysis,
                discovered=discovered,
                codename=code,
            )
            report.notes.extend(discovery_notes)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    _render_dependency_report(report)
    if fatal_discovery_error:
        err_console.print(f"[red]GitHub error:[/red] {escape(fatal_discovery_error)}")
        raise typer.Exit(1)


def _render_dependency_report(report: DependencyReport) -> None:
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
        f"Codename: {_fmt_value(report.codename)}",
        f"ROM flavor: {_fmt_value(report.rom_flavor)}",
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


def _render_version_report(report: VersionReport) -> None:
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


def _render_discovery(result: DiscoveryResult, *, explain: bool = False) -> None:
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


def main() -> None:
    """Console-script entry point."""
    try:
        app()
    except KeyboardInterrupt:
        err_console.print("[red]Interrupted.[/red]")
        raise SystemExit(130) from None
