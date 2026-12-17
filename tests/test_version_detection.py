"""Tests for Android version detection orchestration and file parsing."""

from datetime import datetime, timedelta, timezone

import pytest

from droidtree.analyzers.version_detection import (
    detect_android_version,
    infer_version_from_commit,
    parse_android_products,
    parse_build_hints,
)
from droidtree.core.github import GitHubRateLimitError
from droidtree.models.version import EvidenceLevel, MaintenanceStatus

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def iso_days_ago(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def branch(name: str) -> dict:
    return {"name": name, "commit": {"sha": "abc123"}}


def commit(sha: str, days_ago: int, message: str) -> dict:
    return {
        "sha": sha,
        "commit": {
            "message": message,
            "committer": {"date": iso_days_ago(days_ago)},
            "author": {"date": iso_days_ago(days_ago)},
        },
    }


class FakeVersionClient:
    def __init__(
        self,
        *,
        default_branch: str = "lineage-22.2",
        branches: list[str] | None = None,
        commits: dict[str, list[dict]] | None = None,
        files: dict[str, str] | None = None,
        pushed_at: str | None = None,
        rate_limit_on_call: int | None = None,
    ) -> None:
        self.repo = {"default_branch": default_branch, "pushed_at": pushed_at}
        branch_names = branches if branches is not None else ["lineage-22.2"]
        self.branch_items = [branch(name) for name in branch_names]
        self.commits = commits or {}
        self.files = files or {}
        self.commit_calls: list[tuple[str, int]] = []
        self.rate_limit_on_call = rate_limit_on_call

    def get_repository(self, full_name: str) -> dict:
        return self.repo

    def get_branches(self, full_name: str) -> list[dict]:
        return self.branch_items

    def get_commits(self, full_name: str, ref: str | None = None, *, per_page: int = 1):
        call_number = len(self.commit_calls) + 1
        self.commit_calls.append((ref or "", per_page))
        if self.rate_limit_on_call == call_number:
            raise GitHubRateLimitError("rate limited")
        return self.commits.get(ref or "", [])[:per_page]

    def get_raw_file(self, full_name: str, ref: str, path: str) -> str | None:
        return self.files.get(path)


# ----------------------------------------------------------------- pure parsing


def test_parse_android_products() -> None:
    text = "PRODUCT_MAKEFILES := \\\n    $(LOCAL_DIR)/lineage_Spacewar.mk\n    $(LOCAL_DIR)/crdroid_Spacewar.mk\n"
    assert parse_android_products(text) == ["lineage_Spacewar.mk", "crdroid_Spacewar.mk"]


def test_parse_build_hints_fingerprint_shipping_and_explicit() -> None:
    text = (
        'PRODUCT_BUILD_PROP_OVERRIDES += \\\n'
        '    BuildFingerprint="Nothing/Spacewar/Spacewar:15/AQ3A.240929.001/2604161140:user/release-keys"\n'
        'PRODUCT_SHIPPING_API_LEVEL := 31\n'
        'TARGET_PLATFORM_VERSION := 16\n'
    )
    hints = parse_build_hints("device.mk", text)
    assert [h.version for h in hints.fingerprints] == [15]
    assert [h.version for h in hints.explicit] == [16]
    assert hints.shipping_api_level == 31
    assert hints.shipping_api_file == "device.mk"


def test_parse_build_hints_ro_properties() -> None:
    text = (
        "PRODUCT_PROPERTY_OVERRIDES += ro.build.version.release=14\n"
        "PRODUCT_PROPERTY_OVERRIDES += ro.build.version.sdk=35\n"
    )
    hints = parse_build_hints("device.mk", text)
    versions = sorted(h.version for h in hints.explicit)
    assert versions == [14, 15]


def test_parse_build_hints_ignores_invalid_versions() -> None:
    hints = parse_build_hints(
        "device.mk",
        'BuildFingerprint="a/b/c:99/id/inc:user/keys"\nTARGET_PLATFORM_VERSION := 5\n',
    )
    assert hints.fingerprints == []
    assert hints.explicit == []


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Spacewar: Build missing libraries for 14 QPR3", 14),
        ("garnet: initial bringup for Android 15", 15),
        ("bringup on A14", 14),
        ("AOSP 13 compat fixes", 13),
        ("fix camera and audio", None),
        ("kernel: update to 5.10", None),
    ],
)
def test_infer_version_from_commit(message: str, expected: int | None) -> None:
    result = infer_version_from_commit(message)
    if expected is None:
        assert result is None
    else:
        assert result is not None and result[0] == expected


