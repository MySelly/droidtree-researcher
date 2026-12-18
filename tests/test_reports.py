"""Tests for JSON/HTML/TXT report rendering."""

import json
from datetime import datetime, timezone

import pytest

from droidtree.core.evaluation import evaluate_repository
from droidtree.models.analysis import RepositoryAnalysis
from droidtree.models.dependency import (
    Dependency,
    DependencyKind,
    DependencyReport,
    MatchStatus,
)
from droidtree.models.report import (
    CompatibilityIssue,
    ResearchReport,
    SelectedRepository,
)
from droidtree.models.repository import DeviceInfo, RepoKind, Repository
from droidtree.models.rom import (
    OfficialCheckOutcome,
    OfficialCheckResult,
    RomProjectResult,
    RomResearchReport,
    RomSupportStatus,
)
from droidtree.models.version import (
    BranchInfo,
    EvidenceLevel,
    MaintenanceStatus,
    VersionEvidence,
    VersionReport,
)
from droidtree.reports.render import (
    render_html,
    render_json,
    render_report,
    render_text,
)

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def sample_report() -> ResearchReport:
    repo = Repository(
        id=1,
        full_name="LineageOS/android_device_xiaomi_garnet",
        name="android_device_xiaomi_garnet",
        owner="LineageOS",
        owner_type="Organization",
        html_url="https://github.com/LineageOS/android_device_xiaomi_garnet",
        description="Device tree <script>alert(1)</script>",
        stars=42,
        forks=7,
        created_at=datetime(2022, 1, 1, tzinfo=timezone.utc),
        updated_at=NOW,
        pushed_at=NOW,
        default_branch="lineage-24.0",
        kind=RepoKind.DEVICE_TREE,
    )
    repo.evaluation = evaluate_repository(repo, now=NOW)
    repo.rom_project = "LineageOS"

    kernel_repo = Repository(
        id=2,
        full_name="LineageOS/android_kernel_xiaomi_sm7435",
        name="android_kernel_xiaomi_sm7435",
        owner="LineageOS",
        owner_type="Organization",
        html_url="https://github.com/LineageOS/android_kernel_xiaomi_sm7435",
        stars=21,
        forks=4,
        kind=RepoKind.KERNEL,
    )
    kernel_repo.evaluation = evaluate_repository(kernel_repo, now=NOW)

    version = VersionReport(
        repository=repo.full_name,
        selected_branch="lineage-24.0",
        default_branch="lineage-24.0",
        android_version=17,
        evidence_level=EvidenceLevel.VERIFIED,
        evidences=[
            VersionEvidence(
                level=EvidenceLevel.VERIFIED,
                source="corroborated",
                detail="Branch name and build fingerprint both indicate Android 17",
                android_version=17,
            )
        ],
        branches=[
            BranchInfo(
                name="lineage-24.0",
                android_version=17,
                is_default=True,
                last_commit_at=NOW,
                last_commit_subject="garnet: fix",
            )
        ],
        latest_branch_android_version=17,
        last_maintained_version=17,
        last_maintained_at=NOW,
        status=MaintenanceStatus.ACTIVE,
        status_reason="Branch 'lineage-24.0' is actively maintained.",
        summary="Branch 'lineage-24.0' targets Android 17 (verified).",
    )
    analysis = RepositoryAnalysis(
        repository=repo.full_name,
        branch="lineage-24.0",
        files_fetched=["BoardConfig.mk", "device.mk"],
        codename="garnet",
        manufacturer="Xiaomi",
        brand="Redmi",
        model="2312DRA50G",
        soc_platform="parrot",
        target_arch="arm64",
        target_arch_variant="armv8-a-branchprot",
        abis=["arm64-v8a"],
        kernel_source="kernel/xiaomi/sm7435",
        kernel_configs=["gki_defconfig"],
        kernel_clang_version="r510928",
        shipping_api_level=31,
        rom_flavor="LineageOS",
        proprietary_file_count=10,
        proprietary_path_prefixes=["vendor/lib64"],
        android_bp_module_count=2,
        android_bp_modules=["libfoo", "libbar"],
    )
    dependencies = DependencyReport(
        repository=repo.full_name,
        branch="lineage-24.0",
        codename="garnet",
        dependencies=[
            Dependency(
                kind=DependencyKind.KERNEL,
                target_path="kernel/xiaomi/sm7435",
                repository=kernel_repo.full_name,
                matched_repository=kernel_repo,
                status=MatchStatus.VERIFIED,
                sources=["lineage.dependencies"],
                evidence=["Explicit repository reference"],
            )
        ],
        summary="1 dependencies found.",
    )
    roms = RomResearchReport(
        codename="garnet",
        roms=[
            RomProjectResult(
                rom="LineageOS",
                official_orgs=["lineageos"],
                support_status=RomSupportStatus.OFFICIAL_VERIFIED,
                support_detail="LineageOS wiki device page exists",
                official_check=OfficialCheckResult(
                    outcome=OfficialCheckOutcome.SUPPORTED,
                    url="https://wiki.lineageos.org/devices/garnet/",
                    detail="LineageOS wiki device page exists",
                ),
                official_repositories=[repo.full_name],
            )
        ],
        unofficial_ports=["someone/device_xiaomi_garnet"],
        related_code_repositories=[kernel_repo.full_name],
        summary="ROM research for 'garnet'.",
    )
    return ResearchReport(
        generated_at=NOW,
        codename="garnet",
        device=DeviceInfo(
            codename="garnet",
            manufacturer="Xiaomi",
            manufacturer_inferred=False,
            evidence=["PRODUCT_MANUFACTURER := Xiaomi"],
        ),
        rom_flavor="LineageOS",
        summary="Device 'garnet' research summary",
        repositories=[repo, kernel_repo],
        selected_repositories=[
            SelectedRepository(
                role=DependencyKind.DEVICE,
                repository=repo,
                branch="lineage-24.0",
                branch_source="default",
                dependency_status="device tree",
                analysis=analysis,
                version=version,
                evidence=["Selected device tree"],
            ),
            SelectedRepository(
                role=DependencyKind.KERNEL,
                repository=kernel_repo,
                branch="lineage-24.0",
                dependency_status="verified",
            ),
        ],
        dependencies=dependencies,
        roms=roms,
        issues=[
            CompatibilityIssue(
                severity="warning",
                category="dependency",
                message="Unresolved dependency <b>hardware/dolby</b>",
            )
        ],
        unresolved_dependencies=["Hardware: hardware/dolby"],
    )


