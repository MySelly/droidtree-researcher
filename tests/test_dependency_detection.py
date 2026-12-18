"""Tests for dependency relationship detection."""

import json

import pytest

from droidtree.analyzers.dependency_detection import (
    candidate_repository_names,
    dependency_kind_for_path,
    detect_dependencies,
    extract_github_repositories,
    normalize_target_path,
    parse_dependency_file,
    self_device_path,
)
from droidtree.core.github import GitHubNotFoundError
from droidtree.models.dependency import DependencyKind, MatchStatus
from droidtree.models.repository import RepoKind, Repository


def make_repo(
    full_name: str,
    *,
    repo_id: int = 1,
    kind: RepoKind = RepoKind.OTHER,
    stars: int = 0,
) -> Repository:
    owner, name = full_name.split("/", 1)
    return Repository(
        id=repo_id,
        full_name=full_name,
        name=name,
        owner=owner,
        owner_type="Organization",
        html_url=f"https://github.com/{full_name}",
        stars=stars,
        kind=kind,
    )


ANALYZED_REPO = "LineageOS/android_device_xiaomi_garnet"


class FakeDepsClient:
    def __init__(
        self,
        files: dict[str, str],
        default_branch: str = "lineage-24.0",
        repository_metadata: dict[str, dict] | None = None,
    ) -> None:
        self.files = files
        self.default_branch = default_branch
        self.repository_metadata = repository_metadata or {}

    def get_repository(self, full_name: str) -> dict:
        if full_name == ANALYZED_REPO:
            return {"default_branch": self.default_branch, "pushed_at": None}
        if full_name in self.repository_metadata:
            return self.repository_metadata[full_name]
        raise GitHubNotFoundError(f"Not Found: {full_name}")

    def get_raw_file(self, full_name: str, ref: str, path: str) -> str | None:
        return self.files.get(path)


def api_repository(repo_id: int, full_name: str, stars: int = 0) -> dict:
    owner, name = full_name.split("/", 1)
    return {
        "id": repo_id,
        "full_name": full_name,
        "name": name,
        "owner": {"login": owner, "type": "Organization"},
        "html_url": f"https://github.com/{full_name}",
        "stargazers_count": stars,
        "forks_count": 0,
        "topics": [],
        "default_branch": "lineage-24.0",
    }


# ---------------------------------------------------------------- pure parsers


def test_parse_dependency_file_accepts_absolute_and_relative_names() -> None:
    text = json.dumps(
        [
            {"repository": "crdroidandroid/android_hardware_nothing", "target_path": "hardware/nothing"},
            {"repository": "android_kernel_xiaomi_sm7435", "target_path": "kernel/xiaomi/sm7435"},
            {"repository": "repo.git", "target_path": None},
        ]
    )
    entries, warnings = parse_dependency_file(text)
    assert [e.repository for e in entries] == [
        "crdroidandroid/android_hardware_nothing",
        "android_kernel_xiaomi_sm7435",
        "repo",
    ]
    assert entries[0].target_path == "hardware/nothing"
    assert warnings == []


def test_parse_dependency_file_warnings() -> None:
    entries, warnings = parse_dependency_file("{not json")
    assert entries == []
    assert "invalid JSON" in warnings[0]

    entries, warnings = parse_dependency_file('{"repository": "x/y"}')
    assert entries == []
    assert "JSON list" in warnings[0]

    entries, warnings = parse_dependency_file(
        '["notobj", {"target_path": "x"}, {"repository": "bad/name/extra"}]'
    )
    assert entries == []
    assert len(warnings) == 3


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("kernel/xiaomi/sm7435", DependencyKind.KERNEL),
        ("kernel/xiaomi/garnet-devicetrees", DependencyKind.KERNEL),
        ("vendor/xiaomi/garnet", DependencyKind.VENDOR),
        ("vendor/bcr", DependencyKind.VENDOR),
        ("vendor/lineage/config", DependencyKind.PLATFORM),
        ("vendor/qcom/opensource/foo", DependencyKind.PLATFORM),
        ("device/xiaomi/garnet", DependencyKind.DEVICE),
        ("hardware/xiaomi", DependencyKind.HARDWARE),
        ("hardware/qcom-caf/common", DependencyKind.HARDWARE),
        ("frameworks/native/build/foo", DependencyKind.PLATFORM),
        ("$(SRC_TARGET_DIR)/product/core_64_bit", DependencyKind.PLATFORM),
        ("something/else", DependencyKind.UNKNOWN),
    ],
)
def test_dependency_kind_for_path(path: str, expected: DependencyKind) -> None:
    assert dependency_kind_for_path(path) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("vendor/xiaomi/garnet/garnet-vendor.mk", "vendor/xiaomi/garnet"),
        ("device/xiaomi/garnet/device.mk", "device/xiaomi/garnet"),
        ("hardware/qcom-caf/common/common.mk", "hardware/qcom-caf/common"),
        ("vendor/lineage/config/common_full_phone.mk", "vendor/lineage/config"),
        ("frameworks/native/build/phone-xhdpi-6144-dalvik-heap.mk", "frameworks/native/build"),
        ("kernel/xiaomi/sm7435", "kernel/xiaomi/sm7435"),
    ],
)
def test_normalize_target_path(raw: str, expected: str) -> None:
    assert normalize_target_path(raw) == expected


