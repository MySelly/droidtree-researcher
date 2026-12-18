"""Tests for local manifest generation, validation and safe writing."""

import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest

from droidtree.analyzers.manifest_generation import (
    build_manifest_plan,
    infer_target_path_from_repo_name,
    parse_branch_overrides,
    render_local_manifest,
    save_manifest,
)
from droidtree.core.evaluation import evaluate_discovery
from droidtree.core.github import GitHubError
from droidtree.core.selections import SelectionStore
from droidtree.models.dependency import DependencyKind
from droidtree.models.manifest import BranchSource, ManifestWriteStatus
from droidtree.models.repository import (
    DeviceInfo,
    DiscoveryResult,
    RepoKind,
    Repository,
)


def make_repo(
    full_name: str,
    *,
    repo_id: int,
    kind: RepoKind = RepoKind.OTHER,
    default_branch: str = "lineage-24.0",
    owner_type: str | None = "Organization",
    stars: int = 1,
) -> Repository:
    owner, name = full_name.split("/", 1)
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    return Repository(
        id=repo_id,
        full_name=full_name,
        name=name,
        owner=owner,
        owner_type=owner_type,
        html_url=f"https://github.com/{full_name}",
        stars=stars,
        forks=0,
        created_at=now.replace(year=2022),
        pushed_at=now,
        updated_at=now,
        default_branch=default_branch,
        kind=kind,
    )


def scenario_files() -> dict[str, str]:
    return {
        "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_garnet.mk\n",
        "BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/xiaomi/sm7435\n",
        "device.mk": "$(call inherit-product, vendor/xiaomi/garnet/garnet-vendor.mk)\n",
        "lineage_garnet.mk": (
            "$(call inherit-product, vendor/lineage/config/common_full_phone.mk)\n"
            "$(call inherit-product, device/xiaomi/garnet/device.mk)\n"
            "PRODUCT_NAME := lineage_garnet\n"
            "PRODUCT_DEVICE := garnet\n"
        ),
        "lineage.dependencies": json.dumps(
            [
                {"repository": "android_kernel_xiaomi_sm7435", "target_path": "kernel/xiaomi/sm7435"},
                {"repository": "android_hardware_xiaomi", "target_path": "hardware/xiaomi"},
            ]
        ),
    }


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
                stars=50000,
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
    return evaluate_discovery(result, now=datetime(2026, 12, 18, tzinfo=timezone.utc))


class FakeManifestClient:
    def __init__(
        self,
        files: dict[str, str],
        *,
        default_branch: str = "lineage-24.0",
        branches: dict[str, list[str]] | None = None,
        branches_error: bool = False,
    ) -> None:
        self.files = files
        self.default_branch = default_branch
        self.branches = branches or {}
        self.branches_error = branches_error
        self.branch_checks: list[str] = []

    def get_repository(self, full_name: str) -> dict:
        return {"default_branch": self.default_branch, "pushed_at": None}

    def get_raw_file(self, full_name: str, ref: str, path: str) -> str | None:
        return self.files.get(path)

    def get_branches(self, full_name: str) -> list[dict]:
        self.branch_checks.append(full_name)
        if self.branches_error:
            raise GitHubError("branch lookup failed")
        names = self.branches.get(
            full_name.lower(), [self.default_branch]
        )
        return [{"name": name} for name in names]


# ---------------------------------------------------------------- pure helpers


@pytest.mark.parametrize(
    ("full_name", "expected"),
    [
        ("LineageOS/android_device_xiaomi_garnet", "device/xiaomi/garnet"),
        ("someone/device_xiaomi_garnet", "device/xiaomi/garnet"),
        ("crdroidandroid/proprietary_vendor_nothing_Spacewar", "vendor/nothing/Spacewar"),
        ("TheMuppets/vendor_xiaomi_garnet", "vendor/xiaomi/garnet"),
        ("LineageOS/android_kernel_xiaomi_sm7435", "kernel/xiaomi/sm7435"),
        ("crdroidandroid/android_xiaomi_kernel_garnet", "kernel/xiaomi/garnet"),
        ("LineageOS/android_kernel_xiaomi_sm7435-devicetrees", "kernel/xiaomi/sm7435-devicetrees"),
        ("LineageOS/android_hardware_xiaomi", "hardware/xiaomi"),
        ("owner/random-tool", None),
    ],
)
def test_infer_target_path_from_repo_name(full_name: str, expected: str | None) -> None:
    assert infer_target_path_from_repo_name(full_name) == expected


