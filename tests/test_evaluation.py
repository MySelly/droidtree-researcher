"""Tests for repository classification and confidence scoring."""

from datetime import datetime, timedelta, timezone

from droidtree.core.evaluation import (
    ABANDONED_POINTS,
    ARCHIVED_POINTS,
    FORK_POINTS,
    ORGANISATION_POINTS,
    POPULARITY_POINTS,
    STALE_POINTS,
    evaluate_discovery,
    evaluate_repository,
    is_standard_android_name,
)
from droidtree.models.evaluation import RepoClassification
from droidtree.models.repository import DeviceInfo, DiscoveryResult, RepoKind, Repository

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def make_repo(
    name: str = "android_device_xiaomi_garnet",
    owner: str = "LineageOS",
    *,
    owner_type: str | None = "Organization",
    kind: RepoKind = RepoKind.DEVICE_TREE,
    days_since_push: int | None = 10,
    created_days_ago: int | None = 400,
    archived: bool = False,
    is_fork: bool = False,
    stars: int = 0,
    forks: int = 0,
) -> Repository:
    pushed = NOW - timedelta(days=days_since_push) if days_since_push is not None else None
    created = NOW - timedelta(days=created_days_ago) if created_days_ago is not None else None
    return Repository(
        id=1,
        full_name=f"{owner}/{name}",
        name=name,
        owner=owner,
        owner_type=owner_type,
        html_url=f"https://github.com/{owner}/{name}",
        created_at=created,
        pushed_at=pushed,
        updated_at=pushed,
        archived=archived,
        is_fork=is_fork,
        stars=stars,
        forks=forks,
        kind=kind,
    )


def test_standard_name_patterns() -> None:
    assert is_standard_android_name("android_device_xiaomi_garnet")
    assert is_standard_android_name("device_xiaomi_garnet")
    assert is_standard_android_name("android_xiaomi_kernel_garnet")
    assert is_standard_android_name("kernel_nothing_sm7325")
    assert is_standard_android_name("proprietary_vendor_xiaomi_garnet")
    assert is_standard_android_name("vendor_xiaomi_garnet")
    assert not is_standard_android_name("garnet-notes")
    assert not is_standard_android_name("device_garnet")


def test_established_org_is_official_with_high_score() -> None:
    ev = evaluate_repository(make_repo(owner="LineageOS"), now=NOW)
    assert ev.classification is RepoClassification.OFFICIAL
    assert "LineageOS" in ev.classification_reason
    assert ev.confidence >= 80
    assert any(f.points == ORGANISATION_POINTS for f in ev.factors)


def test_established_org_lookup_is_case_insensitive() -> None:
    ev = evaluate_repository(make_repo(owner="lineageos"), now=NOW)
    assert ev.classification is RepoClassification.OFFICIAL


def test_themuppets_is_established_org() -> None:
    repo = make_repo(
        name="proprietary_vendor_xiaomi_garnet",
        owner="TheMuppets",
        kind=RepoKind.VENDOR,
        owner_type="Organization",
    )
    ev = evaluate_repository(repo, now=NOW)
    assert ev.classification is RepoClassification.OFFICIAL
    assert ev.confidence >= 80


def test_non_established_org_is_community() -> None:
    ev = evaluate_repository(
        make_repo(owner="SomeRomOrg", owner_type="Organization"), now=NOW
    )
    assert ev.classification is RepoClassification.COMMUNITY
    assert "not on the recognised" in ev.classification_reason


def test_org_without_android_signals_is_unverified() -> None:
    repo = make_repo(
        name="notes-app",
        owner="SomeOrg",
        owner_type="Organization",
        kind=RepoKind.OTHER,
    )
    ev = evaluate_repository(repo, now=NOW)
    assert ev.classification is RepoClassification.UNVERIFIED


def test_personal_account_standard_repo_is_personal_port() -> None:
    ev = evaluate_repository(
        make_repo(owner="someone", owner_type="User"), now=NOW
    )
    assert ev.classification is RepoClassification.PERSONAL
    assert "less verified" in ev.classification_reason


def test_personal_account_without_android_signals_is_unverified() -> None:
    repo = make_repo(
        name="my-notes",
        owner="someone",
        owner_type="User",
        kind=RepoKind.OTHER,
    )
    ev = evaluate_repository(repo, now=NOW)
    assert ev.classification is RepoClassification.UNVERIFIED


def test_unknown_owner_type_is_treated_conservatively_as_personal() -> None:
    ev = evaluate_repository(make_repo(owner="someone", owner_type=None), now=NOW)
    assert ev.classification is RepoClassification.PERSONAL
    assert any(f.label == "Owner type unknown" for f in ev.factors)


