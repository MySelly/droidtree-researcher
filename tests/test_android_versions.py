"""Tests for branch-name Android version conventions."""

import pytest

from droidtree.core.android_versions import (
    android_version_from_api_level,
    infer_android_version_from_branch,
)


@pytest.mark.parametrize(
    ("branch", "expected"),
    [
        ("lineage-20", 13),
        ("lineage-21.0", 14),
        ("lineage-22.1", 15),
        ("lineage-22.2", 15),
        ("lineage-23.0", 16),
        ("lineage-23.2", 16),
        ("lineage-24.0", 17),
        ("14.0", 14),
        ("15.0-garnet", 15),
        ("16.0-old", 16),
        ("16.0-qpr0", 16),
        ("17.0-5.10", 17),
        ("crdroid-15", 15),
        ("android-14", 14),
        ("android15", 15),
        ("a15", 15),
        ("v15", 15),
        ("aosp-15", 15),
        ("udc", 14),
        ("vic", 15),
        ("bka", 16),
        ("cnb", 17),
        ("vic-qpr1", 15),
    ],
)
def test_branch_name_versions(branch: str, expected: int) -> None:
    version, explanation = infer_android_version_from_branch(branch)
    assert version == expected
    assert explanation


@pytest.mark.parametrize(
    "branch",
    ["main", "master", "staging", "tmp", "wip", "lineage", "sm7435", "kernel_5.10", "random"],
)
def test_unknown_branch_names(branch: str) -> None:
    assert infer_android_version_from_branch(branch) == (None, None)


def test_lineage_explanation_mentions_formula() -> None:
    _, explanation = infer_android_version_from_branch("lineage-23.0")
    assert explanation is not None
    assert "lineage-23" in explanation and "Android 16" in explanation


def test_evolution_explanation_mentions_dessert() -> None:
    _, explanation = infer_android_version_from_branch("cnb")
    assert explanation is not None and "Cinnamon Bun" in explanation


def test_api_level_mapping() -> None:
    assert android_version_from_api_level(31) == 12
    assert android_version_from_api_level(34) == 14
    assert android_version_from_api_level(36) == 16
    assert android_version_from_api_level(99) is None