def test_render_json_is_valid_and_contains_required_fields() -> None:
    report = sample_report()
    text = render_json(report)
    data = json.loads(text)
    assert data["codename"] == "garnet"
    assert data["schema_version"] == 1
    assert data["device"]["manufacturer"] == "Xiaomi"
    assert data["selected_repositories"][0]["analysis"]["soc_platform"] == "parrot"
    assert data["selected_repositories"][0]["version"]["android_version"] == 17
    assert data["selected_repositories"][0]["repository"]["stars"] == 42
    assert data["selected_repositories"][0]["repository"]["forks"] == 7
    assert data["selected_repositories"][0]["repository"]["evaluation"]["confidence"] > 0
    assert data["dependencies"]["dependencies"][0]["status"] == "verified"
    assert data["roms"]["roms"][0]["support_status"] == "official_verified"
    assert data["issues"][0]["category"] == "dependency"
    assert data["unresolved_dependencies"] == ["Hardware: hardware/dolby"]
    # Round-trip through the model.
    assert ResearchReport.model_validate_json(text) == report


def test_render_text_contains_all_sections() -> None:
    text = render_text(sample_report())
    for needle in (
        "DROIDTREE RESEARCHER REPORT",
        "Codename: garnet",
        "Manufacturer: Xiaomi",
        "COMPATIBILITY ISSUES (1)",
        "Unresolved dependency <b>hardware/dolby</b>",
        "SELECTED REPOSITORIES (2)",
        "LineageOS/android_device_xiaomi_garnet",
        "Confidence:",
        "Build analysis:",
        "SoC platform: parrot",
        "Kernel source reference: kernel/xiaomi/sm7435",
        "Target Android version: Android 17 (Verified)",
        "Maintenance status: Active",
        "DEPENDENCY RELATIONSHIPS",
        "UNRESOLVED DEPENDENCIES (1)",
        "Hardware: hardware/dolby",
        "ROM COMPATIBILITY",
        "LineageOS: Official support verified",
        "DISCOVERED REPOSITORIES (2)",
        "42 stars | 7 forks",
    ):
        assert needle in text, f"missing {needle!r}"


def test_render_html_contains_sections_and_escapes_content() -> None:
    html = render_html(sample_report())
    assert html.startswith("<!DOCTYPE html>")
    assert "<title>DroidTree Report — garnet</title>" in html
    assert "Compatibility Issues (1)" in html
    assert "LineageOS/android_device_xiaomi_garnet" in html
    assert "Confidence" in html
    assert "SoC platform" in html and "parrot" in html
    assert "Target Android version" in html and "Android 17" in html
    assert "Dependency Relationships" in html
    assert "ROM Compatibility" in html
    assert "Discovered Repositories (2)" in html
    # Untrusted text must be escaped.
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;b&gt;hardware/dolby&lt;/b&gt;" in html


def test_render_report_dispatch_and_invalid_format() -> None:
    report = sample_report()
    assert json.loads(render_report(report, "json"))["codename"] == "garnet"
    assert "DROIDTREE RESEARCHER REPORT" in render_report(report, "txt")
    assert render_report(report, "HTML").startswith("<!DOCTYPE html>")
    with pytest.raises(ValueError):
        render_report(report, "pdf")
