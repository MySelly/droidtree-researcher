"""Models for Android version detection results."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class EvidenceLevel(str, Enum):
    """How strongly an Android version claim is supported."""

    VERIFIED = "verified"
    INFERRED_BRANCH = "inferred_branch"
    INFERRED_BUILD_FILE = "inferred_build_file"
    ESTIMATED = "estimated"

    @property
    def label(self) -> str:
        return {
            EvidenceLevel.VERIFIED: "Verified",
            EvidenceLevel.INFERRED_BRANCH: "Inferred from branch name",
            EvidenceLevel.INFERRED_BUILD_FILE: "Inferred from build file",
            EvidenceLevel.ESTIMATED: "Estimated / uncertain",
        }[self]


class VersionEvidence(BaseModel):
    """One piece of evidence pointing at an Android version."""

    level: EvidenceLevel
    source: str
    detail: str
    android_version: int | None = None


class MaintenanceStatus(str, Enum):
    """Maintenance state of the selected branch, based on commit history."""

    ACTIVE = "active"
    STALE = "stale"
    ABANDONED = "abandoned"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            MaintenanceStatus.ACTIVE: "Active",
            MaintenanceStatus.STALE: "Stale",
            MaintenanceStatus.ABANDONED: "Abandoned",
            MaintenanceStatus.UNKNOWN: "Unknown",
        }[self]


class BranchInfo(BaseModel):
    """Version and last-commit information for one repository branch."""

    name: str
    android_version: int | None = None
    branch_inference: str | None = None
    is_default: bool = False
    last_commit_at: datetime | None = None
    last_commit_sha: str | None = None
    last_commit_subject: str | None = None
    commit_lookup_skipped: str | None = None

    @property
    def version_label(self) -> str:
        return f"Android {self.android_version}" if self.android_version else "unknown"


class VersionReport(BaseModel):
    """Android version detection result for one repository branch."""

    repository: str
    selected_branch: str
    default_branch: str | None = None
    android_version: int | None = None
    evidence_level: EvidenceLevel | None = None
    evidences: list[VersionEvidence] = Field(default_factory=list)
    branches: list[BranchInfo] = Field(default_factory=list)

    latest_branch_android_version: int | None = None
    last_maintained_version: int | None = None
    last_maintained_at: datetime | None = None

    last_commit_at: datetime | None = None
    last_commit_subject: str | None = None
    status: MaintenanceStatus = MaintenanceStatus.UNKNOWN
    status_reason: str = ""
    outdated: bool = False
    outdated_reason: str | None = None

    shipping_api_level: int | None = None
    shipping_api_note: str | None = None

    summary: str = ""
    notes: list[str] = Field(default_factory=list)