def test_extract_github_repositories() -> None:
    text = (
        "see https://github.com/LineageOS/android_hardware_xiaomi and "
        "https://github.com/Foo/Bar.git. duplicate https://github.com/LineageOS/android_hardware_xiaomi"
    )
    assert extract_github_repositories(text) == [
        "LineageOS/android_hardware_xiaomi",
        "Foo/Bar",
    ]


def test_self_device_path() -> None:
    assert self_device_path("LineageOS/android_device_xiaomi_garnet") == (
        "device/xiaomi/garnet",
        "garnet",
    )
    path, code = self_device_path("crdroidandroid/android_device_nothing_Spacewar")
    assert path == "device/nothing/spacewar"
    assert code == "spacewar"
    assert self_device_path("LineageOS/android_kernel_xiaomi_sm7435")[1] == "sm7435"


def test_candidate_repository_names() -> None:
    kernel_names = candidate_repository_names(
        DependencyKind.KERNEL, "kernel/xiaomi/sm7435", "garnet"
    )
    assert kernel_names[:2] == [
        "android_kernel_xiaomi_sm7435",
        "kernel_xiaomi_sm7435",
    ]
    assert "android_xiaomi_kernel_garnet" in kernel_names
    assert "android_kernel_xiaomi_garnet" in kernel_names

    vendor_names = candidate_repository_names(
        DependencyKind.VENDOR, "vendor/xiaomi/garnet", "garnet"
    )
    assert vendor_names == [
        "proprietary_vendor_xiaomi_garnet",
        "vendor_xiaomi_garnet",
        "android_vendor_xiaomi_garnet",
    ]

    hardware_names = candidate_repository_names(
        DependencyKind.HARDWARE, "hardware/xiaomi", "garnet"
    )
    assert hardware_names == ["android_hardware_xiaomi", "hardware_xiaomi"]

    assert candidate_repository_names(DependencyKind.PLATFORM, "vendor/lineage/config", "garnet") == []


# ------------------------------------------------------------------ integration


def scenario_files() -> dict[str, str]:
    return {
        "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_garnet.mk\n",
        "BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/xiaomi/sm7435\n",
        "device.mk": (
            "$(call inherit-product, vendor/xiaomi/garnet/garnet-vendor.mk)\n"
            "# docs: https://github.com/LineageOS/android_hardware_xiaomi\n"
        ),
        "lineage_garnet.mk": (
            "$(call inherit-product, $(SRC_TARGET_DIR)/product/core_64_bit.mk)\n"
            "$(call inherit-product, device/xiaomi/garnet/device.mk)\n"
            "$(call inherit-product, vendor/lineage/config/common_full_phone.mk)\n"
            "$(call inherit-product, frameworks/native/build/phone-xhdpi-6144-dalvik-heap.mk)\n"
            "PRODUCT_NAME := lineage_garnet\n"
        ),
        "lineage.dependencies": json.dumps(
            [
                {"repository": "android_hardware_xiaomi", "target_path": "hardware/xiaomi"},
                {"repository": "android_kernel_xiaomi_sm7435", "target_path": "kernel/xiaomi/sm7435"},
                {"repository": "android_missing_thing", "target_path": "hardware/missing"},
            ]
        ),
    }


def scenario_discovered() -> list[Repository]:
    return [
        make_repo("LineageOS/android_device_xiaomi_garnet", repo_id=1, kind=RepoKind.DEVICE_TREE),
        make_repo("LineageOS/android_kernel_xiaomi_sm7435", repo_id=2, kind=RepoKind.KERNEL, stars=32),
        make_repo("someone/kernel_xiaomi_sm7435", repo_id=3, kind=RepoKind.KERNEL, stars=900),
        make_repo(
            "TheMuppets/proprietary_vendor_xiaomi_garnet",
            repo_id=4,
            kind=RepoKind.VENDOR,
            stars=1,
        ),
        make_repo(
            "someone/proprietary_vendor_xiaomi_garnet",
            repo_id=5,
            kind=RepoKind.VENDOR,
            stars=400,
        ),
        make_repo("LineageOS/android_hardware_xiaomi", repo_id=6),
    ]


