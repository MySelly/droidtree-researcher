"""Command-line entry point for DroidTree Researcher."""

from __future__ import annotations

from datetime import datetime

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from droidtree.reports.console import (
    fmt_value,
    render_analysis,
    render_branch_listing,
    render_dependency_report,
    render_discovery,
    render_version_report,
)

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
from droidtree.models.repository import DiscoveryResult, RepoKind, Repository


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
    render_discovery(result, explain=explain)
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

    render_version_report(report)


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

    render_version_report(version_report)
    render_analysis(analysis)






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
        render_branch_listing(listing)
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

    render_branch_listing(listing)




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

    render_dependency_report(report)
    if fatal_discovery_error:
        err_console.print(f"[red]GitHub error:[/red] {escape(fatal_discovery_error)}")
        raise typer.Exit(1)
















def main() -> None:
    """Console-script entry point."""
    try:
        app()
    except KeyboardInterrupt:
        err_console.print("[red]Interrupted.[/red]")
        raise SystemExit(130) from None
