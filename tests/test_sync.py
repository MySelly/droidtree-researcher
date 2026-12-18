"""Tests for safe workspace inspection before repo synchronization."""

from pathlib import Path

import pytest

from droidtree.analyzers.manifest_generation import render_local_manifest
from droidtree.core.sync import (
    WorkspaceError,
    find_workspace,
    git_is_dirty,
    local_manifest_path,
    normalize_repository_url,
    parse_manifest_projects,
    prepare_sync,
    read_git_origin_url,
    write_local_manifest,
)
from droidtree.models.dependency import DependencyKind
from droidtree.models.manifest import ManifestPlan, ManifestProject
from droidtree.models.sync import PathAction


def make_plan() -> ManifestPlan:
    return ManifestPlan(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ManifestProject(
                path="device/xiaomi/garnet",
                name="LineageOS/android_device_xiaomi_garnet",
                revision="lineage-24.0",
                kind=DependencyKind.DEVICE,
                status="device tree",
            ),
            ManifestProject(
                path="kernel/xiaomi/sm7435",
                name="LineageOS/android_kernel_xiaomi_sm7435",
                revision="lineage-24.0",
                kind=DependencyKind.KERNEL,
                status="verified",
            ),
        ],
    )


def make_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / ".repo").mkdir(parents=True)
    return workspace


def test_find_workspace_errors(tmp_path) -> None:
    with pytest.raises(WorkspaceError, match="does not exist"):
        find_workspace(tmp_path / "missing")
    with pytest.raises(WorkspaceError, match="not an Android Repo workspace"):
        find_workspace(tmp_path)
    workspace = make_workspace(tmp_path)
    assert find_workspace(workspace) == workspace.resolve()


def test_local_manifest_path_sanitizes_codename(tmp_path) -> None:
    path = local_manifest_path(tmp_path, "my/device")
    assert path.name == "droidtree-my_device.xml"
    assert path.parent.name == "local_manifests"


def test_write_local_manifest_atomic(tmp_path) -> None:
    target = tmp_path / "nested" / "local.xml"
    write_local_manifest(target, "<manifest/>")
    assert target.read_text(encoding="utf-8") == "<manifest/>"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/LineageOS/android_device_xiaomi_garnet", "https://github.com/lineageos/android_device_xiaomi_garnet"),
        ("https://github.com/LineageOS/android_device_xiaomi_garnet.git", "https://github.com/lineageos/android_device_xiaomi_garnet"),
        ("https://github.com/LineageOS/android_device_xiaomi_garnet/", "https://github.com/lineageos/android_device_xiaomi_garnet"),
        ("git@github.com:LineageOS/android_device_xiaomi_garnet.git", "https://github.com/lineageos/android_device_xiaomi_garnet"),
        ("ssh://git@github.com/LineageOS/android_device_xiaomi_garnet", "https://github.com/lineageos/android_device_xiaomi_garnet"),
    ],
)
def test_normalize_repository_url(url: str, expected: str) -> None:
    assert normalize_repository_url(url) == expected


