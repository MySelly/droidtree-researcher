"""Models for repository trust evaluation and confidence scoring."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class RepoClassification(str, Enum):
    """How trustworthy / official a repository appears to be."""

    OFFICIAL = "official"
    COMMUNITY = "community"
    PERSONAL = "personal"
    UNVERIFIED = "unverified"

    @property
    def label(self) -> str:
        """Full description used in explanations."""
        return {
            RepoClassification.OFFICIAL: "Official / Established Organisation",
            RepoClassification.COMMUNITY: "Community Maintained",
            RepoClassification.PERSONAL: "Personal Port (less verified)",
            RepoClassification.UNVERIFIED: "Unverified / Potentially Risky",
        }[self]

    @property
    def short_label(self) -> str:
        """Compact label for tables."""
        return {
            RepoClassification.OFFICIAL: "Official",
            RepoClassification.COMMUNITY: "Community",
            RepoClassification.PERSONAL: "Personal Port",
            RepoClassification.UNVERIFIED: "Unverified",
        }[self]


class ScoreFactor(BaseModel):
    """One additive contribution to the confidence score."""

    label: str
    points: int
    detail: str


class Evaluation(BaseModel):
    """Result of evaluating a single repository."""

    classification: RepoClassification
    classification_reason: str
    confidence: int = Field(ge=0, le=100)
    factors: list[ScoreFactor] = Field(default_factory=list)
