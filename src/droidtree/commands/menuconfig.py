"""menuconfig-style interactive configuration command."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape

from droidtree.analyzers.branch_selection import list_branches
from droidtree.analyzers.dependency_detection import detect_dependencies
from droidtree.analyzers.manifest_generation import build_manifest_plan, save_manifest
from droidtree.analyzers.repository_analysis import analyze_repository
from droidtree.core.cache import JsonCache
from droidtree.core.config import Settings
from droidtree.core.device_config import (
    apply_config_to_plan,
    build_device_tree_candidates,
    build_project_candidates,
    config_from_plan,
    default_config_path,
    dependency_row_targets,
    format_dependency_rows,
    load_device_config,
    make_branch_choices,
    merge_config_with_plan,
    save_device_config,
)
from droidtree.core.discovery import discover_device, normalize_codename
from droidtree.core.evaluation import evaluate_discovery
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.models.manifest import ManifestWriteStatus
from droidtree.ui.menuconfig import (
    ManifestOverwriteRequired,
    MenuConfigState,
    SavedConfig,
    TreeContext,
    WelcomeState,
)

console = Console()
err_console = Console(stderr=True)


def register(app: typer.Typer) -> None:
    """Attach the menuconfig command to the main Typer application."""
    app.command("menuconfig")(menuconfig_cmd)


def _is_interactive() -> bool:
    import sys

    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _run_menuconfig_ui(state) -> None:
    from droidtree.ui.curses_app import run_curses_ui

    run_curses_ui(state)


def _run_loading_screen(codename: str, message: str, task):
    """Run setup work behind a curses loading screen when interactive."""
    if not _is_interactive():
        return task()
    from droidtree.ui.curses_app import run_loading_screen

    return run_loading_screen(codename, message, task)


def _discover_saved_configs(
    settings: Settings, extra_config: Path | None = None
) -> list[SavedConfig]:
    """Find saved menuconfig configuration files for the start screen."""
    candidates: list[Path] = []
    configs_dir = settings.data_dir / "configs"
    if configs_dir.is_dir():
        candidates.extend(sorted(configs_dir.glob("*.config.json")))
    if extra_config is not None and extra_config.exists() and extra_config not in candidates:
        candidates.append(extra_config)
    found: dict[str, SavedConfig] = {}
    for path in candidates:
        try:
            config = load_device_config(path)
        except ValueError:
            continue
        found[config.codename.lower()] = SavedConfig(
            codename=config.codename,
            device_tree=config.device_tree,
            branch=config.device_tree_branch,
            path=str(path),
        )
    return sorted(found.values(), key=lambda item: item.codename.lower())


def _run_config_session(
    clean: str,
    cfg_path: Path,
    device_tree: str | None,
    limit: int,
    refresh: bool,
) -> None:
    """Open the configuration screen for one codename and run it to completion."""
    settings = Settings.load()
    cache = JsonCache(settings.cache_dir)

    existing = None
    if cfg_path.exists():
        try:
            existing = load_device_config(cfg_path)
        except ValueError as exc:
            err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
            raise typer.Exit(2) from None
        if existing.codename.lower() != clean.lower():
            err_console.print(
                f"[red]Error:[/red] Configuration file '{escape(str(cfg_path))}' belongs to "
                f"codename '{escape(existing.codename)}'."
            )
            raise typer.Exit(2)

    chosen_dt = device_tree or (existing.device_tree if existing else None)
    try:
        with GitHubClient(
            token=settings.github_token, cache=cache, refresh=refresh
        ) as client:

            def build_state() -> MenuConfigState:
                discovery = discover_device(clean, client, per_page=limit)
                if discovery.fatal_error and not discovery.repositories:
                    err_console.print(
                        f"[red]GitHub error:[/red] {escape(discovery.fatal_error)}"
                    )
                    raise typer.Exit(1)
                evaluated = evaluate_discovery(discovery)
                plan = build_manifest_plan(
                    clean, client, evaluated, device_tree=chosen_dt, verify_branches=False
                )
                analysis = analyze_repository(
                    plan.device_tree, client, branch=plan.device_tree_branch or None
                )
                dependency_report = detect_dependencies(
                    plan.device_tree,
                    client,
                    branch=plan.device_tree_branch or None,
                    analysis=analysis,
                    discovered=evaluated.repositories,
                    codename=plan.codename or clean,
                )
                base_config = config_from_plan(plan, dependency_report)
                config = (
                    merge_config_with_plan(existing, base_config)
                    if existing is not None
                    else base_config
                )

                def branch_loader(repo_name: str):
                    listing = list_branches(repo_name, client, limit=30)
                    return make_branch_choices(listing.branches)

                def save_callback(cfg) -> str:
                    save_device_config(cfg, cfg_path)
                    enabled = sum(1 for project in cfg.projects if project.enabled)
                    return (
                        f"Configuration saved to {cfg_path}\n"
                        f"Device tree: {cfg.device_tree} @ {cfg.device_tree_branch or 'unknown'}\n"
                        f"Projects: {len(cfg.projects)} ({enabled} enabled)"
                    )

                def tree_context_loader(
                    repo_name: str, branch: str | None
                ) -> TreeContext:
                    overrides_for_tree = (
                        {repo_name.lower(): branch} if branch else {}
                    )
                    tree_plan = build_manifest_plan(
                        clean,
                        client,
                        evaluated,
                        device_tree=repo_name,
                        branch_overrides=overrides_for_tree,
                        verify_branches=False,
                    )
                    if tree_plan.conflicts:
                        raise ValueError(
                            "Could not build projects for the selected device tree: "
                            + "; ".join(tree_plan.conflicts[:3])
                        )
                    tree_branch = branch or tree_plan.device_tree_branch or None
                    tree_analysis = analyze_repository(
                        repo_name, client, branch=tree_branch
                    )
                    tree_report = detect_dependencies(
                        repo_name,
                        client,
                        branch=tree_branch,
                        analysis=tree_analysis,
                        discovered=evaluated.repositories,
                        codename=tree_plan.codename or clean,
                    )
                    tree_config = config_from_plan(tree_plan, tree_report)
                    return TreeContext(
                        projects=tree_config.projects,
                        project_candidates=build_project_candidates(
                            tree_plan,
                            tree_report,
                            evaluated.repositories,
                            tree_plan.codename or clean,
                        ),
                        dependency_rows=format_dependency_rows(tree_report),
                        dependency_targets=dependency_row_targets(tree_report),
                    )

                def write_manifest(cfg, *, force: bool) -> str:
                    plan2 = apply_config_to_plan(cfg, client, evaluated, verify_branches=False)
                    if plan2.conflicts:
                        lines = ["Manifest not generated due to conflicts:"]
                        lines.extend(f"- {conflict}" for conflict in plan2.conflicts)
                        return "\n".join(lines)
                    target = settings.manifests_dir / f"{clean}_local_manifest.xml"
                    result = save_manifest(plan2, target, force=force)
                    if result.status is ManifestWriteStatus.UNCHANGED:
                        return f"Local manifest unchanged: {result.path}"
                    if result.status is ManifestWriteStatus.REFUSED:
                        raise ManifestOverwriteRequired(
                            f"Existing manifest differs: {result.path}\n"
                            "Overwrite it with the newly generated manifest?"
                        )
                    if force:
                        return (
                            f"Local manifest overwritten: {result.path}\n"
                            f"Projects: {len(plan2.projects)}"
                        )
                    return (
                        f"Local manifest written: {result.path}\n"
                        f"Projects: {len(plan2.projects)}"
                    )

                def manifest_callback(cfg) -> str:
                    return write_manifest(cfg, force=False)

                def manifest_overwrite_callback(cfg) -> str:
                    return write_manifest(cfg, force=True)

                return MenuConfigState(
                    codename=clean,
                    device_label=(
                        f"{discovery.device.manufacturer or 'unknown manufacturer'} {clean}"
                    ),
                    config=config,
                    config_path=str(cfg_path),
                    device_tree_candidates=build_device_tree_candidates(
                        evaluated.repositories, config.device_tree, config.device_tree_branch
                    ),
                    project_candidates=build_project_candidates(
                        plan, dependency_report, evaluated.repositories, plan.codename or clean
                    ),
                    dependency_rows=format_dependency_rows(dependency_report),
                    dependency_targets=dependency_row_targets(dependency_report),
                    branch_loader=branch_loader,
                    save_callback=save_callback,
                    manifest_callback=manifest_callback,
                    manifest_overwrite_callback=manifest_overwrite_callback,
                    tree_context_loader=tree_context_loader,
                )

            state = _run_loading_screen(
                clean,
                "Searching GitHub for device tree and dependencies…",
                build_state,
            )
            _run_menuconfig_ui(state)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None
    except GitHubError as exc:
        err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None

    if cfg_path.exists():
        console.print(
            f"[green]menuconfig closed.[/green] Configuration file: {escape(str(cfg_path))}"
        )
    else:
        console.print("[dim]menuconfig closed without saving a configuration.[/dim]")


def menuconfig_cmd(
    codename: str | None = typer.Argument(
        None,
        help="Device codename. Omit to start at the help/start screen and choose from there.",
    ),
    config_file: Path | None = typer.Option(
        None,
        "--config",
        "-c",
        help="Configuration file to load/save (default: <data-dir>/configs/<codename>.config.json).",
    ),
    device_tree: str | None = typer.Option(
        None,
        "--device-tree",
        "-d",
        help="Device tree repository to start from (default: auto-select).",
    ),
    limit: int = typer.Option(
        50, "--limit", "-n", min=1, max=100, help="Results requested per GitHub search query."
    ),
    refresh: bool = typer.Option(
        False, "--refresh", help="Ignore cached GitHub responses and refetch."
    ),
) -> None:
    """Open a kernel-style menuconfig UI to configure repositories and branches."""
    if not _is_interactive():
        err_console.print(
            "[red]Error:[/red] menuconfig requires an interactive terminal (TTY). "
            "Run it directly in a terminal, or use the non-interactive commands."
        )
        raise typer.Exit(1)

    if codename is not None:
        try:
            clean = normalize_codename(codename)
        except ValueError as exc:
            err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
            raise typer.Exit(2) from None
        settings = Settings.load()
        cfg_path = config_file or default_config_path(settings, clean)
        _run_config_session(clean, cfg_path, device_tree, limit, refresh)
        return

    # No codename: start at the help/start screen and select from there.
    settings = Settings.load()
    saved = _discover_saved_configs(settings, config_file)
    welcome = WelcomeState(saved_configs=saved)
    _run_menuconfig_ui(welcome)
    if welcome.chosen is None:
        console.print("[dim]menuconfig closed.[/dim]")
        return
    chosen_codename, chosen_path = welcome.chosen
    if chosen_path:
        cfg_path = Path(chosen_path)
    elif config_file is not None:
        cfg_path = config_file
    else:
        cfg_path = default_config_path(settings, chosen_codename)
    _run_config_session(chosen_codename, cfg_path, device_tree, limit, refresh)
