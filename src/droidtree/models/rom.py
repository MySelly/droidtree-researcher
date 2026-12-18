"""Models for ROM compatibility research."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class OfficialCheckOutcome(str, Enum):
    SUPPORTED = "supported"
    NOT_LISTED = "not_listed"
    UNAVAILABLE = "unavailable"
    NOT_APPLICABLE = "not_applicable"


class OfficialCheckResult(BaseModel):
    """Result of checking a ROM's official supported-device source."""

    outcome: OfficialCheckOutcome
    url: str | None = None
    detail: str = ""


class RomSupportStatus(str, Enum):
    """How official a ROM's support for the codename is."""

    OFFICIAL_VERIFIED = "official_verified"
    OFFICIAL_ORG_REPO = "official_org_repo"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            RomSupportStatus.OFFICIAL_VERIFIED: "Official support verified",
            RomSupportStatus.OFFICIAL_ORG_REPO:
                "Official organisation repo (support not independently verified)",
            RomSupportStatus.NOT_FOUND: "Not listed as officially supported",
            RomSupportStatus.UNKNOWN: "Unverified / check unavailable",
        }[self]


class RomProjectResult(BaseModel):
    """Research result for one ROM project."""

    rom: str
    official_orgs: list[str] = Field(default_factory=list)
    support_status: RomSupportStatus
    support_detail: str = ""
    official_check: OfficialCheckResult | None = None
    official_repositories: list[str] = Field(default_factory=list)
    community_repositories: list[str] = Field(default_factory=list)
    unofficial_repositories: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class RomResearchReport(BaseModel):
    """ROM compatibility research across all tracked ROM projects."""

    codename: str
    roms: list[RomProjectResult] = Field(default_factory=list)
    community_builds: list[str] = Field(default_factory=list)
    unofficial_ports: list[str] = Field(default_factory=list)
    related_code_repositories: list[str] = Field(default_factory=list)
    summary: str = ""
    notes: list[str] = Field(default_factory=list)
