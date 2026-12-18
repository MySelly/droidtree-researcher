"""Models for SQLite research history entries."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class HistoryEntry(BaseModel):
    """Summary row for one saved research report."""

    id: int
    codename: str
    created_at: datetime
    device_tree: str = ""
    summary: str = ""