# ------------------------------------------------------------- full detection


def test_corroborated_branch_and_fingerprint_is_verified() -> None:
    client = FakeVersionClient(
        branches=["lineage-21", "lineage-22.2"],
        commits={"lineage-22.2": [commit("aaa", 10, "latest fix")]},
        files={
            "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_garnet.mk\n",
            "lineage_garnet.mk": 'BuildFingerprint="X/Y/garnet:15/ID/INC:user/release-keys"\n',
        },
    )
    report = detect_android_version("LineageOS/android_device_xiaomi_garnet", client, now=NOW)
    assert report.android_version == 15
    assert report.evidence_level is EvidenceLevel.VERIFIED
    assert report.latest_branch_android_version == 15
    assert report.last_maintained_version == 15
    assert report.status is MaintenanceStatus.ACTIVE
    assert report.outdated is True
    levels = {ev.level for ev in report.evidences}
    assert EvidenceLevel.INFERRED_BRANCH in levels
    assert EvidenceLevel.INFERRED_BUILD_FILE in levels
    assert EvidenceLevel.VERIFIED in levels
    assert "Last maintained for Android 15. No verified Android 16 or newer support detected." in report.summary
    assert "targets Android 15 (verified)" in report.summary


def test_branch_only_is_inferred_from_branch() -> None:
    client = FakeVersionClient(
        default_branch="lineage-23.0",
        branches=["lineage-23.0"],
        commits={"lineage-23.0": [commit("a", 5, "fix")]},
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.android_version == 16
    assert report.evidence_level is EvidenceLevel.INFERRED_BRANCH
    assert report.outdated is True  # newest tracked is Android 17


def test_stale_fingerprint_disagreement_uses_branch_and_warns() -> None:
    client = FakeVersionClient(
        default_branch="17.0",
        branches=["17.0"],
        commits={"17.0": [commit("a", 2, "fix")]},
        files={
            "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_X.mk\n",
            "lineage_X.mk": 'BuildFingerprint="Nothing/Spacewar/Spacewar:15/ID/INC:user/keys"\n',
        },
    )
    report = detect_android_version("crdroidandroid/android_device_nothing_Spacewar", client, now=NOW)
    assert report.android_version == 17
    assert report.evidence_level is EvidenceLevel.INFERRED_BRANCH
    assert report.outdated is False
    assert any("stale" in note for note in report.notes)


def test_build_file_only_is_inferred_from_build_file() -> None:
    client = FakeVersionClient(
        default_branch="main",
        branches=["main"],
        commits={"main": [commit("a", 3, "fix")]},
        files={"device.mk": 'BuildFingerprint="X/Y/z:15/ID/INC:user/keys"\n'},
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.android_version == 15
    assert report.evidence_level is EvidenceLevel.INFERRED_BUILD_FILE


def test_commit_history_fallback_is_estimated() -> None:
    client = FakeVersionClient(
        default_branch="main",
        branches=["main"],
        commits={"main": [commit("abc1234", 4, "initial bringup for Android 14")]},
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.android_version == 14
    assert report.evidence_level is EvidenceLevel.ESTIMATED
    assert any(ev.source == "commit history" for ev in report.evidences)


def test_explicit_build_variable_wins_and_notes_branch_disagreement() -> None:
    client = FakeVersionClient(
        default_branch="lineage-21",
        branches=["lineage-21"],
        commits={"lineage-21": [commit("a", 3, "fix")]},
        files={"BoardConfig.mk": "TARGET_PLATFORM_VERSION := 16\n"},
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.android_version == 16
    assert report.evidence_level is EvidenceLevel.VERIFIED
    assert any("explicit declaration is used" in note for note in report.notes)


def test_abandoned_branch_reports_estimated_stop_date() -> None:
    stop_days = 800
    stop_date = (NOW - timedelta(days=stop_days)).strftime("%Y-%m-%d")
    client = FakeVersionClient(
        default_branch="lineage-21",
        branches=["lineage-21"],
        commits={"lineage-21": [commit("a", stop_days, "last fix")]},
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.status is MaintenanceStatus.ABANDONED
    assert f"stopped around {stop_date}" in report.status_reason
    assert report.last_maintained_version == 14
    assert report.last_maintained_at is not None
    assert report.outdated is True
    assert "Last maintained for Android 14. No verified Android 15 or newer support detected." in report.summary
    assert f"stopped around {stop_date}" in report.summary


def test_stale_branch_status() -> None:
    client = FakeVersionClient(
        default_branch="lineage-22.2",
        branches=["lineage-22.2"],
        commits={"lineage-22.2": [commit("a", 300, "old fix")]},
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.status is MaintenanceStatus.STALE
    assert "slowed or stalled" in report.status_reason


def test_shipping_api_level_is_not_used_as_target_version() -> None:
    client = FakeVersionClient(
        default_branch="main",
        branches=["main"],
        commits={"main": [commit("a", 10, "no version mentioned")]},
        files={"device.mk": "PRODUCT_SHIPPING_API_LEVEL := 31\n"},
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.android_version is None
    assert report.evidence_level is None
    assert report.shipping_api_level == 31
    assert report.shipping_api_note is not None
    assert "not the branch's current build target" in report.shipping_api_note
    assert "Could not determine an Android version" in report.summary


def test_recent_repo_activity_does_not_imply_newer_android_support() -> None:
    client = FakeVersionClient(
        default_branch="lineage-21",
        branches=["lineage-21"],
        commits={"lineage-21": [commit("a", 200, "maintenance")]},
        pushed_at=iso_days_ago(5),
    )
    report = detect_android_version("o/r", client, now=NOW)
    assert report.outdated is True
    assert any("does not mean newer Android versions are supported" in note for note in report.notes)


def test_branch_lookup_cap_marks_skipped_branches() -> None:
    names = ["17.0", "16.0", "15.0", "14.0"]
    client = FakeVersionClient(
        default_branch="17.0",
        branches=names,
        commits={name: [commit("a", 5, "fix")] for name in names},
    )
    report = detect_android_version("o/r", client, now=NOW, max_branch_lookups=2)
    assert len(client.commit_calls) == 2
    skipped = [b for b in report.branches if b.commit_lookup_skipped]
    assert len(skipped) == 2
    assert all("branch lookup limit 2 reached" in b.commit_lookup_skipped for b in skipped)
    assert report.status is MaintenanceStatus.ACTIVE


def test_rate_limit_during_commit_lookup_is_recorded_as_note() -> None:
    client = FakeVersionClient(
        default_branch="17.0",
        branches=["17.0", "16.0"],
        commits={"17.0": [commit("a", 5, "fix")], "16.0": [commit("b", 5, "fix")]},
        rate_limit_on_call=1,
    )
    report = detect_android_version("o/r", client, now=NOW, max_branch_lookups=5)
    assert report.status is MaintenanceStatus.UNKNOWN
    assert any("Stopped fetching branch commit dates" in note for note in report.notes)
    assert len(client.commit_calls) == 1  # stopped trying after rate limit


def test_explicit_branch_selection_overrides_default() -> None:
    client = FakeVersionClient(
        default_branch="lineage-23.0",
        branches=["lineage-23.0", "lineage-21"],
        commits={
            "lineage-23.0": [commit("a", 5, "fix")],
            "lineage-21": [commit("b", 30, "fix")],
        },
    )
    report = detect_android_version("o/r", client, branch="lineage-21", now=NOW)
    assert report.selected_branch == "lineage-21"
    assert report.android_version == 14
    assert report.latest_branch_android_version == 16
    assert report.last_maintained_version == 16  # newest commit among versioned branches


def test_invalid_repository_name() -> None:
    client = FakeVersionClient()
    with pytest.raises(ValueError):
        detect_android_version("not-a-repo", client, now=NOW)
