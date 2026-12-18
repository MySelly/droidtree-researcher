"""Models for safe workspace inspection before repo synchronization."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class PathAction(str, Enum):
    """What syncing would do to one project destination directory."""

    CREATE = "create"
    UPDATE = "update"
    CONFLICT = "conflict"

    @property
    def label(self) -> str:
        return {
            PathAction.CREATE: "Create",
            PathAction.UPDATE: "Update",
            PathAction.CONFLICT: "Conflict",
        }[self]


class PathInspection(BaseModel):
    """Inspection result for one destination path in the workspace."""

    path: str
    repository: str
    url: str
    branch: str
    action: PathAction
    exists: bool = False
    is_git_repository: bool = False
    remote_url: str | None = None
    dirty: bool | None = None
    message: str = ""


class SyncInspection(BaseModel):
    """Everything discovered before modifying the workspace."""

    workspace: str
    codename: str
    device_tree: str
    manifest_path: str
    manifest_exists: bool = False
    manifest_changed: bool = False
    manifest_diff: str | None = None
    project_inspections: list[PathInspection] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    can_sync: bool = False