def test_parse_branch_overrides() -> None:
    overrides = parse_branch_overrides(
        ["LineageOS/android_kernel_xiaomi_sm7435=lineage-23.0", "o/r=main"]
    )
    assert overrides == {
        "lineageos/android_kernel_xiaomi_sm7435": "lineage-23.0",
        "o/r": "main",
    }


@pytest.mark.parametrize("bad", ["noequals", "badrepo=main", "o/r=", "o/r=bad branch"])
def test_parse_branch_overrides_rejects_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_branch_overrides([bad])


# ------------------------------------------------------------- plan building


def test_build_plan_with_overrides_and_selections(tmp_path) -> None:
    selections = SelectionStore(tmp_path / "selections.json")
    selections.set("TheMuppets/proprietary_vendor_xiaomi_garnet", "lineage-23.2")
    client = FakeManifestClient(
        scenario_files(),
        branches={
            "lineageos/android_kernel_xiaomi_sm7435": ["lineage-24.0", "lineage-23.0"],
            "themuppets/proprietary_vendor_xiaomi_garnet": ["lineage-24.0", "lineage-23.2"],
        },
    )
    plan = build_manifest_plan(
        "garnet",
        client,
        scenario_discovery(),
        branch_overrides={"lineageos/android_kernel_xiaomi_sm7435": "lineage-23.0"},
        selections=selections,
    )
    assert plan.is_valid
    assert plan.device_tree == "LineageOS/android_device_xiaomi_garnet"
    assert plan.device_tree_branch == "lineage-24.0"
    assert plan.rom_flavor == "LineageOS"
    assert any("Auto-selected device tree" in warning for warning in plan.warnings)

    by_path = {project.path: project for project in plan.projects}
    assert set(by_path) == {
        "device/xiaomi/garnet",
        "kernel/xiaomi/sm7435",
        "vendor/xiaomi/garnet",
        "hardware/xiaomi",
    }
    device = by_path["device/xiaomi/garnet"]
    assert device.kind is DependencyKind.DEVICE
    assert device.branch_source is BranchSource.DEFAULT
    assert device.status == "device tree"

    kernel = by_path["kernel/xiaomi/sm7435"]
    assert kernel.name == "LineageOS/android_kernel_xiaomi_sm7435"
    assert kernel.revision == "lineage-23.0"
    assert kernel.branch_source is BranchSource.OVERRIDE
    assert kernel.kind is DependencyKind.KERNEL

    vendor = by_path["vendor/xiaomi/garnet"]
    assert vendor.name == "TheMuppets/proprietary_vendor_xiaomi_garnet"
    assert vendor.revision == "lineage-23.2"
    assert vendor.branch_source is BranchSource.SELECTED
    assert vendor.kind is DependencyKind.VENDOR

    hardware = by_path["hardware/xiaomi"]
    assert hardware.name == "LineageOS/android_hardware_xiaomi"
    assert hardware.kind is DependencyKind.HARDWARE

    # Shared platform references are never written to the manifest.
    assert all(not project.path.startswith("vendor/lineage") for project in plan.projects)

    xml = render_local_manifest(plan)
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    root = ET.fromstring(xml)
    assert root.tag == "manifest"
    remotes = root.findall("remote")
    assert len(remotes) == 1
    assert remotes[0].attrib["fetch"] == "https://github.com/"
    remote_name = remotes[0].attrib["name"]
    projects = root.findall("project")
    assert len(projects) == 4
    assert projects[0].attrib == {
        "path": "device/xiaomi/garnet",
        "name": "LineageOS/android_device_xiaomi_garnet",
        "remote": remote_name,
        "revision": "lineage-24.0",
    }
    assert len({p.attrib["path"] for p in projects}) == len(projects)


def test_plan_conflict_when_two_repos_claim_same_path() -> None:
    files = scenario_files()
    files["lineage.dependencies"] = json.dumps(
        [
            {"repository": "android_kernel_xiaomi_sm7435", "target_path": "kernel/xiaomi/sm7435"},
            {
                "repository": "someone/android_kernel_xiaomi_sm7435",
                "target_path": "kernel/xiaomi/sm7435",
            },
        ]
    )
    client = FakeManifestClient(files)
    plan = build_manifest_plan("garnet", client, scenario_discovery())
    assert not plan.is_valid
    assert any("Conflicting repository path" in item for item in plan.conflicts)
    with pytest.raises(ValueError):
        render_local_manifest(plan)


