"""SQLite persistence for research reports."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from droidtree.models.history import HistoryEntry
from droidtree.models.report import ResearchReport

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codename TEXT NOT NULL,
    created_at TEXT NOT NULL,
    device_tree TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    report_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_codename ON reports(codename);
CREATE INDEX IF NOT EXISTS idx_reports_created_at ON reports(created_at);
"""


class HistoryStore:
    """Stores complete ResearchReport JSON documents in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    def save(self, report: ResearchReport) -> int:
        """Insert a report and return its new row ID."""
        self.initialize()
        device_tree = ""
        entry = report.device_tree_entry()
        if entry is not None:
            device_tree = entry.repository.full_name
        created_at = report.generated_at.astimezone(timezone.utc).isoformat()
        payload = report.model_dump_json()
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO reports (codename, created_at, device_tree, summary, report_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (report.codename, created_at, device_tree, report.summary, payload),
            )
            connection.commit()
            return int(cursor.lastrowid)

    def list(self, codename: str | None = None, limit: int = 20) -> list[HistoryEntry]:
        """List saved reports newest first, optionally filtered by codename."""
        if not self.db_path.exists():
            return []
        self.initialize()
        query = "SELECT id, codename, created_at, device_tree, summary FROM reports"
        params: list[object] = []
        if codename:
            query += " WHERE lower(codename) = lower(?)"
            params.append(codename.strip())
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(max(1, limit))
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            HistoryEntry(
                id=row["id"],
                codename=row["codename"],
                created_at=_parse_datetime(row["created_at"]),
                device_tree=row["device_tree"] or "",
                summary=row["summary"] or "",
            )
            for row in rows
        ]

    def get(self, report_id: int) -> ResearchReport | None:
        """Load a full report by ID, or None if not found."""
        if not self.db_path.exists():
            return None
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT report_json FROM reports WHERE id = ?", (report_id,)
            ).fetchone()
        if row is None:
            return None
        return ResearchReport.model_validate_json(row["report_json"])


def _parse_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed
