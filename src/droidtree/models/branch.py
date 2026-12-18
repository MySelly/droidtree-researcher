"""Models for branch listing and selection."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from droidtree.models.version import BranchInfo


class StoredSelection(BaseModel):
    """A user's saved branch choice for one repository."""

    repository: str
    branch: str
    selected_at: datetime


class BranchListing(BaseModel):
    """Branches of a repository with latest commit metadata."""

    repository: str
    default_branch: str | None = None
    total_branches: int = 0
    branches: list[BranchInfo] = Field(default_factory=list)
    stored_selection: str | None = None
    notes: list[str] = Field(default_factory=list)
