"""Models for dependency relationship detection."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from droidtree.models.repository import Repository


class DependencyKind(str, Enum):
    """What kind of component a dependency refers to."""

    KERNEL = "kernel"
    VENDOR = "vendor"
    DEVICE = "device"
    HARDWARE = "hardware"
    PLATFORM = "platform"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            DependencyKind.KERNEL: "Kernel",
            DependencyKind.VENDOR: "Vendor",
            DependencyKind.DEVICE: "Device tree",
            DependencyKind.HARDWARE: "Hardware",
            DependencyKind.PLATFORM: "Shared platform",
            DependencyKind.UNKNOWN: "Unknown",
        }[self]

    @property
    def order(self) -> int:
        return {
            DependencyKind.KERNEL: 0,
            DependencyKind.VENDOR: 1,
            DependencyKind.DEVICE: 2,
            DependencyKind.HARDWARE: 3,
            DependencyKind.PLATFORM: 4,
            DependencyKind.UNKNOWN: 5,
        }[self]


class MatchStatus(str, Enum):
    """How well a dependency is verified against GitHub discovery."""

    VERIFIED = "verified"
    INFERRED = "inferred"
    UNRESOLVED = "unresolved"
    PLATFORM_PROVIDED = "platform"

    @property
    def label(self) -> str:
        return {
            MatchStatus.VERIFIED: "Verified (explicit)",
            MatchStatus.INFERRED: "Inferred",
            MatchStatus.UNRESOLVED: "Unresolved",
            MatchStatus.PLATFORM_PROVIDED: "Shared platform",
        }[self]

    @property
    def short_label(self) -> str:
        return {
            MatchStatus.VERIFIED: "Verified",
            MatchStatus.INFERRED: "Inferred",
            MatchStatus.UNRESOLVED: "Unresolved",
            MatchStatus.PLATFORM_PROVIDED: "Platform",
        }[self]


class Dependency(BaseModel):
    """One dependency relationship discovered in a device tree."""

    kind: DependencyKind
    target_path: str | None = None
    repository: str | None = None  # explicitly referenced repository (owner/name)
    matched_repository: Repository | None = None
    other_matches: list[str] = Field(default_factory=list)
    suggested_repository: str | None = None
    status: MatchStatus
    sources: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class DependencyReport(BaseModel):
    """Complete dependency analysis for one repository."""

    repository: str
    branch: str
    codename: str | None = None
    rom_flavor: str | None = None
    dependency_files: list[str] = Field(default_factory=list)
    scanned_files: list[str] = Field(default_factory=list)
    searched_codename: str | None = None
    discovery_repository_count: int | None = None
    dependencies: list[Dependency] = Field(default_factory=list)
    summary: str = ""
    notes: list[str] = Field(default_factory=list)

    def count(self, status: MatchStatus) -> int:
        return sum(1 for dep in self.dependencies if dep.status is status)
