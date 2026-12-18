"""Aggregate models for complete research reports."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from droidtree.models.analysis import RepositoryAnalysis
from droidtree.models.dependency import DependencyKind, DependencyReport, MatchStatus
from droidtree.models.repository import DeviceInfo, Repository
from droidtree.models.rom import RomResearchReport
from droidtree.models.version import VersionReport


class SelectedRepository(BaseModel):
    """A repository selected for the device (device tree or dependency)."""

    role: DependencyKind
    repository: Repository
    branch: str | None = None
    branch_source: str | None = None
    dependency_status: str | None = None
    analysis: RepositoryAnalysis | None = None
    version: VersionReport | None = None
    evidence: list[str] = Field(default_factory=list)


class CompatibilityIssue(BaseModel):
    """A potential compatibility or trust issue found during research."""

    severity: str = "warning"  # error | warning | info
    category: str
    message: str


class ResearchReport(BaseModel):
    """Everything DroidTree knows about a device at report time."""

    schema_version: int = 1
    generated_at: datetime
    codename: str
    device: DeviceInfo
    rom_flavor: str | None = None
    summary: str = ""

    repositories: list[Repository] = Field(default_factory=list)
    selected_repositories: list[SelectedRepository] = Field(default_factory=list)
    dependencies: DependencyReport | None = None
    roms: RomResearchReport | None = None

    issues: list[CompatibilityIssue] = Field(default_factory=list)
    unresolved_dependencies: list[str] = Field(default_factory=list)

    def by_role(self, role: DependencyKind) -> list[SelectedRepository]:
        return [item for item in self.selected_repositories if item.role is role]

    def device_tree_entry(self) -> SelectedRepository | None:
        for item in self.selected_repositories:
            if item.role is DependencyKind.DEVICE and item.dependency_status == "device tree":
                return item
        entries = self.by_role(DependencyKind.DEVICE)
        return entries[0] if entries else None
