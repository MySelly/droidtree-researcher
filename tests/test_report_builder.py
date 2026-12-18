"""Integration tests for the aggregate research report builder."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from droidtree.analyzers.report_builder import build_research_report
from droidtree.core.evaluation import evaluate_discovery
from droidtree.models.dependency import DependencyKind
from droidtree.models.repository import (
    DeviceInfo,
    DiscoveryResult,
    RepoKind,
    Repository,
)
from droidtree.models.rom import RomSupportStatus
from droidtree.models.version import EvidenceLevel, MaintenanceStatus

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def make_repo(
    full_name: str,
    *,
    repo_id: int,
    kind: RepoKind = RepoKind.OTHER,
    default_branch: str = "lineage-22.2",
    owner_type: str = "Organization",
    stars: int = 1,
) -> Repository:
    owner, name = full_name.split("/", 1)
    return Repository(
        id=repo_id,
        full_name=full_name,
        name=name,
        owner=owner,
        owner_type=owner_type,
        html_url=f"https://github.com/{full_name}",
        stars=stars,
        forks=0,
        created_at=NOW.replace(year=2022),
        pushed_at=NOW - timedelta(days=5),
        updated_at=NOW,
        default_branch=default_branch,
        kind=kind,
    )


def scenario_discovery() -> DiscoveryResult:
    result = DiscoveryResult(
        device=DeviceInfo(codename="garnet", manufacturer="xiaomi"),
        repositories=[
            make_repo(
                "LineageOS/android_device_xiaomi_garnet",
                repo_id=1,
                kind=RepoKind.DEVICE_TREE,
            ),
            make_repo(
                "someone/android_device_xiaomi_garnet",
                repo_id=2,
                kind=RepoKind.DEVICE_TREE,
                owner_type="User",
                stars=90000,
            ),
            make_repo(
                "LineageOS/android_kernel_xiaomi_sm7435",
                repo_id=3,
                kind=RepoKind.KERNEL,
            ),
            make_repo(
                "TheMuppets/proprietary_vendor_xiaomi_garnet",
                repo_id=4,
                kind=RepoKind.VENDOR,
            ),
            make_repo("LineageOS/android_hardware_xiaomi", repo_id=5),
        ],
    )
    return evaluate_discovery(result, now=NOW)


DEVICE_FILES = {
    "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_garnet.mk\n",
    "BoardConfig.mk": (
        "TARGET_BOARD_PLATFORM := lahaina\n"
        "TARGET_ARCH := arm64\n"
        "TARGET_KERNEL_SOURCE := kernel/xiaomi/sm7435\n"
    ),
    "device.mk": (
        "PRODUCT_SHIPPING_API_LEVEL := 31\n"
        "$(call inherit-product, vendor/xiaomi/garnet/garnet-vendor.mk)\n"
        "$(call inherit-product, hardware/dolby/dolby.mk)\n"
    ),
    "lineage_garnet.mk": (
        "$(call inherit-product, vendor/lineage/config/common_full_phone.mk)\n"
        "$(call inherit-product, device/xiaomi/garnet/device.mk)\n"
        "PRODUCT_NAME := lineage_garnet\n"
        "PRODUCT_DEVICE := garnet\n"
        "PRODUCT_MANUFACTURER := Xiaomi\n"
        "PRODUCT_BRAND := Redmi\n"
        "PRODUCT_MODEL := 2312DRA50G\n"
        'PRODUCT_BUILD_PROP_OVERRIDES += BuildFingerprint="X/Y/garnet:15/ID/INC:user/keys"\n'
    ),
    "lineage.dependencies": json.dumps(
        [
            {"repository": "android_kernel_xiaomi_sm7435", "target_path": "kernel/xiaomi/sm7435"},
            {"repository": "android_hardware_xiaomi", "target_path": "hardware/xiaomi"},
        ]
    ),
}


class FakeReportClient:
    def __init__(self, default_branch: str = "lineage-22.2") -> None:
        self.default_branch = default_branch

    def get_repository(self, full_name: str) -> dict:
        return {"default_branch": self.default_branch, "pushed_at": None}

    def get_raw_file(self, full_name: str, ref: str, path: str) -> str | None:
        if full_name.lower() == "lineageos/android_kernel_xiaomi_sm7435":
            if path == "Makefile":
                return "VERSION = 5\nPATCHLEVEL = 15\nSUBLEVEL = 100\nNAME = Test Kernel\n"
            return None
        return DEVICE_FILES.get(path)

    def get_branches(self, full_name: str) -> list[dict]:
        return [{"name": "lineage-22.2"}, {"name": "lineage-21"}]

    def get_commits(self, full_name: str, ref: str | None = None, *, per_page: int = 1):
        return [
            {
                "sha": "abcdef1234567890",
                "commit": {
                    "message": "garnet: latest fix",
                    "committer": {"date": NOW.isoformat()},
                },
            }
        ][:per_page]


def test_build_research_report_end_to_end() -> None:
    report = build_research_report(
        "garnet",
        FakeReportClient(),
        scenario_discovery(),
        checker=None,
        check_official=False,
        now=NOW,
    )

    assert report.generated_at == NOW
    assert report.codename == "garnet"
    assert report.device.manufacturer == "Xiaomi"
    assert report.device.manufacturer_inferred is False
    assert report.rom_flavor == "LineageOS"

    device_tree = report.device_tree_entry()
    assert device_tree is not None
    assert device_tree.repository.full_name == "LineageOS/android_device_xiaomi_garnet"
    assert device_tree.branch == "lineage-22.2"
    assert device_tree.branch_source == "default"
    assert device_tree.analysis is not None
    assert device_tree.analysis.soc_platform == "lahaina"
    assert device_tree.version is not None
    assert device_tree.version.android_version == 15
    assert device_tree.version.evidence_level is EvidenceLevel.VERIFIED
    assert device_tree.version.status is MaintenanceStatus.ACTIVE
    assert device_tree.version.outdated is True
    assert device_tree.repository.evaluation is not None
    assert device_tree.repository.evaluation.confidence > 0

    kernel_entries = report.by_role(DependencyKind.KERNEL)
    assert len(kernel_entries) == 1
    assert kernel_entries[0].repository.full_name == "LineageOS/android_kernel_xiaomi_sm7435"
    assert kernel_entries[0].analysis is not None
    assert kernel_entries[0].analysis.kernel_version == "5.15.100"

    vendor_entries = report.by_role(DependencyKind.VENDOR)
    assert len(vendor_entries) == 1
    assert vendor_entries[0].repository.full_name == "TheMuppets/proprietary_vendor_xiaomi_garnet"

    assert report.dependencies is not None
    assert report.unresolved_dependencies
    assert any("hardware/dolby" in item for item in report.unresolved_dependencies)

    categories = {issue.category for issue in report.issues}
    assert "dependency" in categories
    assert "android_version" in categories  # outdated warning
    assert "rom" in categories  # offline support unverified for LineageOS
    assert any(issue.severity == "warning" and "outdated" in issue.message for issue in report.issues)

    assert report.roms is not None
    lineage = next(item for item in report.roms.roms if item.rom == "LineageOS")
    assert lineage.support_status is RomSupportStatus.OFFICIAL_ORG_REPO

    assert "garnet" in report.summary
    assert "Android 15" in report.summary
    assert "unresolved dependencies" in report.summary

    # Full JSON round-trip works.
    assert type(report).model_validate_json(report.model_dump_json()) == report


def test_build_report_raises_when_no_device_tree_found() -> None:
    empty = DiscoveryResult(device=DeviceInfo(codename="garnet"), repositories=[])
    with pytest.raises(ValueError):
        build_research_report("garnet", FakeReportClient(), empty, check_official=False)
