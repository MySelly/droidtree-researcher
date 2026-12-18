"""Render ResearchReport into JSON, plain text and HTML."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from droidtree.models.report import ResearchReport

TEMPLATE_DIR = Path(__file__).parent / "templates"
SUPPORTED_FORMATS = ("json", "html", "txt")
FORMAT_EXTENSIONS = {"json": "json", "html": "html", "txt": "txt"}


def _format_dt(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.strftime("%Y-%m-%d %H:%M UTC")


def _format_date(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.strftime("%Y-%m-%d")


def _environment(*, autoescape: bool) -> Environment:
    # autoescape is an explicit flag: template names end in .j2, so suffix-based
    # autoescape detection would silently disable escaping for HTML.
    return Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=autoescape,
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render_json(report: ResearchReport) -> str:
    """Render the report as pretty-printed JSON."""
    return report.model_dump_json(indent=2)


def render_text(report: ResearchReport) -> str:
    """Render the report as structured plain text."""
    template = _environment(autoescape=False).get_template("report.txt.j2")
    return template.render(
        report=report,
        format_dt=_format_dt,
        format_date=_format_date,
    )


def render_html(report: ResearchReport) -> str:
    """Render the report as a self-contained HTML page."""
    template = _environment(autoescape=True).get_template("report.html.j2")
    return template.render(
        report=report,
        format_dt=_format_dt,
        format_date=_format_date,
    )


def render_report(report: ResearchReport, fmt: str) -> str:
    """Dispatch to the renderer for ``json``, ``html`` or ``txt``."""
    cleaned = fmt.lower()
    if cleaned == "json":
        return render_json(report)
    if cleaned == "html":
        return render_html(report)
    if cleaned == "txt":
        return render_text(report)
    raise ValueError(
        f"Unsupported report format {fmt!r}; choose one of: {', '.join(SUPPORTED_FORMATS)}"
    )
