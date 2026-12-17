"""Pydantic models describing discovered repositories and devices."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from droidtree.models.evaluation import Evaluation


class RepoKind(str, Enum):
    """What role a repository plays in an Android device port."""

    DEVICE_TREE = "device_tree"
    KERNEL = "kernel"
    VENDOR = "vendor"
    ROM = "rom"
    OTHER = "other"

    @property
    def label(self) -> str:
        return {
            RepoKind.DEVICE_TREE: "Device Tree",
            RepoKind.KERNEL: "Kernel",
            RepoKind.VENDOR: "Vendor",
            RepoKind.ROM: "ROM",
            RepoKind.OTHER: "Other",
        }[self]

    @property
    def order(self) -> int:
        """Display order: device tree, kernel, vendor, ROM, other."""
        return {
            RepoKind.DEVICE_TREE: 0,
            RepoKind.KERNEL: 1,
            RepoKind.VENDOR: 2,
            RepoKind.ROM: 3,
            RepoKind.OTHER: 4,
        }[self]


class Repository(BaseModel):
    """The subset of GitHub repository metadata DroidTree actually uses."""

    id: int
    full_name: str
    name: str
    owner: str
    owner_type: str | None = None  # GitHub account type: "Organization" / "User"
    html_url: str
    description: str | None = None
    stars: int = 0
    forks: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    pushed_at: datetime | None = None
    archived: bool = False
    is_fork: bool = False
    default_branch: str | None = None
    topics: list[str] = Field(default_factory=list)
    language: str | None = None
    kind: RepoKind = RepoKind.OTHER
    rom_project: str | None = None
    evaluation: Evaluation | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "Repository":
        """Build a model from a GitHub REST API repository object."""
        owner = data.get("owner") or {}
        return cls(
            id=data["id"],
            full_name=data["full_name"],
            name=data["name"],
            owner=owner.get("login", data["full_name"].split("/", 1)[0]),
            owner_type=owner.get("type"),
            html_url=data["html_url"],
            description=data.get("description"),
            stars=data.get("stargazers_count", 0),
            forks=data.get("forks_count", 0),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
            pushed_at=data.get("pushed_at"),
            archived=bool(data.get("archived", False)),
            is_fork=bool(data.get("fork", False)),
            default_branch=data.get("default_branch"),
            topics=list(data.get("topics") or []),
            language=data.get("language"),
        )


class DeviceInfo(BaseModel):
    """What we know about the device codename from discovery alone.

    Manufacturer is *inferred* from repository names (e.g.
    ``android_device_nothing_garnet``) and always carries evidence.
    Model and SoC are not present in GitHub metadata; they are extracted from
    device tree build files in the analysis stage.
    """

    codename: str
    manufacturer: str | None = None
    manufacturer_inferred: bool = True
    evidence: list[str] = Field(default_factory=list)


class DiscoveryResult(BaseModel):
    """Everything a search produced for one codename."""

    device: DeviceInfo
    repositories: list[Repository] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    # Set for account-wide failures (bad token, rate limit) that make the whole
    # discovery unreliable, as opposed to one query failing.
    fatal_error: str | None = None

    def by_kind(self, kind: RepoKind) -> list[Repository]:
        return [repo for repo in self.repositories if repo.kind is kind]