def test_read_git_origin_url(tmp_path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text(
        '[core]\n\trepositoryformatversion = 0\n'
        '[remote "origin"]\n\turl = git@github.com:LineageOS/kernel.git\n'
        '\tfetch = +refs/heads/*:refs/remotes/origin/*\n',
        encoding="utf-8",
    )
    assert read_git_origin_url(repo) == "git@github.com:LineageOS/kernel.git"
    assert read_git_origin_url(tmp_path / "other") is None


def test_parse_manifest_projects(tmp_path) -> None:
    xml_file = tmp_path / "m.xml"
    xml_file.write_text(
        '<manifest><project path="a/b" name="o/r" revision="main" /></manifest>',
        encoding="utf-8",
    )
    entries = parse_manifest_projects(xml_file)
    assert entries == [{"path": "a/b", "name": "o/r", "revision": "main"}]
    bad = tmp_path / "bad.xml"
    bad.write_text("<manifest>", encoding="utf-8")
    with pytest.raises(ValueError):
        parse_manifest_projects(bad)


def test_prepare_sync_new_workspace_all_create(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    plan = make_plan()
    xml = render_local_manifest(plan)
    inspection = prepare_sync(workspace, plan, xml)
    assert inspection.can_sync is True
    assert inspection.manifest_exists is False
    assert inspection.manifest_changed is True
    assert inspection.manifest_diff is None
    assert [item.action for item in inspection.project_inspections] == [
        PathAction.CREATE,
        PathAction.CREATE,
    ]
    assert inspection.conflicts == []


def test_prepare_sync_matching_git_checkout_update_and_dirty(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    device = workspace / "device" / "xiaomi" / "garnet"
    (device / ".git").mkdir(parents=True)
    (device / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/LineageOS/android_device_xiaomi_garnet.git\n',
        encoding="utf-8",
    )
    plan = make_plan()
    xml = render_local_manifest(plan)
    inspection = prepare_sync(workspace, plan, xml, dirty_checker=lambda path: True)
    device_inspection = inspection.project_inspections[0]
    assert device_inspection.action is PathAction.UPDATE
    assert device_inspection.is_git_repository is True
    assert device_inspection.dirty is True
    assert inspection.can_sync is True
    assert any("uncommitted changes" in warning for warning in inspection.warnings)
    assert any("Nothing will be discarded" in warning for warning in inspection.warnings)


def test_prepare_sync_wrong_remote_conflict(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    device = workspace / "device" / "xiaomi" / "garnet"
    (device / ".git").mkdir(parents=True)
    (device / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/someone/other.git\n',
        encoding="utf-8",
    )
    plan = make_plan()
    inspection = prepare_sync(workspace, plan, render_local_manifest(plan))
    assert inspection.can_sync is False
    assert inspection.project_inspections[0].action is PathAction.CONFLICT
    assert any("instead of" in item for item in inspection.conflicts)


def test_prepare_sync_unrelated_files_conflict(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    device = workspace / "device" / "xiaomi" / "garnet"
    device.mkdir(parents=True)
    (device / "my-notes.txt").write_text("do not delete", encoding="utf-8")
    plan = make_plan()
    inspection = prepare_sync(workspace, plan, render_local_manifest(plan))
    assert inspection.can_sync is False
    assert inspection.project_inspections[0].action is PathAction.CONFLICT
    assert any("unrelated" in item for item in inspection.conflicts)


def test_prepare_sync_empty_directory_is_create(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    (workspace / "kernel" / "xiaomi" / "sm7435").mkdir(parents=True)
    plan = make_plan()
    inspection = prepare_sync(workspace, plan, render_local_manifest(plan))
    kernel = inspection.project_inspections[1]
    assert kernel.action is PathAction.CREATE
    assert kernel.exists is True
    assert "Empty directory" in kernel.message
    assert inspection.can_sync is True


def test_prepare_sync_existing_target_manifest_states(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    plan = make_plan()
    xml = render_local_manifest(plan)
    target = local_manifest_path(workspace, "garnet")
    write_local_manifest(target, xml)

    same = prepare_sync(workspace, plan, xml)
    assert same.manifest_exists is True
    assert same.manifest_changed is False
    assert same.manifest_diff is None
    assert same.conflicts == []  # our own manifest isn't treated as a conflict

    write_local_manifest(target, xml + "<!-- edited -->\n")
    changed = prepare_sync(workspace, plan, xml)
    assert changed.manifest_exists is True
    assert changed.manifest_changed is True
    assert changed.manifest_diff and "+" in changed.manifest_diff
    assert changed.can_sync is True  # approval is handled by the CLI


def test_prepare_sync_conflicts_with_other_local_manifest(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    other = workspace / ".repo" / "local_manifests" / "roomservice.xml"
    other.parent.mkdir(parents=True)
    other.write_text(
        '<manifest><project path="device/xiaomi/garnet" name="crdroidandroid/android_device_xiaomi_garnet" revision="16.0" /></manifest>',
        encoding="utf-8",
    )
    plan = make_plan()
    inspection = prepare_sync(workspace, plan, render_local_manifest(plan))
    assert inspection.can_sync is False
    assert any("already declared" in item for item in inspection.conflicts)


def test_prepare_sync_conflicts_with_main_manifest(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    (workspace / ".repo" / "manifest.xml").write_text(
        '<manifest><project path="kernel/xiaomi/sm7435" name="someone/other" revision="main" /></manifest>',
        encoding="utf-8",
    )
    plan = make_plan()
    inspection = prepare_sync(workspace, plan, render_local_manifest(plan))
    assert inspection.can_sync is False
    assert any("already declared" in item for item in inspection.conflicts)


def test_prepare_sync_malformed_existing_manifest_is_conflict(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    (workspace / ".repo" / "manifest.xml").write_text("<manifest>", encoding="utf-8")
    plan = make_plan()
    inspection = prepare_sync(workspace, plan, render_local_manifest(plan))
    assert inspection.can_sync is False
    assert any("Could not parse existing manifest" in item for item in inspection.conflicts)


def test_prepare_sync_duplicate_repository_under_other_path_conflict(tmp_path) -> None:
    workspace = make_workspace(tmp_path)
    other = workspace / ".repo" / "local_manifests" / "other.xml"
    other.parent.mkdir(parents=True)
    other.write_text(
        '<manifest><project path="somewhere/else" name="LineageOS/android_kernel_xiaomi_sm7435" revision="main" /></manifest>',
        encoding="utf-8",
    )
    plan = make_plan()
    inspection = prepare_sync(workspace, plan, render_local_manifest(plan))
    assert inspection.can_sync is False
    assert any("already declared at path" in item for item in inspection.conflicts)


def test_git_is_dirty_on_non_repository_returns_none(tmp_path) -> None:
    assert git_is_dirty(tmp_path) is None
