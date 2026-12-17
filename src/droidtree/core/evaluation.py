"""Repository trust evaluation and confidence scoring.

Scoring philosophy:
- Ownership (recognised organisation > GitHub organisation > personal account)
  is the strongest signal.
- Maintenance recency, standard naming and recognised Android role come next.
- Stars/forks are a deliberately *weak* signal (+5 max): popularity is not
  evidence of trustworthiness, so a personal repo with thousands of stars can
  never outrank an established organisation, nor change its classification.
- Every point is recorded as a ``ScoreFactor`` so the score is explainable.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from droidtree.core.organizations import known_organization
from droidtree.models.evaluation import Evaluation, RepoClassification, ScoreFactor
from droidtree.models.repository import DiscoveryResult, RepoKind, Repository

# Standard repo naming: android_device_<vendor>_<codename>, kernel_..., etc.
_STANDARD_NAME_PATTERNS = (
    re.compile(r"^(?:android_|proprietary_)?(?:device|kernel|vendor)_[a-z0-9]+_[a-z0-9]+(?:[-_].*)?$"),
    re.compile(r"^android_[a-z0-9]+_(?:device|kernel|vendor)_[a-z0-9]+(?:[-_].*)?$"),
)

ACTIVE_DAYS = 183  # ~6 months
STALE_DAYS = 365  # 1 year
OLD_DAYS = 730  # 2 years

ORGANISATION_POINTS = 40
OTHER_ORG_POINTS = 20
STANDARD_NAME_POINTS = 15
KNOWN_ROLE_POINTS = 10
OLD_REPO_POINTS = 5
POPULARITY_POINTS = 5
ARCHIVED_POINTS = -30
FORK_POINTS = -10
STALE_POINTS = -5
ABANDONED_POINTS = -15

CLASSIFICATION_RANK = {
    RepoClassification.OFFICIAL: 0,
    RepoClassification.COMMUNITY: 1,
    RepoClassification.PERSONAL: 2,
    RepoClassification.UNVERIFIED: 3,
}


def is_standard_android_name(name: str) -> bool:
    """True when the repo name follows common Android device/kernel/vendor patterns."""
    lowered = name.lower()
    return any(pattern.match(lowered) for pattern in _STANDARD_NAME_PATTERNS)


def evaluate_repository(repo: Repository, *, now: datetime | None = None) -> Evaluation:
    """Classify ``repo`` and compute its explainable confidence score."""
    now = _ensure_aware(now) or datetime.now(timezone.utc)
    standard_name = is_standard_android_name(repo.name)
    kind_known = repo.kind is not RepoKind.OTHER
    classification, reason = _classify(repo, standard_name=standard_name, kind_known=kind_known)

    factors: list[ScoreFactor] = []
    org = known_organization(repo.owner)
    if org is not None:
        factors.append(
            ScoreFactor(
                label="Established organisation",
                points=ORGANISATION_POINTS,
                detail=f"{org.name}: {org.note}",
            )
        )
    elif repo.owner_type == "Organization":
        factors.append(
            ScoreFactor(
                label="GitHub organisation",
                points=OTHER_ORG_POINTS,
                detail=f"'{repo.owner}' is a GitHub organisation but is not on the recognised list",
            )
        )
    elif repo.owner_type == "User":
        factors.append(
            ScoreFactor(
                label="Personal account",
                points=0,
                detail=f"'{repo.owner}' is a personal GitHub account, not an organisation",
            )
        )
    else:
        factors.append(
            ScoreFactor(
                label="Owner type unknown",
                points=0,
                detail="GitHub metadata did not include the owner account type",
            )
        )

    if standard_name:
        factors.append(
            ScoreFactor(
                label="Standard Android naming",
                points=STANDARD_NAME_POINTS,
                detail="Repository name follows common Android device/kernel/vendor naming",
            )
        )
    if kind_known:
        factors.append(
            ScoreFactor(
                label="Recognised Android role",
                points=KNOWN_ROLE_POINTS,
                detail=f"Classified as {repo.kind.label}",
            )
        )

    factors.append(_activity_factor(repo, now))

    if repo.archived:
        factors.append(
            ScoreFactor(
                label="Archived",
                points=ARCHIVED_POINTS,
                detail="Repository is archived on GitHub and read-only",
            )
        )
    if repo.is_fork:
        factors.append(
            ScoreFactor(
                label="Fork",
                points=FORK_POINTS,
                detail="This is a fork (copy) of another repository",
            )
        )

    created = _ensure_aware(repo.created_at)
    if created is not None and (now - created).days >= OLD_DAYS:
        factors.append(
            ScoreFactor(
                label="Older than 2 years",
                points=OLD_REPO_POINTS,
                detail=f"Created {created.strftime('%Y-%m-%d')}",
            )
        )

    if repo.stars >= 50 or repo.forks >= 25:
        factors.append(
            ScoreFactor(
                label="Popularity signal (weak)",
                points=POPULARITY_POINTS,
                detail=(
                    f"{repo.stars} stars / {repo.forks} forks — popularity alone does not "
                    "establish trustworthiness"
                ),
            )
        )

    confidence = max(0, min(100, sum(f.points for f in factors)))
    return Evaluation(
        classification=classification,
        classification_reason=reason,
        confidence=confidence,
        factors=factors,
    )


def evaluate_discovery(result: DiscoveryResult, *, now: datetime | None = None) -> DiscoveryResult:
    """Evaluate every repository and return a copy sorted by trust, then role."""
    repositories = result.repositories
    for repo in repositories:
        repo.evaluation = evaluate_repository(repo, now=now)

    ordered = sorted(
        repositories,
        key=lambda r: (
            r.kind.order,
            CLASSIFICATION_RANK[_classification_of(r)],
            -(r.evaluation.confidence if r.evaluation else 0),
            -r.stars,
            r.full_name.lower(),
        ),
    )
    return result.model_copy(update={"repositories": ordered})


def _classification_of(repo: Repository) -> RepoClassification:
    assert repo.evaluation is not None
    return repo.evaluation.classification


def _classify(
    repo: Repository, *, standard_name: bool, kind_known: bool
) -> tuple[RepoClassification, str]:
    org = known_organization(repo.owner)
    if org is not None:
        reason = f"Owned by {org.name}, a recognised established organisation ({org.note})."
        if repo.archived:
            reason += " Note: the repository is archived."
        return RepoClassification.OFFICIAL, reason

    if repo.archived:
        return (
            RepoClassification.UNVERIFIED,
            "Repository is archived (read-only) and not owned by a recognised organisation; "
            "not verified as maintained.",
        )

    if repo.owner_type == "Organization":
        if kind_known or standard_name:
            return (
                RepoClassification.COMMUNITY,
                f"Owned by GitHub organisation '{repo.owner}', which is not on the recognised "
                "established-organisation list; treated as community maintained.",
            )
        return (
            RepoClassification.UNVERIFIED,
            "Owned by an organisation, but the repository neither follows Android naming "
            "conventions nor has a recognised Android role.",
        )

    if repo.owner_type == "User":
        if kind_known and standard_name:
            return (
                RepoClassification.PERSONAL,
                f"Owned by personal GitHub account '{repo.owner}' and follows Android repository "
                "naming; treated as a personal/unofficial port and less verified.",
            )
        return (
            RepoClassification.UNVERIFIED,
            f"Owned by personal GitHub account '{repo.owner}' without a clear Android repository "
            "name/role; cannot be verified.",
        )

    # Owner type missing: be conservative and never assume organisation status.
    if kind_known and standard_name:
        return (
            RepoClassification.PERSONAL,
            "Owner account type was not available, so this is conservatively treated as a "
            "personal/unofficial repository.",
        )
    return (
        RepoClassification.UNVERIFIED,
        "Owner type is unknown and the repository does not clearly match an Android device "
        "tree, kernel or vendor repository.",
    )


def _activity_factor(repo: Repository, now: datetime) -> ScoreFactor:
    reference = _ensure_aware(repo.pushed_at or repo.updated_at or repo.created_at)
    if reference is None:
        return ScoreFactor(
            label="Activity",
            points=0,
            detail="No push/update date available from GitHub metadata",
        )
    days = max(0, (now - reference).days)
    if days <= ACTIVE_DAYS:
        return ScoreFactor(
            label="Recently active",
            points=15,
            detail=f"Last push {days} day(s) ago (within 6 months)",
        )
    if days <= STALE_DAYS:
        return ScoreFactor(
            label="Moderately active",
            points=8,
            detail=f"Last push {days} day(s) ago (within 1 year)",
        )
    if days <= OLD_DAYS:
        return ScoreFactor(
            label="Stale",
            points=STALE_POINTS,
            detail=f"No push for {days} days (over a year)",
        )
    return ScoreFactor(
        label="Possibly abandoned",
        points=ABANDONED_POINTS,
        detail=f"No push for {days} days (over 2 years)",
    )


def _ensure_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
