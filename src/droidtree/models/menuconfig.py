"""Models for persisted menuconfig-style device configurations."""

from __future__ import annotations

from pydantic import BaseModel, Field

from droidtree.models.dependency import DependencyKind


class ConfigProject(BaseModel):
    """One dependency project entry in a saved device configuration."""

    path: str
    repository: str
    branch: str
    kind: DependencyKind
    enabled: bool = True
    branch_source: str = "default"


class RepositoryCandidate(BaseModel):
    """An alternative repository for a menuconfig entry."""

    full_name: str
    default_branch: str | None = None
    detail: str = ""


class BranchChoice(BaseModel):
    """A selectable branch with a display label."""

    name: str
    label: str = ""


class DeviceConfig(BaseModel):
    """A saved per-device configuration (similar to a kernel .config)."""

    schema_version: int = 1
    codename: str
    device_tree: str
    device_tree_branch: str | None = None
    projects: list[ConfigProject] = Field(default_factory=list)

    def branch_overrides(self) -> dict[str, str]:
        """Branch overrides derived from the configuration."""
        overrides: dict[str, str] = {}
        if self.device_tree and self.device_tree_branch:
            overrides[self.device_tree.lower()] = self.device_tree_branch
        for project in self.projects:
            if project.enabled:
                overrides[project.repository.lower()] = project.branch
        return overrides

    def project_overrides(self) -> dict[str, str]:
        """Destination path -> repository overrides for enabled projects."""
        return {
            project.path.lower(): project.repository
            for project in self.projects
            if project.enabled
        }

    def exclude_paths(self) -> list[str]:
        """Destination paths that the user disabled."""
        return [project.path for project in self.projects if not project.enabled]
