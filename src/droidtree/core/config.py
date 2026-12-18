"""Application configuration and filesystem paths.

Everything that depends on *where* data lives (cache, SQLite database,
generated manifests, reports) is centralised here so no other module has to
guess paths.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_DIR_NAME = ".droidtree"


def default_data_dir() -> Path:
    """Return the per-user data directory.

    Respects ``DROIDTREE_HOME`` so users (and tests) can override it without
    touching their real home directory.
    """
    override = os.environ.get("DROIDTREE_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / APP_DIR_NAME


@dataclass(frozen=True)
class Settings:
    """Resolved runtime settings."""

    data_dir: Path
    github_token: str | None = None

    @classmethod
    def load(cls) -> "Settings":
        return cls(
            data_dir=default_data_dir(),
            github_token=os.environ.get("GITHUB_TOKEN") or None,
        )

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "research.db"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def manifests_dir(self) -> Path:
        return self.data_dir / "manifests"

    @property
    def selections_path(self) -> Path:
        return self.data_dir / "branch_selections.json"
