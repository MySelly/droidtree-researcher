"""Persistent per-repository branch selections.

Stored as a small JSON file under the application data directory:
``{"lineageos/android_device_xiaomi_garnet": {"repository": ..., "branch": ..., "selected_at": ...}}``.
Later stages (manifest generation and sync) read these selections so different
repositories can use different branches.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from droidtree.models.branch import StoredSelection


class SelectionStore:
    """Reads and writes branch selections in a JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, StoredSelection]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        entries: dict[str, StoredSelection] = {}
        for key, value in raw.items():
            if not isinstance(key, str):
                continue
            try:
                entries[key.lower()] = StoredSelection.model_validate(value)
            except ValidationError:
                continue
        return entries

    def _save(self, entries: dict[str, StoredSelection]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            key: selection.model_dump(mode="json") for key, selection in entries.items()
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    def get_entry(self, full_name: str) -> StoredSelection | None:
        return self._load().get(full_name.lower())

    def get(self, full_name: str) -> str | None:
        entry = self.get_entry(full_name)
        return entry.branch if entry is not None else None

    def set(self, full_name: str, branch: str) -> StoredSelection:
        entries = self._load()
        selection = StoredSelection(
            repository=full_name,
            branch=branch,
            selected_at=datetime.now(timezone.utc),
        )
        entries[full_name.lower()] = selection
        self._save(entries)
        return selection

    def clear(self, full_name: str) -> bool:
        entries = self._load()
        if full_name.lower() not in entries:
            return False
        del entries[full_name.lower()]
        self._save(entries)
        return True

    def all(self) -> list[StoredSelection]:
        return sorted(self._load().values(), key=lambda entry: entry.repository.lower())
