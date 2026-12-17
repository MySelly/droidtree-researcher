"""Command-line entry point for DroidTree Researcher."""

from __future__ import annotations

from datetime import datetime

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from droidtree import __version__
from droidtree.core.cache import JsonCache
from droidtree.core.config import Settings
from droidtree.core.discovery import discover_device, normalize_codename
from droidtree.core.evaluation import evaluate_discovery
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.models.evaluation import RepoClassification
from droidtree.models.repository import DiscoveryResult, RepoKind, Repository

_CLASS_STYLES = {
    RepoClassification.OFFICIAL: "green",
    RepoClassification.COMMUNITY: "cyan",
    RepoClassification.PERSONAL: "yellow",
    RepoClassification.UNVERIFIED: "red",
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
