"""Tests for automatic cloning with progress reporting."""

from droidtree.core.clone import (
    execute_clone,
    join_remote_url,
    prepare_clone,
    projects_from_manifest_xml,
    projects_from_plan,
)
from droidtree.models.clone import CloneAction, CloneProject
from droidtree.models.dependency import DependencyKind
from droidtree.models.manifest import ManifestPlan, ManifestProject


def make_projects() -> list[CloneProject]:
    return [
        CloneProject(
            path="device/xiaomi/garnet",
            repository="LineageOS/android_device_xiaomi_garnet",
            url="https://github.com/LineageOS/android_device_xiaomi_garnet",
            revision="lineage-24.0",
        ),
        CloneProject(
            path="kernel/xiaomi/sm7435",
            repository="LineageOS/android_kernel_xiaomi_sm7435",
            url="https://github.com/LineageOS/android_kernel_xiaomi_sm7435",
            revision="lineage-24.0",
        ),
    ]


def test_join_remote_url_handles_trailing_slash() -> None:
    assert (
        join_remote_url("https://github.com", "LineageOS/android_device_xiaomi_garnet")
        == "https://github.com/LineageOS/android_device_xiaomi_garnet"
    )
    assert (
        join_remote_url("https://github.com/", "LineageOS/android_device_xiaomi_garnet")
        == "https://github.com/LineageOS/android_device_xiaomi_garnet"
    )


def test_projects_from_plan() -> None:
    plan = ManifestPlan(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ManifestProject(
                path="device/xiaomi/garnet",
                name="LineageOS/android_device_xiaomi_garnet",
                revision="lineage-24.0",
                kind=DependencyKind.DEVICE,
            )
        ],
    )
    projects = projects_from_plan(plan)
    assert len(projects) == 1
    assert projects[0].url == "https://github.com/LineageOS/android_device_xiaomi_garnet"
    assert projects[0].revision == "lineage-24.0"


def test_projects_from_manifest_xml(tmp_path) -> None:
    xml = tmp_path / "local_manifest.xml"
    xml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="droidtree-github" fetch="https://github.com" />
  <project path="device/xiaomi/garnet" name="LineageOS/android_device_xiaomi_garnet"
           remote="droidtree-github" revision="lineage-24.0" />
  <project path="kernel/xiaomi/sm7435" name="LineageOS/android_kernel_xiaomi_sm7435"
           remote="droidtree-github" revision="lineage-23.0" />
</manifest>
""",
        encoding="utf-8",
    )
    projects = projects_from_manifest_xml(xml)
    assert [project.path for project in projects] == [
        "device/xiaomi/garnet",
        "kernel/xiaomi/sm7435",
    ]
    assert projects[0].url == "https://github.com/LineageOS/android_device_xiaomi_garnet"
    assert projects[1].revision == "lineage-23.0"


def test_projects_from_manifest_xml_rejects_bad_entries(tmp_path) -> None:
    bad_remote = tmp_path / "bad.xml"
    bad_remote.write_text(
        '<manifest><project path="a/b" name="o/r" remote="missing" /></manifest>',
        encoding="utf-8",
    )
    try:
        projects_from_manifest_xml(bad_remote)
    except ValueError as exc:
        assert "unknown remote" in str(exc)
    else:
        raise AssertionError("expected ValueError")

    unsafe = tmp_path / "unsafe.xml"
    unsafe.write_text(
        '<manifest><remote name="r" fetch="https://github.com" />'
        '<project path="../escape" name="o/r" remote="r" revision="main" /></manifest>',
        encoding="utf-8",
    )
    try:
        projects_from_manifest_xml(unsafe)
    except ValueError as exc:
        assert "Unsafe destination path" in str(exc)
    else:
        raise AssertionError("expected ValueError")

    empty = tmp_path / "empty.xml"
    empty.write_text("<manifest></manifest>", encoding="utf-8")
    try:
        projects_from_manifest_xml(empty)
    except ValueError as exc:
        assert "no <project>" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_prepare_clone_classifies_destinations(tmp_path) -> None:
    projects = make_projects()
    # Existing matching checkout for kernel; unrelated directory for device tree.
    kernel = tmp_path / "kernel/xiaomi/sm7435"
    (kernel / ".git").mkdir(parents=True)
    (kernel / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/LineageOS/android_kernel_xiaomi_sm7435.git\n',
        encoding="utf-8",
    )
    device = tmp_path / "device/xiaomi/garnet"
    device.mkdir(parents=True)
    (device / "unrelated.txt").write_text("keep me", encoding="utf-8")

    plan = prepare_clone(tmp_path, projects)
    by_path = {item.project.path: item for item in plan.items}
    assert by_path["kernel/xiaomi/sm7435"].action is CloneAction.UPDATE
    assert by_path["device/xiaomi/garnet"].action is CloneAction.CONFLICT
    assert not plan.can_clone
    assert any("refusing to touch" in conflict for conflict in plan.conflicts)

    # Clean workspace: both need cloning.
    fresh = tmp_path / "fresh"
    plan2 = prepare_clone(fresh, projects)
    assert plan2.can_clone
    assert all(item.action is CloneAction.CLONE for item in plan2.items)


def test_execute_clone_with_fake_runner_and_progress(tmp_path) -> None:
    plan = prepare_clone(tmp_path, make_projects())
    events: list[tuple[str, str, int | None]] = []

    def runner(project, destination, update, callback):
        destination.mkdir(parents=True, exist_ok=True)
        callback("Receiving objects", 25)
        callback("Receiving objects", 100)
        events.append((project.path, "called", None))
        return f"Fake cloned {project.path}"

    def factory(item):
        def callback(phase, percent):
            events.append((item.project.path, phase, percent))

        return callback

    messages = execute_clone(plan, progress_factory=factory, runner=runner)
    assert messages == [
        "Fake cloned device/xiaomi/garnet",
        "Fake cloned kernel/xiaomi/sm7435",
    ]
    assert ("device/xiaomi/garnet", "Receiving objects", 25) in events
    assert ("kernel/xiaomi/sm7435", "Receiving objects", 100) in events


def test_execute_clone_runs_git(tmp_path, monkeypatch) -> None:
    """Use a local bare git repository so the real clone runner is exercised."""
    import subprocess

    source = tmp_path / "source"
    subprocess.run(["git", "init", "-q", "-b", "main", str(source)], check=True)
    subprocess.run(
        ["git", "-C", str(source), "config", "user.email", "test@example.com"], check=True
    )
    subprocess.run(["git", "-C", str(source), "config", "user.name", "Test"], check=True)
    (source / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(source), "commit", "-qm", "init"], check=True)

    project = CloneProject(
        path="device/test/device",
        repository="local/source",
        url=str(source),
        revision="main",
    )
    workspace = tmp_path / "workspace"
    plan = prepare_clone(workspace, [project])
    assert plan.can_clone
    updates: list[tuple[str, int | None]] = []
    messages = execute_clone(
        plan,
        progress_factory=lambda item: lambda phase, pct: updates.append((phase, pct)),
    )
    assert "Cloned" in messages[0]
    assert (workspace / "device/test/device/README.md").read_text() == "hello\n"
    assert any(percent is not None for _phase, percent in updates)

    # Running again updates the existing checkout rather than re-cloning.
    plan2 = prepare_clone(workspace, [project])
    assert plan2.items[0].action is CloneAction.UPDATE
    messages2 = execute_clone(
        plan2, progress_factory=lambda item: lambda phase, pct: None
    )
    assert "Updated" in messages2[0]


def test_clone_command_dry_run_and_execute(tmp_path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from droidtree.cli import app
    from droidtree.commands import cloning

    runner = CliRunner(mix_stderr=False) if "mix_stderr" in CliRunner.__init__.__code__.co_varnames else CliRunner()

    xml = tmp_path / "manifest.xml"
    xml.write_text(
        """<manifest>
  <remote name="droidtree-github" fetch="https://github.com" />
  <project path="device/xiaomi/garnet" name="LineageOS/android_device_xiaomi_garnet"
           remote="droidtree-github" revision="lineage-24.0" />
