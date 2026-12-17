"""Command-line entry point for DroidTree Researcher.

Only the CLI foundation lives here (Stage 1). Feature commands (search,
analyze, sync, ...) will be added as their stages are implemented.
"""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from droidtree import __version__
from droidtree.core.config import Settings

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


def main() -> None:
    """Console-script entry point."""
    try:
        app()
    except KeyboardInterrupt:
        err_console.print("[red]Interrupted.[/red]")
        raise SystemExit(130) from None