def test_plan_conflict_when_branch_missing_in_repo() -> None:
    client = FakeManifestClient(
        scenario_files(),
        branches={"lineageos/android_kernel_xiaomi_sm7435": ["lineage-24.0"]},
    )
    plan = build_manifest_plan(
        "garnet",
        client,
        scenario_discovery(),
        branch_overrides={"lineageos/android_kernel_xiaomi_sm7435": "does-not-exist"},
    )
    assert not plan.is_valid
    assert any("does not exist" in item for item in plan.conflicts)


def test_branch_verification_failure_is_warning() -> None:
    client = FakeManifestClient(scenario_files(), branches_error=True)
    plan = build_manifest_plan("garnet", client, scenario_discovery())
    assert plan.is_valid
    assert any("Could not verify branch" in item for item in plan.warnings)


def test_auto_selection_without_device_tree_raises() -> None:
    empty = DiscoveryResult(device=DeviceInfo(codename="garnet"), repositories=[])
    with pytest.raises(ValueError, match="No device tree repositories"):
        build_manifest_plan("garnet", FakeManifestClient({}), empty)


# --------------------------------------------------------------- safe writing


def test_save_manifest_write_unchanged_refused_force(tmp_path) -> None:
    client = FakeManifestClient(scenario_files())
    plan = build_manifest_plan("garnet", client, scenario_discovery())
    target = tmp_path / "local_manifest.xml"

    first = save_manifest(plan, target)
    assert first.status is ManifestWriteStatus.WRITTEN
    assert target.exists()

    second = save_manifest(plan, target)
    assert second.status is ManifestWriteStatus.UNCHANGED

    original = target.read_text(encoding="utf-8")
    target.write_text(original.replace("lineage-24.0", "custom-branch"), encoding="utf-8")
    modified = target.read_text(encoding="utf-8")

    refused = save_manifest(plan, target)
    assert refused.status is ManifestWriteStatus.REFUSED
    assert refused.diff and "-" in refused.diff and "+" in refused.diff
    assert target.read_text(encoding="utf-8") == modified  # preserved!

    written = save_manifest(plan, target, force=True)
    assert written.status is ManifestWriteStatus.WRITTEN
    assert written.diff is not None
    assert target.read_text(encoding="utf-8") == original


# ------------------------------------------------------- manual project overrides


def test_parse_project_overrides() -> None:
    from droidtree.analyzers.manifest_generation import parse_project_overrides

    overrides = parse_project_overrides(
        ["vendor/xiaomi/garnet=TheMuppets/proprietary_vendor_xiaomi_garnet"]
    )
    assert overrides == {
        "vendor/xiaomi/garnet": "TheMuppets/proprietary_vendor_xiaomi_garnet"
    }
    for bad in ["nope", "=o/r", "path=bad", "../x=o/r"]:
        with pytest.raises(ValueError):
            parse_project_overrides([bad])


def test_build_plan_with_project_override_and_exclude() -> None:
    from droidtree.analyzers.manifest_generation import parse_project_overrides

    client = FakeManifestClient(
        scenario_files(),
        branches={
            "themuppets/proprietary_vendor_xiaomi_garnet": ["lineage-24.0", "lineage-23.2"],
        },
    )
    plan = build_manifest_plan(
        "garnet",
        client,
        scenario_discovery(),
        project_overrides=parse_project_overrides(
            ["vendor/xiaomi/garnet=TheMuppets/proprietary_vendor_xiaomi_garnet"]
        ),
        exclude_paths=["hardware/xiaomi"],
        branch_overrides={
            "themuppets/proprietary_vendor_xiaomi_garnet": "lineage-23.2"
        },
    )
    assert plan.is_valid
    by_path = {project.path: project for project in plan.projects}
    assert "hardware/xiaomi" not in by_path
    vendor = by_path["vendor/xiaomi/garnet"]
    assert vendor.name == "TheMuppets/proprietary_vendor_xiaomi_garnet"
    assert vendor.status == "manual override"
    assert vendor.revision == "lineage-23.2"
    assert vendor.branch_source is BranchSource.OVERRIDE
    assert any("Excluded project 'hardware/xiaomi'" in w for w in plan.warnings)
