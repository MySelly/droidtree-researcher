"""Models for automatically cloning manifest repositories."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class CloneAction(str, Enum):
    """What auto-clone will do for one destination path."""

    CLONE = "clone"
    UPDATE = "update"
    CONFLICT = "conflict"

    @property
    def label(self) -> str:
        return {
            CloneAction.CLONE: "clone",
            CloneAction.UPDATE: "update",
            CloneAction.CONFLICT: "conflict",
        }[self]


class CloneProject(BaseModel):
    """One git checkout to create or update."""

    path: str
    repository: str
    url: str
    revision: str


class CloneItem(BaseModel):
    """Preflight result for one project destination."""

    project: CloneProject
    action: CloneAction
    exists: bool = False
    dirty: bool = False
    message: str = ""


class ClonePlan(BaseModel):
    """Preflight plan for cloning all projects of a manifest/config."""

    workspace: str
    items: list[CloneItem] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def can_clone(self) -> bool:
        return not self.conflicts