def find_dep(report, kind, target_path):
    for dep in report.dependencies:
        if dep.kind is kind and dep.target_path == target_path:
            return dep
    raise AssertionError(f"dependency {kind} {target_path} not found")


def test_full_dependency_detection_scenario() -> None:
    client = FakeDepsClient(scenario_files())
    report = detect_dependencies(
        "LineageOS/android_device_xiaomi_garnet",
        client,
        discovered=scenario_discovered(),
        codename="garnet",
    )

    assert report.codename == "garnet"
    assert report.rom_flavor == "LineageOS"
    assert report.dependency_files == ["lineage.dependencies"]
    assert report.searched_codename == "garnet"
    assert report.discovery_repository_count == 6

    kernel = find_dep(report, DependencyKind.KERNEL, "kernel/xiaomi/sm7435")
    assert kernel.status is MatchStatus.VERIFIED
    assert kernel.repository == "LineageOS/android_kernel_xiaomi_sm7435"
    assert kernel.matched_repository is not None
    assert kernel.matched_repository.full_name == "LineageOS/android_kernel_xiaomi_sm7435"
    assert "lineage.dependencies" in kernel.sources
    assert "BoardConfig.mk (TARGET_KERNEL_SOURCE)" in kernel.sources
    assert any("TARGET_KERNEL_SOURCE" in item for item in kernel.evidence)

    hardware = find_dep(report, DependencyKind.HARDWARE, "hardware/xiaomi")
    assert hardware.status is MatchStatus.VERIFIED
    assert hardware.matched_repository is not None
    assert hardware.matched_repository.full_name == "LineageOS/android_hardware_xiaomi"
    # Explicit dependencies JSON and GitHub URL mention were coalesced.
    assert "lineage.dependencies" in hardware.sources
    assert "device.mk" in hardware.sources
    assert any("GitHub URL" in item for item in hardware.evidence)

    missing = find_dep(report, DependencyKind.HARDWARE, "hardware/missing")
    assert missing.status is MatchStatus.VERIFIED
    assert missing.matched_repository is None
    assert any("not found in GitHub discovery results" in item for item in missing.evidence)

    vendor = find_dep(report, DependencyKind.VENDOR, "vendor/xiaomi/garnet")
    assert vendor.status is MatchStatus.INFERRED
    assert vendor.matched_repository is not None
    # Known organisation (TheMuppets) wins over a personal repo with more stars.
    assert vendor.matched_repository.full_name == "TheMuppets/proprietary_vendor_xiaomi_garnet"
    assert "someone/proprietary_vendor_xiaomi_garnet" in vendor.other_matches
    assert any("inherit-product" in item for item in vendor.evidence)

    platform = find_dep(report, DependencyKind.PLATFORM, "$(SRC_TARGET_DIR)/product")
    assert platform.status is MatchStatus.PLATFORM_PROVIDED
    assert find_dep(report, DependencyKind.PLATFORM, "vendor/lineage/config").status is MatchStatus.PLATFORM_PROVIDED
    assert (
        find_dep(report, DependencyKind.PLATFORM, "frameworks/native/build").status
        is MatchStatus.PLATFORM_PROVIDED
    )

    # Self device path is not a dependency.
    assert not any(
        dep.target_path == "device/xiaomi/garnet" for dep in report.dependencies
    )
    assert any("self-reference" in note for note in report.notes)

    assert "3 verified, 1 inferred, 0 unresolved, 3 shared-platform" in report.summary


def test_inferred_matching_prefers_same_owner_and_known_org() -> None:
    files = {
        "BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/xiaomi/sm7435\n",
        "device.mk": "$(call inherit-product, vendor/xiaomi/garnet/garnet-vendor.mk)\n",
    }
    discovered = [
        make_repo("OtherOrg/android_kernel_xiaomi_sm7435", repo_id=1, stars=5000),
        make_repo("LineageOS/android_kernel_xiaomi_sm7435", repo_id=2, stars=1),
        make_repo("someone/proprietary_vendor_xiaomi_garnet", repo_id=3, stars=5000),
        make_repo("TheMuppets/proprietary_vendor_xiaomi_garnet", repo_id=4, stars=0),
    ]
    client = FakeDepsClient(files)
    report = detect_dependencies(
        "LineageOS/android_device_xiaomi_garnet",
        client,
        discovered=discovered,
        codename="garnet",
    )
    kernel = find_dep(report, DependencyKind.KERNEL, "kernel/xiaomi/sm7435")
    assert kernel.status is MatchStatus.INFERRED
    assert kernel.matched_repository is not None
    assert kernel.matched_repository.full_name == "LineageOS/android_kernel_xiaomi_sm7435"
    assert "OtherOrg/android_kernel_xiaomi_sm7435" in kernel.other_matches

    vendor = find_dep(report, DependencyKind.VENDOR, "vendor/xiaomi/garnet")
    assert vendor.matched_repository is not None
    assert vendor.matched_repository.full_name == "TheMuppets/proprietary_vendor_xiaomi_garnet"
    assert "someone/proprietary_vendor_xiaomi_garnet" in vendor.other_matches