</manifest>
""",
        encoding="utf-8",
    )
    workspace = tmp_path / "out"
    result = runner.invoke(
        app,
        ["clone", "garnet", "--manifest", str(xml), "--workspace", str(workspace), "--dry-run"],
    )
    assert result.exit_code == 0, result.output
    assert "Auto Clone Plan" in result.output
    assert "Dry run" in result.output
    assert not workspace.exists()

    calls = []

    def fake_execute(plan, progress_factory=None, runner=None, depth=None):
        for item in plan.items:
            cb = progress_factory(item) if progress_factory else (lambda *_: None)
            cb("Receiving objects", 50)
            cb("Done", 100)
            calls.append(item.project.path)
        return [f"Cloned {item.project.path}" for item in plan.items]

    monkeypatch.setattr(cloning, "execute_clone", fake_execute)
    result = runner.invoke(
        app,
        ["clone", "garnet", "--manifest", str(xml), "--workspace", str(workspace), "--yes"],
    )
    assert result.exit_code == 0, result.output
    assert calls == ["device/xiaomi/garnet"]
    assert "Auto clone completed successfully" in result.output


def test_manifest_remote_url_composes_project_urls_without_double_slash() -> None:
    import xml.etree.ElementTree as ET

    from droidtree.analyzers.manifest_generation import render_local_manifest

    plan = ManifestPlan(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ManifestProject(
                path="device/xiaomi/garnet",
                name="LineageOS/android_device_xiaomi_garnet",
                revision="lineage-24.0",
                kind=DependencyKind.DEVICE,
            )
        ],
    )
    root = ET.fromstring(render_local_manifest(plan))
    remote = root.find("remote")
    assert remote is not None
    assert remote.attrib["fetch"] == "https://github.com"
    project = root.find("project")
    assert project is not None
    resolved = join_remote_url(remote.attrib["fetch"], project.attrib["name"])
    assert resolved == "https://github.com/LineageOS/android_device_xiaomi_garnet"
    assert "github.com//" not in resolved


def test_clone_depth_builds_shallow_git_arguments(tmp_path, monkeypatch) -> None:
    from droidtree.core import clone as clone_module

    calls = []

    def fake_run_git(args, *, cwd=None, progress=None):
        calls.append(args)
        if progress:
            progress("Receiving objects", 100)
        return ""

    monkeypatch.setattr(clone_module, "run_git", fake_run_git)
    project = CloneProject(
        path="device/xiaomi/garnet",
        repository="LineageOS/android_device_xiaomi_garnet",
        url="https://github.com/LineageOS/android_device_xiaomi_garnet",
        revision="lineage-24.0",
    )
    clone_module.clone_project(project, tmp_path, depth=1)
    assert calls
    args = calls[0]
    assert "--depth" in args and args[args.index("--depth") + 1] == "1"
    assert "--single-branch" in args
    assert "--branch" in args and args[args.index("--branch") + 1] == "lineage-24.0"
