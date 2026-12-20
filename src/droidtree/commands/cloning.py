"""Auto-clone command: clone manifest repositories with progress bars."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn

from droidtree.analyzers.manifest_generation import (
    build_manifest_plan,
    parse_branch_overrides,
    parse_project_overrides,
)
from droidtree.core.cache import JsonCache
from droidtree.core.clone import (
    CloneError,
    execute_clone,
    git_executable,
    prepare_clone,
    projects_from_manifest_xml,
    projects_from_plan,
)
from droidtree.core.config import Settings
from droidtree.core.device_config import (
    load_device_config,
    merge_config_with_overrides,
)
from droidtree.core.discovery import discover_device, normalize_codename
from droidtree.core.evaluation import evaluate_discovery
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.core.selections import SelectionStore
from droidtree.models.clone import CloneItem
from droidtree.reports.console import render_clone_plan, render_manifest_plan

console = Console()
err_console = Console(stderr=True)


def register(app: typer.Typer) -> None:
    """Attach the clone command to the main Typer application."""
    app.command("clone")(clone_cmd)


def _projects_from_github(
    clean: str,
    *,
    workspace: Path,
    config_file: Path | None,
    device_tree: str | None,
    branch_opts: list[str],
    project_opts: list[str],
    exclude_opts: list[str],
    verify_branches: bool,
    limit: int,
    refresh: bool,
):
    try:
        overrides = parse_branch_overrides(branch_opts)
        project_overrides = parse_project_overrides(project_opts)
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
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:
            discovery = discover_device(clean, client, per_page=limit)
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
    render_manifest_plan(plan)
    if not plan.is_valid:
        err_console.print(
            "[red]Clone aborted:[/red] manifest plan has conflicts. "
            "No files were modified."
        )
        raise typer.Exit(2)
    return projects_from_plan(plan)


def clone_cmd(
    codename: str = typer.Argument(..., help="Device codename, e.g. garnet"),
    workspace: Path = typer.Option(
        Path("."),
        "--workspace",
        "-w",
        help="Directory to clone repositories into (created if missing).",
    ),
    manifest: Path | None = typer.Option(
        None,
        "--manifest",
        "-m",
        help="Clone from this generated local manifest XML instead of discovering again.",
    ),
    config_file: Path | None = typer.Option(
        None,
        "--config",
        "-c",
        help="Load repository/branch selections from a menuconfig configuration file.",
    ),
    device_tree: str | None = typer.Option(
        None, "--device-tree", "-d", help="Device tree repository to use (owner/name)."
    ),
    branch_opts: list[str] = typer.Option(
        [],
        "--branch",
        "-b",
        help="Branch override owner/name=branch (repeatable).",
    ),
    project_opts: list[str] = typer.Option(
        [], "--project", help="Repository override path=owner/name (repeatable)."
    ),
    exclude_opts: list[str] = typer.Option(
        [], "--exclude", help="Destination path to exclude (repeatable)."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Start cloning without asking for confirmation."
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Only inspect the workspace and show what would be cloned.",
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
    depth: int | None = typer.Option(
        None,
        "--depth",
        min=1,
        help="Shallow clone depth (for example 1) to save time and disk space.",
    ),
) -> None:
    """Automatically clone all repositories of a device manifest with progress."""
    try:
        clean = normalize_codename(codename)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    settings = Settings.load()
    default_manifest = settings.manifests_dir / f"{clean}_local_manifest.xml"
    has_overrides = bool(
        config_file
        or device_tree
        or branch_opts
        or project_opts
        or exclude_opts
        or refresh
    )

    try:
        if manifest is not None:
            projects = projects_from_manifest_xml(manifest)
            source_label = f"manifest {manifest}"
        elif default_manifest.exists() and not has_overrides:
            projects = projects_from_manifest_xml(default_manifest)
            source_label = f"generated manifest {default_manifest}"
        else:
            projects = _projects_from_github(
                clean,
                workspace=workspace,
                config_file=config_file,
                device_tree=device_tree,
                branch_opts=list(branch_opts),
                project_opts=list(project_opts),
                exclude_opts=list(exclude_opts),
                verify_branches=verify_branches,
                limit=limit,
                refresh=refresh,
            )
            source_label = "GitHub discovery"
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None

    if not projects:
        err_console.print("[red]Error:[/red] no projects to clone.")
        raise typer.Exit(1)

    plan = prepare_clone(workspace, projects)
    render_clone_plan(plan)
    console.print(f"[dim]Project list source: {escape(source_label)}[/dim]")
    if plan.conflicts:
        err_console.print(
            "[red]Clone aborted:[/red] resolve the workspace conflicts above first. "
            "No files were modified."
        )
        raise typer.Exit(1)
    if dry_run:
        console.print(
            "[cyan]Dry run:[/cyan] no directories were created or updated."
        )
        return
    if git_executable() is None:
        err_console.print("[red]Error:[/red] git executable not found in PATH.")
        raise typer.Exit(1)
    if not yes:
        approved = typer.confirm(
            f"Clone/update {len(plan.items)} repositories into {plan.workspace}?",
            default=False,
        )
        if not approved:
            console.print("[yellow]Clone cancelled: no files were modified.[/yellow]")
            return

    try:
        Path(plan.workspace).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        err_console.print(f"[red]Error:[/red] could not create workspace: {escape(str(exc))}")
        raise typer.Exit(1) from None

    def progress_factory(item: CloneItem):
        task_id = progress.add_task(
            item.project.path,
            total=100,
            phase=item.action.label,
        )

        def callback(phase: str, percent: int | None) -> None:
            if phase in ("Fetching", "Cloning") and percent is None:
                progress.update(task_id, phase=phase)
                return
            progress.update(
                task_id,
                completed=100 if percent is None else max(0, min(100, percent)),
                phase=phase,
            )

        return callback

    try:
        with Progress(
            TextColumn("[bold cyan]{task.description}"),
            BarColumn(),
            TextColumn("{task.percentage:>3.0f}%"),
            TextColumn("[dim]{task.fields[phase]}[/dim]"),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            messages = execute_clone(
                plan, progress_factory=progress_factory, depth=depth
            )
    except CloneError as exc:
        err_console.print(f"[red]Clone failed:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    for message in messages:
        console.print(f"[green]✓[/green] {escape(message)}")
    console.print("[green]Auto clone completed successfully.[/green]")
