"""Models for Android Repo local manifest generation."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from droidtree.models.dependency import DependencyKind


class BranchSource(str, Enum):
    """Where a project's selected revision came from."""

    OVERRIDE = "override"
    SELECTED = "selected"
    DEFAULT = "default"

    @property
    def label(self) -> str:
        return {
            BranchSource.OVERRIDE: "--branch override",
            BranchSource.SELECTED: "saved selection",
            BranchSource.DEFAULT: "repository default",
        }[self]


class ManifestProject(BaseModel):
    """One <project> entry in the generated manifest."""

    path: str
    name: str  # owner/repository
    revision: str
    kind: DependencyKind
    branch_source: BranchSource = BranchSource.DEFAULT
    status: str | None = None
    evidence: list[str] = Field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://github.com/{self.name}"


class ManifestPlan(BaseModel):
    """Everything needed to review and render a local manifest."""

    codename: str
    device_tree: str
    device_tree_branch: str
    rom_flavor: str | None = None
    projects: list[ManifestProject] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not self.conflicts


class ManifestWriteStatus(str, Enum):
    WRITTEN = "written"
    UNCHANGED = "unchanged"
    REFUSED = "refused"


class ManifestWriteResult(BaseModel):
    status: ManifestWriteStatus
    path: str
    diff: str | None = None
