"""CLI commands for report generation and SQLite research history."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from droidtree.analyzers.manifest_generation import parse_branch_overrides
from droidtree.analyzers.report_builder import build_research_report
from droidtree.core.cache import JsonCache
from droidtree.core.config import Settings
from droidtree.core.discovery import discover_device, normalize_codename
from droidtree.core.evaluation import evaluate_discovery
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.core.roms import OfficialSupportChecker
from droidtree.core.selections import SelectionStore
from droidtree.database.history import HistoryStore
from droidtree.reports.render import FORMAT_EXTENSIONS, SUPPORTED_FORMATS, render_report

console = Console()
err_console = Console(stderr=True)


def _parse_formats(raw: str) -> list[str]:
    cleaned = raw.strip().lower()
    if cleaned == "all":
        return list(SUPPORTED_FORMATS)
    formats = [part.strip() for part in cleaned.split(",") if part.strip()]
    if not formats:
        raise ValueError("No report format selected; choose json, html, txt or all.")
    for fmt in formats:
        if fmt not in SUPPORTED_FORMATS:
            raise ValueError(
                f"Unsupported format '{fmt}'; choose from: {', '.join(SUPPORTED_FORMATS)} or all."
            )
    return list(dict.fromkeys(formats))


def register(app: typer.Typer) -> None:
    """Attach report/history commands to the main Typer application."""

    @app.command("report")
    def report_cmd(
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
        format_opt: str = typer.Option(
            "all",
            "--format",
            "-f",
            help="Report format: json, html, txt or all (comma-separated).",
        ),
        output_dir: Path | None = typer.Option(
            None,
            "--output-dir",
            "-o",
            help="Directory for report files (default: <data-dir>/reports).",
        ),
        offline: bool = typer.Option(
            False, "--offline", help="Skip official ROM website checks."
        ),
        save: bool = typer.Option(
            True,
            "--save/--no-save",
            help="Save the generated report to SQLite history.",
        ),
        limit: int = typer.Option(
            50, "--limit", "-n", min=1, max=100, help="Results requested per GitHub search query."
        ),
        refresh: bool = typer.Option(
            False, "--refresh", help="Ignore cached GitHub and web check results and refetch."
        ),
    ) -> None:
        """Generate JSON, HTML and TXT research reports and save them to history."""
        try:
            clean = normalize_codename(codename)
            overrides = parse_branch_overrides(list(branch_opts))
            formats = _parse_formats(format_opt)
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
                discovery_error = discovery.fatal_error
                evaluated = evaluate_discovery(discovery)
                if offline:
                    report = build_research_report(
                        clean,
                        client,
                        evaluated,
                        device_tree=device_tree,
                        branch_overrides=overrides,
                        selections=selections,
                        checker=None,
                        check_official=False,
                    )
                else:
                    with OfficialSupportChecker(cache=cache, refresh=refresh) as checker:
                        report = build_research_report(
                            clean,
                            client,
                            evaluated,
                            device_tree=device_tree,
                            branch_overrides=overrides,
                            selections=selections,
                            checker=checker,
                            check_official=True,
                        )
        except ValueError as exc:
            err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
            raise typer.Exit(2) from None
        except GitHubError as exc:
            err_console.print(f"[red]GitHub error:[/red] {escape(str(exc))}")
            raise typer.Exit(1) from None

        target_dir = output_dir or settings.reports_dir
        written: list[tuple[str, Path]] = []
        try:
            for fmt in formats:
                text = render_report(report, fmt)
                path = target_dir / f"{clean}_report.{FORMAT_EXTENSIONS[fmt]}"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                written.append((fmt, path))
        except (OSError, ValueError) as exc:
            err_console.print(f"[red]Error writing report:[/red] {escape(str(exc))}")
            raise typer.Exit(1) from None

        history_id: int | None = None
        if save:
            store = HistoryStore(settings.db_path)
            try:
                history_id = store.save(report)
            except (OSError, sqlite3.Error) as exc:
                err_console.print(
                    f"[yellow]Warning:[/yellow] could not save report to history: "
                    f"{escape(str(exc))}"
                )

        _print_report_summary(report, written, history_id)
        if discovery_error:
            err_console.print(f"[red]GitHub error:[/red] {escape(discovery_error)}")
            raise typer.Exit(1)

    @app.command("history")
    def history_cmd(
        report_id: int | None = typer.Argument(
            None, help="Report ID to show; omit to list saved reports."
        ),
        codename: str | None = typer.Option(
            None, "--codename", "-c", help="Filter the history list by codename."
        ),
        limit: int = typer.Option(
            20, "--limit", "-n", min=1, max=200, help="Maximum history entries to list."
        ),
        format_opt: str = typer.Option(
            "txt",
            "--format",
            "-f",
            help="Output format when showing a saved report: json, html or txt.",
        ),
        output: Path | None = typer.Option(
            None, "--output", "-o", help="Write the shown report to PATH instead of stdout."
        ),
    ) -> None:
        """List saved research reports or revisit one by ID."""
        settings = Settings.load()
        store = HistoryStore(settings.db_path)

        if report_id is None:
            entries = store.list(codename=codename, limit=limit)
            if not entries:
                console.print("[yellow]No saved research history found.[/yellow]")
                return
            table = Table(title="Research History", title_justify="left")
            table.add_column("ID", justify="right")
            table.add_column("Codename", no_wrap=True)
            table.add_column("Created", no_wrap=True)
            table.add_column("Device tree", overflow="fold")
            table.add_column("Summary", overflow="fold")
            for entry in entries:
                summary = entry.summary
                if len(summary) > 120:
                    summary = summary[:117] + "..."
                table.add_row(
                    str(entry.id),
                    escape(entry.codename),
                    entry.created_at.strftime("%Y-%m-%d %H:%M"),
                    escape(entry.device_tree or "—"),
                    escape(summary),
                )
            console.print(table)
            return

        report = store.get(report_id)
        if report is None:
            err_console.print(
                f"[red]Error:[/red] No saved report with ID {report_id}."
            )
            raise typer.Exit(1)
        try:
            text = render_report(report, format_opt)
        except ValueError as exc:
            err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
            raise typer.Exit(2) from None
        if output is not None:
            try:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(text, encoding="utf-8")
            except OSError as exc:
                err_console.print(f"[red]Error writing report:[/red] {escape(str(exc))}")
                raise typer.Exit(1) from None
            console.print(f"[green]Report written:[/green] {escape(str(output))}")
        else:
            typer.echo(text, nl=not text.endswith("\n"))


def _print_report_summary(
    report,
    written: list[tuple[str, Path]],
    history_id: int | None,
) -> None:
    device = report.device
    dt_entry = report.device_tree_entry()
    lines = [
        f"Codename: [bold]{escape(report.codename)}[/bold]",
        "Device: "
        + escape(device.manufacturer or "unknown manufacturer")
        + f" ({escape(device.codename)})",
    ]
    if dt_entry is not None:
        branch = dt_entry.branch or "unknown branch"
        lines.append(
            f"Device tree: {escape(dt_entry.repository.full_name)} @ {escape(branch)}"
        )
    lines.append(f"Summary: {escape(report.summary)}")
    errors = sum(1 for issue in report.issues if issue.severity == "error")
    warnings = sum(1 for issue in report.issues if issue.severity == "warning")
    lines.append(f"Compatibility issues: {errors} error(s), {warnings} warning(s)")
    console.print(Panel("\n".join(lines), title="Research Report", expand=False))

    if report.issues:
        console.print(
            Panel(
                "\n".join(
                    f"[{issue.severity.upper()}] ({escape(issue.category)}) {escape(issue.message)}"
                    for issue in report.issues
                ),
                title="Issues",
                border_style="yellow",
                title_align="left",
                expand=False,
            )
        )
    if written:
        console.print(
            Panel(
                "\n".join(f"{fmt}: {path}" for fmt, path in written),
                title="Report Files",
                border_style="green",
                title_align="left",
                expand=False,
            )
        )
    if history_id is not None:
        console.print(f"[green]Saved to history as report #{history_id}.[/green]")