def test_unresolved_inferred_dependency_has_suggestion() -> None:
    client = FakeDepsClient({"BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/xiaomi/sm7435\n"})
    report = detect_dependencies(
        "LineageOS/android_device_xiaomi_garnet",
        client,
        discovered=[],
        codename="garnet",
    )
    kernel = find_dep(report, DependencyKind.KERNEL, "kernel/xiaomi/sm7435")
    assert kernel.status is MatchStatus.UNRESOLVED
    assert kernel.matched_repository is None
    assert kernel.suggested_repository == "LineageOS/android_kernel_xiaomi_sm7435"
    assert any("No matching repository" in item for item in kernel.evidence)


def test_discovery_skipped_leaves_inferred_unresolved() -> None:
    files = {"device.mk": "$(call inherit-product, vendor/xiaomi/garnet/garnet-vendor.mk)\n"}
    client = FakeDepsClient(files)
    report = detect_dependencies(
        "LineageOS/android_device_xiaomi_garnet", client, discovered=None, codename="garnet"
    )
    assert report.discovery_repository_count is None
    assert report.searched_codename is None
    vendor = find_dep(report, DependencyKind.VENDOR, "vendor/xiaomi/garnet")
    assert vendor.status is MatchStatus.UNRESOLVED
    assert vendor.suggested_repository == "LineageOS/proprietary_vendor_xiaomi_garnet"
    assert any("GitHub discovery was not run" in item for item in vendor.evidence)
    assert any("GitHub discovery was not run" in note for note in report.notes)


def test_relative_explicit_name_lists_other_owner_as_candidate_only() -> None:
    files = {
        "lineage.dependencies": json.dumps(
            [
                {
                    "repository": "proprietary_vendor_xiaomi_garnet",
                    "target_path": "vendor/xiaomi/garnet",
                }
            ]
        )
    }
    discovered = [make_repo("TheMuppets/proprietary_vendor_xiaomi_garnet", repo_id=1)]
    client = FakeDepsClient(files)
    report = detect_dependencies(
        "LineageOS/android_device_xiaomi_garnet", client, discovered=discovered, codename="garnet"
    )
    vendor = find_dep(report, DependencyKind.VENDOR, "vendor/xiaomi/garnet")
    assert vendor.status is MatchStatus.VERIFIED
    assert vendor.repository == "LineageOS/proprietary_vendor_xiaomi_garnet"
    # A same-named repo under another owner is a candidate, never assumed to be the match.
    assert vendor.matched_repository is None
    assert vendor.other_matches == ["TheMuppets/proprietary_vendor_xiaomi_garnet"]
    assert any("not assumed to be the referenced repository" in item for item in vendor.evidence)
    assert any("returned 404" in item for item in vendor.evidence)


def test_explicit_reference_verified_directly_via_api_when_not_discovered() -> None:
    files = {
        "lineage.dependencies": json.dumps(
            [{"repository": "android_kernel_xiaomi_sm7435", "target_path": "kernel/xiaomi/sm7435"}]
        )
    }
    client = FakeDepsClient(
        files,
        repository_metadata={
            "LineageOS/android_kernel_xiaomi_sm7435": api_repository(
                77, "LineageOS/android_kernel_xiaomi_sm7435", stars=21
            )
        },
    )
    report = detect_dependencies(
        ANALYZED_REPO, client, discovered=[], codename="garnet"
    )
    kernel = find_dep(report, DependencyKind.KERNEL, "kernel/xiaomi/sm7435")
    assert kernel.status is MatchStatus.VERIFIED
    assert kernel.matched_repository is not None
    assert kernel.matched_repository.full_name == "LineageOS/android_kernel_xiaomi_sm7435"
    assert kernel.matched_repository.evaluation is not None
    assert kernel.matched_repository.evaluation.classification.value == "official"
    assert any("Verified directly via GitHub repository API lookup" in item for item in kernel.evidence)


def test_dependency_file_with_only_self_github_url_is_ignored() -> None:
    files = {
        "device.mk": "repo: https://github.com/LineageOS/android_device_xiaomi_garnet\n",
    }
    client = FakeDepsClient(files)
    report = detect_dependencies(
        "LineageOS/android_device_xiaomi_garnet", client, discovered=[], codename="garnet"
    )
    assert report.dependencies == []
    assert any("analyzed repository itself" in note for note in report.notes)


def test_invalid_repository_name() -> None:
    client = FakeDepsClient({})
    with pytest.raises(ValueError):
        detect_dependencies("bad", client)
