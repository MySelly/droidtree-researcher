"""Command-line entry point for DroidTree Researcher."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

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
from droidtree.analyzers.manifest_generation import (
    build_manifest_plan,
    parse_branch_overrides,
    parse_project_overrides,
    render_local_manifest,
    save_manifest,
)
from droidtree.analyzers.repository_analysis import analyze_repository
from droidtree.analyzers.rom_research import research_roms
from droidtree.analyzers.version_detection import detect_android_version
from droidtree.core.cache import JsonCache
from droidtree.core.config import Settings
from droidtree.core.device_config import (
    load_device_config,
    merge_config_with_overrides,
)
from droidtree.core.discovery import discover_device, normalize_codename
from droidtree.core.evaluation import evaluate_discovery
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.core.roms import OfficialSupportChecker
from droidtree.core.selections import SelectionStore
from droidtree.core.sync import (
    WorkspaceError,
    find_workspace,
    prepare_sync,
    write_local_manifest,
)
from droidtree.models.manifest import ManifestWriteStatus
from droidtree.models.repository import Repository
from droidtree.reports.console import (
    render_analysis,
    render_branch_listing,
    render_dependency_report,
    render_discovery,
    render_manifest_plan,
    render_rom_report,
    render_sync_inspection,
    render_version_report,
)


app = typer.Typer(
    name="droidtree",
    help="Android development research assistant: discover, evaluate and sync device trees, kernels and vendors.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err_console = Console(stderr=True)

from droidtree.commands.cloning import register as _register_cloning  # noqa: E402
from droidtree.commands.menuconfig import register as _register_menuconfig  # noqa: E402
from droidtree.commands.reporting import register as _register_reporting  # noqa: E402

_register_reporting(app)
_register_menuconfig(app)
_register_cloning(app)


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
















@app.command("manifest")
def manifest_cmd(
    codename: str = typer.Argument(..., help="Device codename, e.g. garnet"),
    device_tree: str | None = typer.Option(
        None,
        "--device-tree",
        "-d",
        help="Device tree repository (owner/name) to use instead of auto-selecting.",
    ),
    branch_opts: list[str] = typer.Option(
        [],
        "--branch",
        "-b",
        help="Override branch for a repository: owner/name=branch (repeatable).",
    ),
    project_opts: list[str] = typer.Option(
        [],
        "--project",
        "-p",
        help="Override repository for a destination path: path=owner/name (repeatable).",
    ),
    exclude_opts: list[str] = typer.Option(
        [],
        "--exclude",
        "-x",
        help="Exclude a destination path from the manifest (repeatable).",
    ),
    config_file: Path | None = typer.Option(
        None,
        "--config",
        "-c",
        help="Load repository/branch selections from a menuconfig configuration file.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output manifest path (default: <data-dir>/manifests/<codename>_local_manifest.xml).",
    ),
    print_xml: bool = typer.Option(
        False, "--print", help="Print the manifest XML to stdout instead of writing a file."
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Overwrite an existing manifest that differs (explicit approval).",
    ),
    verify_branches: bool = typer.Option(
        True,
        "--verify-branches/--no-verify-branches",
        help="Check that each selected branch exists in its repository.",
    ),
    limit: int = typer.Option(
        50, "--limit", "-n", min=1, max=100, help="Results requested per GitHub search query."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
) -> None:
    """Generate a validated Android Repo local_manifest.xml for a device codename."""
    try:
        clean = normalize_codename(codename)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    try:
        overrides = parse_branch_overrides(list(branch_opts))
        project_overrides = parse_project_overrides(list(project_opts))
        loaded_config = load_device_config(config_file) if config_file else None
        device_tree, overrides, project_overrides, exclude_list = (
            merge_config_with_overrides(
                loaded_config,
                clean,
                device_tree=device_tree,
                branch_overrides=overrides,
                project_overrides=project_overrides,
                exclude_paths=list(exclude_opts),
            )
        )
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)
    selections = SelectionStore(settings.selections_path)
    discovery_error: str | None = None
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            discovery = discover_device(clean, client, per_page=limit)
            if discovery.fatal_error:
                discovery_error = discovery.fatal_error
            evaluated = evaluate_discovery(discovery)
            plan = build_manifest_plan(
                clean,
                client,
                evaluated,
                device_tree=device_tree,
                branch_overrides=overrides,
                selections=selections,
                project_overrides=project_overrides,
                exclude_paths=exclude_list,
                verify_branches=verify_branches,
            )
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    if discovery_error:
        plan.warnings.insert(0, f"GitHub discovery error: {discovery_error}")
        if not plan.projects:
            render_manifest_plan(plan)
            err_console.print(f"[red]GitHub error:[/red] {escape(discovery_error)}")
            raise typer.Exit(1)

    render_manifest_plan(plan)

    if not plan.is_valid:
        err_console.print(
            "[red]Manifest not generated:[/red] resolve the conflicts above first."
        )
        raise typer.Exit(2)

    try:
        xml = render_local_manifest(plan)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    if print_xml:
        typer.echo(xml, nl=False)
        return

    target = output or (settings.manifests_dir / f"{clean}_local_manifest.xml")
    write_result = save_manifest(plan, target, force=force)
    if write_result.status is ManifestWriteStatus.UNCHANGED:
        console.print(f"[green]Manifest unchanged:[/green] {escape(write_result.path)}")
        return
    if write_result.status is ManifestWriteStatus.REFUSED:
        if write_result.diff:
            console.print(
                Panel(
                    escape(write_result.diff),
                    title="Proposed changes (existing manifest preserved)",
                    border_style="yellow",
                    expand=False,
                )
            )
        err_console.print(
            f"[red]Refused to overwrite existing manifest:[/red] {escape(write_result.path)}. "
            "Review the changes and re-run with --force to overwrite."
        )
        raise typer.Exit(1)

    console.print(f"[green]Manifest written:[/green] {escape(write_result.path)}")
    if write_result.diff:
        console.print(
            Panel(
                escape(write_result.diff),
                title="Changes written",
                border_style="cyan",
                expand=False,
            )
        )


def _repo_executable() -> str | None:
    """Locate the Android Repo tool (monkeypatched in tests)."""
    return shutil.which("repo")


def _run_repo_sync(command: list[str], workspace: Path) -> int:
    """Execute the local repo tool. Never runs scripts from repositories."""
    try:
        completed = subprocess.run(command, cwd=workspace, check=False)
    except OSError as exc:
        err_console.print(f"[red]Could not execute the repo tool:[/red] {escape(str(exc))}")
        return 127
    return completed.returncode


@app.command("sync")
def sync_cmd(
    codename: str = typer.Argument(..., help="Device codename, e.g. garnet"),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Android Repo workspace root (directory containing .repo); default current directory.",
    ),
    device_tree: str | None = typer.Option(
        None,
        "--device-tree",
        "-d",
        help="Device tree repository (owner/name) to use instead of auto-selecting.",
    ),
    branch_opts: list[str] = typer.Option(
        [],
        "--branch",
        "-b",
        help="Override branch for a repository: owner/name=branch (repeatable).",
    ),
    project_opts: list[str] = typer.Option(
        [],
        "--project",
        "-p",
        help="Override repository for a destination path: path=owner/name (repeatable).",
    ),
    exclude_opts: list[str] = typer.Option(
        [],
        "--exclude",
        "-x",
        help="Exclude a destination path from the manifest (repeatable).",
    ),
    config_file: Path | None = typer.Option(
        None,
        "--config",
        "-c",
        help="Load repository/branch selections from a menuconfig configuration file.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Approve manifest changes and repo sync execution without prompting.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Inspect the workspace and show what would change without writing or syncing.",
    ),
    verify_branches: bool = typer.Option(
        True,
        "--verify-branches/--no-verify-branches",
        help="Check that each selected branch exists in its repository.",
    ),
    limit: int = typer.Option(
        50, "--limit", "-n", min=1, max=100, help="Results requested per GitHub search query."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
) -> None:
    """Safely prepare a local manifest and run repo sync for selected projects."""
    try:
        clean = normalize_codename(codename)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    try:
        overrides = parse_branch_overrides(list(branch_opts))
        project_overrides = parse_project_overrides(list(project_opts))
        loaded_config = load_device_config(config_file) if config_file else None
        device_tree, overrides, project_overrides, exclude_list = (
            merge_config_with_overrides(
                loaded_config,
                clean,
                device_tree=device_tree,
                branch_overrides=overrides,
                project_overrides=project_overrides,
                exclude_paths=list(exclude_opts),
            )
        )
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    try:
        workspace_path = find_workspace(workspace)
    except WorkspaceError as exc:
        err_console.print(f"[red]Workspace error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    repo_executable = _repo_executable()
    if not dry_run and repo_executable is None:
        err_console.print(
            "[red]Error:[/red] Android 'repo' tool not found in PATH. Install it or use "
            "--dry-run to inspect only."
        )
        raise typer.Exit(1)

    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)
    selections = SelectionStore(settings.selections_path)
    discovery_error: str | None = None
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            discovery = discover_device(clean, client, per_page=limit)
            if discovery.fatal_error:
                discovery_error = discovery.fatal_error
            evaluated = evaluate_discovery(discovery)
            plan = build_manifest_plan(
                clean,
                client,
                evaluated,
                device_tree=device_tree,
                branch_overrides=overrides,
                selections=selections,
                project_overrides=project_overrides,
                exclude_paths=exclude_list,
                verify_branches=verify_branches,
            )
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    if discovery_error:
        plan.warnings.insert(0, f"GitHub discovery error: {discovery_error}")
    render_manifest_plan(plan)
    if not plan.is_valid:
        err_console.print("[red]Sync aborted:[/red] manifest plan has conflicts.")
        raise typer.Exit(2)

    try:
        xml = render_local_manifest(plan)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    inspection = prepare_sync(workspace_path, plan, xml)
    render_sync_inspection(inspection)
    if inspection.conflicts:
        err_console.print(
            "[red]Sync aborted:[/red] resolve the workspace conflicts above first. "
            "No files were modified."
        )
        raise typer.Exit(1)

    if dry_run:
        console.print(
            "[cyan]Dry run:[/cyan] no files were written and repo sync was not executed."
        )
        return

    manifest_path = Path(inspection.manifest_path)
    if inspection.manifest_exists and inspection.manifest_changed:
        if not yes:
            approved = typer.confirm(
                f"Overwrite existing local manifest {manifest_path}?", default=False
            )
            if not approved:
                err_console.print(
                    "[yellow]Aborted: existing manifest preserved; no repositories "
                    "were modified.[/yellow]"
                )
                raise typer.Exit(1)

    if inspection.manifest_changed or not manifest_path.exists():
        write_local_manifest(manifest_path, xml)
        console.print(f"[green]Local manifest written:[/green] {escape(str(manifest_path))}")
    else:
        console.print(f"[dim]Local manifest unchanged: {escape(str(manifest_path))}[/dim]")

    paths = [project.path for project in plan.projects]
    if not yes:
        console.print(
            f"[bold]About to download/update {len(paths)} project(s):[/bold] "
            + escape(", ".join(paths))
        )
        approved = typer.confirm(
            f"Run 'repo sync' for {len(paths)} project(s) in {workspace_path}?",
            default=False,
        )
        if not approved:
            console.print(
                "[yellow]Sync cancelled: manifest was written, no repositories were "
                "modified.[/yellow]"
            )
            return

    command = [repo_executable or "repo", "sync", "-c", *paths]
    console.print(f"Running: {escape(' '.join(command))}")
    return_code = _run_repo_sync(command, workspace_path)
    if return_code != 0:
        err_console.print(f"[red]repo sync failed with exit code {return_code}.[/red]")
        raise typer.Exit(return_code if return_code > 0 else 1)
    console.print("[green]repo sync completed successfully.[/green]")


@app.command("roms")
def roms_cmd(
    codename: str = typer.Argument(..., help="Device codename, e.g. garnet"),
    limit: int = typer.Option(
        50, "--limit", "-n", min=1, max=100, help="Results requested per GitHub search query."
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="Skip official ROM website checks; only classify discovered repositories.",
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub and web check results and refetch."
    ),
) -> None:
    """Research ROM compatibility and distinguish official support from unofficial ports."""
    try:
        clean = normalize_codename(codename)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)
    discovery_error: str | None = None
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            discovery = discover_device(clean, client, per_page=limit)
            discovery_error = discovery.fatal_error
            evaluated = evaluate_discovery(discovery)
            if offline:
                report = research_roms(
                    clean, evaluated.repositories, check_official=False
                )
            else:
                with OfficialSupportChecker(cache=cache, refresh=refresh) as checker:
                    report = research_roms(
                        clean, evaluated.repositories, checker=checker, check_official=True
                    )
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    render_rom_report(report)
    if discovery_error:
        err_console.print(f"[red]GitHub error:[/red] {escape(discovery_error)}")
        raise typer.Exit(1)


def main() -> None:
    """Console-script entry point."""
    try:
        app()
    except KeyboardInterrupt:
        err_console.print("[red]Interrupted.[/red]")
        raise SystemExit(130) from None