def test_stars_do_not_promote_classification_or_outrank_official() -> None:
    popular_personal = evaluate_repository(
        make_repo(owner="someone", owner_type="User", stars=100_000, forks=50_000),
        now=NOW,
    )
    official = evaluate_repository(make_repo(owner="LineageOS"), now=NOW)
    assert popular_personal.classification is RepoClassification.PERSONAL
    assert popular_personal.confidence < official.confidence
    pop_factor = next(f for f in popular_personal.factors if "Popularity" in f.label)
    assert pop_factor.points == POPULARITY_POINTS
    assert "does not establish trustworthiness" in pop_factor.detail


def test_archived_personal_repo_is_unverified_and_penalised() -> None:
    ev = evaluate_repository(
        make_repo(owner="someone", owner_type="User", archived=True), now=NOW
    )
    assert ev.classification is RepoClassification.UNVERIFIED
    assert any(f.points == ARCHIVED_POINTS for f in ev.factors)


def test_archived_known_org_stays_official_but_note_and_penalty() -> None:
    active = evaluate_repository(make_repo(owner="LineageOS", archived=False), now=NOW)
    archived = evaluate_repository(make_repo(owner="LineageOS", archived=True), now=NOW)
    assert archived.classification is RepoClassification.OFFICIAL
    assert "archived" in archived.classification_reason
    assert archived.confidence == active.confidence + ARCHIVED_POINTS


def test_fork_penalty() -> None:
    base = evaluate_repository(make_repo(owner="someone", owner_type="User"), now=NOW)
    fork = evaluate_repository(
        make_repo(owner="someone", owner_type="User", is_fork=True), now=NOW
    )
    assert fork.confidence == base.confidence + FORK_POINTS


def test_activity_tiers() -> None:
    fresh = evaluate_repository(make_repo(days_since_push=30), now=NOW)
    moderate = evaluate_repository(make_repo(days_since_push=300), now=NOW)
    stale = evaluate_repository(make_repo(days_since_push=500), now=NOW)
    abandoned = evaluate_repository(make_repo(days_since_push=900), now=NOW)
    assert fresh.confidence > moderate.confidence > stale.confidence
    assert any(f.points == STALE_POINTS for f in stale.factors)
    assert any(f.points == ABANDONED_POINTS for f in abandoned.factors)


def test_missing_dates_give_zero_activity_factor() -> None:
    ev = evaluate_repository(
        make_repo(days_since_push=None, created_days_ago=None), now=NOW
    )
    activity = next(f for f in ev.factors if f.label == "Activity")
    assert activity.points == 0


def test_confidence_is_clamped_between_0_and_100() -> None:
    worst = evaluate_repository(
        make_repo(
            name="random",
            owner="someone",
            owner_type="User",
            kind=RepoKind.OTHER,
            days_since_push=2000,
            created_days_ago=3000,
            archived=True,
            is_fork=True,
        ),
        now=NOW,
    )
    assert 0 <= worst.confidence <= 100
    assert worst.confidence == 0


def test_confidence_equals_clamped_sum_of_factors() -> None:
    ev = evaluate_repository(make_repo(owner="SomeOrg", owner_type="Organization"), now=NOW)
    total = sum(f.points for f in ev.factors)
    assert ev.confidence == max(0, min(100, total))


def test_evaluate_discovery_sorts_by_kind_then_trust() -> None:
    personal = make_repo(owner="someone", owner_type="User", name="device_xiaomi_garnet")
    official = make_repo(owner="LineageOS", name="android_device_xiaomi_garnet")
    personal.id = 2
    official.id = 1
    unverified = make_repo(
        name="weird", owner="someone", owner_type="User", kind=RepoKind.OTHER
    )
    unverified.id = 3
    kernel = make_repo(
        name="kernel_xiaomi_garnet", owner="LineageOS", kind=RepoKind.KERNEL
    )
    kernel.id = 4
    result = DiscoveryResult(
        device=DeviceInfo(codename="garnet"),
        repositories=[personal, unverified, kernel, official],  # deliberately unsorted
    )
    evaluated = evaluate_discovery(result, now=NOW)
    names = [r.full_name for r in evaluated.repositories]
    assert names == [
        "LineageOS/android_device_xiaomi_garnet",
        "someone/device_xiaomi_garnet",
        "LineageOS/kernel_xiaomi_garnet",
        "someone/weird",
    ]
    assert all(r.evaluation is not None for r in evaluated.repositories)
