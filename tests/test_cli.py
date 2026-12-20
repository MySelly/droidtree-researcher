"""Tests for the CLI foundation."""

from typer.testing import CliRunner

from droidtree.models.dependency import DependencyKind

from droidtree import __version__
from droidtree.cli import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_info_uses_data_dir_override(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")  # stop Rich wrapping long temp paths
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    result = runner.invoke(app, ["info"])
    assert result.exit_code == 0
    assert str(tmp_path) in result.output
    assert "not set" in result.output


def test_help_lists_info() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "info" in result.output


# ---------------------------------------------------------------- search command


class _FakeGitHubClient:
    items: list[dict] = []
    error: Exception | None = None

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def search_repositories(self, query: str, **kwargs):
        if _FakeGitHubClient.error is not None:
            raise _FakeGitHubClient.error
        # Only answer the kernel query with one item so dedup is exercised.
        if "kernel" in query:
            return _FakeGitHubClient.items
        return []


def _api_item(repo_id: int, full_name: str) -> dict:
    owner, name = full_name.split("/", 1)
    return {
        "id": repo_id,
        "full_name": full_name,
        "name": name,
        "owner": {"login": owner},
        "html_url": f"https://github.com/{full_name}",
        "description": "desc",
        "stargazers_count": 7,
        "forks_count": 3,
        "updated_at": "2024-01-02T00:00:00Z",
        "topics": [],
    }


def test_search_renders_repositories(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(cli, "GitHubClient", _FakeGitHubClient)
    _FakeGitHubClient.error = None
    _FakeGitHubClient.items = [_api_item(1, "someone/kernel_nothing_garnet")]

    result = runner.invoke(app, ["search", "garnet"])
    assert result.exit_code == 0
    assert "kernel_nothing_garnet" in result.output
    assert "Kernel (1)" in result.output


def test_search_invalid_codename_exits_2(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["search", "bad codename!"])
    assert result.exit_code == 2
    assert "Invalid codename" in result.output


def test_search_github_error_exits_1(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.core.github import GitHubAuthError

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "GitHubClient", _FakeGitHubClient)
    _FakeGitHubClient.error = GitHubAuthError("Bad credentials")
    try:
        result = runner.invoke(app, ["search", "garnet"])
    finally:
        _FakeGitHubClient.error = None
    assert result.exit_code == 1
    assert "GitHub error" in result.output


def test_search_explain_shows_classification_and_factors(tmp_path, monkeypatch) -> None:
    from datetime import datetime, timezone
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(cli, "GitHubClient", _FakeGitHubClient)
    _FakeGitHubClient.error = None
    item = _api_item(1, "LineageOS/android_kernel_nothing_garnet")
    item["owner"]["type"] = "Organization"
    item["updated_at"] = datetime.now(timezone.utc).isoformat()
    _FakeGitHubClient.items = [item]
    try:
        result = runner.invoke(app, ["search", "garnet", "--explain"])
    finally:
        _FakeGitHubClient.items = []
    assert result.exit_code == 0
    assert "Official" in result.output
    assert "Why:" in result.output
    assert "Established organisation" in result.output


# ---------------------------------------------------------------- versions command


class _FakeVersionGitHubClient:
    repo: dict = {}
    branches: list[dict] = []
    commits: dict[str, list[dict]] = {}
    files: dict[str, str] = {}

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def get_repository(self, full_name: str):
        return _FakeVersionGitHubClient.repo

    def get_branches(self, full_name: str):
        return _FakeVersionGitHubClient.branches

    def get_commits(self, full_name: str, ref=None, *, per_page: int = 1):
        return _FakeVersionGitHubClient.commits.get(ref or "", [])[:per_page]

    def get_raw_file(self, full_name: str, ref: str, path: str):
        return _FakeVersionGitHubClient.files.get(path)


def _commit_item(days_ago: int, message: str) -> dict:
    from datetime import datetime, timedelta, timezone

    when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return {
        "sha": "abcdef1234567",
        "commit": {"message": message, "committer": {"date": when}},
    }


def test_versions_renders_report(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(cli, "GitHubClient", _FakeVersionGitHubClient)
    _FakeVersionGitHubClient.repo = {"default_branch": "lineage-22.2", "pushed_at": None}
    _FakeVersionGitHubClient.branches = [
        {"name": "lineage-22.2", "commit": {"sha": "abcdef"}},
        {"name": "lineage-21", "commit": {"sha": "123456"}},
    ]
    _FakeVersionGitHubClient.commits = {
        "lineage-22.2": [_commit_item(10, "fix camera")],
        "lineage-21": [_commit_item(400, "old")],
    }
    _FakeVersionGitHubClient.files = {
        "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_garnet.mk\n",
        "lineage_garnet.mk": 'BuildFingerprint="X/Y/garnet:15/ID/INC:user/keys"\n',
    }

    result = runner.invoke(
        app, ["versions", "LineageOS/android_device_xiaomi_garnet"]
    )
    assert result.exit_code == 0
    assert "Android 15" in result.output
    assert "Verified" in result.output
    assert "Branches" in result.output
    assert "lineage-22.2" in result.output


def test_versions_invalid_repo_exits_2(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["versions", "not-a-repo"])
    assert result.exit_code == 2
    assert "Invalid repository name" in result.output


def test_versions_github_error_exits_1(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.core.github import GitHubNotFoundError

    class NotFoundClient(_FakeVersionGitHubClient):
        def get_repository(self, full_name: str):
            raise GitHubNotFoundError("Not Found")

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "GitHubClient", NotFoundClient)
    result = runner.invoke(app, ["versions", "o/r"])
    assert result.exit_code == 1
    assert "GitHub error" in result.output


# ---------------------------------------------------------------- analyze command


def test_analyze_renders_device_tree_profile(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(cli, "GitHubClient", _FakeVersionGitHubClient)
    _FakeVersionGitHubClient.repo = {"default_branch": "lineage-22.2", "pushed_at": None}
    _FakeVersionGitHubClient.branches = [
        {"name": "lineage-22.2", "commit": {"sha": "abcdef"}},
    ]
    _FakeVersionGitHubClient.commits = {
        "lineage-22.2": [_commit_item(5, "fix camera")],
    }
    _FakeVersionGitHubClient.files = {
        "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_Spacewar.mk\n",
        "BoardConfig.mk": (
            "TARGET_ARCH := arm64\n"
            "TARGET_BOARD_PLATFORM := lahaina\n"
            "TARGET_KERNEL_SOURCE := kernel/nothing/sm7325\n"
        ),
        "lineage_Spacewar.mk": (
            '$(call inherit-product, vendor/lineage/config/common_full_phone.mk)\n'
            'PRODUCT_NAME := lineage_Spacewar\n'
            'PRODUCT_DEVICE := Spacewar\n'
            'PRODUCT_MANUFACTURER := Nothing\n'
            'BuildFingerprint="Nothing/Spacewar/Spacewar:15/ID/INC:user/release-keys"\n'
        ),
        "device.mk": "PRODUCT_SHIPPING_API_LEVEL := 31\n",
    }

    result = runner.invoke(
        app, ["analyze", "LineageOS/android_device_nothing_Spacewar"]
    )
    assert result.exit_code == 0
    assert "Device / Product" in result.output
    assert "lahaina" in result.output
    assert "arm64" in result.output
    assert "kernel/nothing/sm7325" in result.output
    assert "LineageOS" in result.output
    assert "Android 15" in result.output


# ----------------------------------------------------------- dependencies command


class _DepsFakeGitHubClient(_FakeVersionGitHubClient):
    search_items: list[dict] = []

    def search_repositories(self, query: str, **kwargs):
        if "kernel" in query:
            return self.search_items
        return []


def test_dependencies_renders_report(tmp_path, monkeypatch) -> None:
    import json

    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    monkeypatch.setattr(cli, "GitHubClient", _DepsFakeGitHubClient)
    # The inherited fake methods read the base-class attributes.
    _FakeVersionGitHubClient.repo = {"default_branch": "lineage-22.2", "pushed_at": None}
    _FakeVersionGitHubClient.branches = [{"name": "lineage-22.2", "commit": {"sha": "abc"}}]
    _FakeVersionGitHubClient.commits = {"lineage-22.2": [_commit_item(5, "fix")]}
    _FakeVersionGitHubClient.files = {
        "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_Spacewar.mk\n",
        "BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/nothing/sm7325\n",
        "device.mk": "$(call inherit-product, vendor/nothing/Spacewar/Spacewar-vendor.mk)\n",
        "lineage_Spacewar.mk": (
            "$(call inherit-product, vendor/lineage/config/common_full_phone.mk)\n"
            "PRODUCT_NAME := lineage_Spacewar\n"
            "PRODUCT_DEVICE := Spacewar\n"
        ),
        "lineage.dependencies": json.dumps(
            [{"repository": "android_kernel_nothing_sm7325", "target_path": "kernel/nothing/sm7325"}]
        ),
    }
    item = _api_item(10, "LineageOS/android_kernel_nothing_sm7325")
    item["owner"]["type"] = "Organization"
    _DepsFakeGitHubClient.search_items = [item]
    try:
        result = runner.invoke(
            app, ["dependencies", "LineageOS/android_device_nothing_Spacewar"]
        )
    finally:
        _DepsFakeGitHubClient.search_items = []
        _FakeVersionGitHubClient.files = {}

    assert result.exit_code == 0
    assert "Detected Dependencies" in result.output
    assert "Verified" in result.output
    assert "kernel/nothing/sm7325" in result.output
    assert "LineageOS/android_kernel_nothing_sm7325" in result.output
    assert "LineageOS" in result.output  # ROM flavor


# ---------------------------------------------------------------- branches command


class _BranchesFakeClient:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def get_repository(self, full_name: str):
        return {"default_branch": "lineage-24.0"}

    def get_branches(self, full_name: str):
        return [
            {"name": "lineage-24.0", "commit": {"sha": "a"}},
            {"name": "lineage-23.0", "commit": {"sha": "b"}},
        ]

    def get_commits(self, full_name: str, ref=None, *, per_page: int = 1):
        return [_commit_item(3 if ref == "lineage-24.0" else 90, "subject for " + str(ref))]


def test_branches_renders_table(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "180")
    monkeypatch.setattr(cli, "GitHubClient", _BranchesFakeClient)

    result = runner.invoke(app, ["branches", "LineageOS/android_device_xiaomi_garnet"])
    assert result.exit_code == 0
    assert "Available Branches" in result.output
    assert "lineage-24.0" in result.output
    assert "Android 17" in result.output


def test_branches_select_persists_choice(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.core.selections import SelectionStore

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "180")
    monkeypatch.setattr(cli, "GitHubClient", _BranchesFakeClient)

    result = runner.invoke(
        app,
        ["branches", "LineageOS/android_device_xiaomi_garnet", "--select", "lineage-23.0"],
    )
    assert result.exit_code == 0
    assert "Selected branch" in result.output
    store = SelectionStore(tmp_path / "branch_selections.json")
    assert store.get("LineageOS/android_device_xiaomi_garnet") == "lineage-23.0"

    shown = runner.invoke(app, ["branches", "LineageOS/android_device_xiaomi_garnet"])
    assert "Saved selection" in shown.output and "lineage-23.0" in shown.output

    cleared = runner.invoke(
        app, ["branches", "LineageOS/android_device_xiaomi_garnet", "--clear"]
    )
    assert cleared.exit_code == 0
    assert "Cleared saved branch selection" in cleared.output
    assert store.get("LineageOS/android_device_xiaomi_garnet") is None


def test_branches_select_unknown_branch_exits_2(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "GitHubClient", _BranchesFakeClient)
    result = runner.invoke(
        app, ["branches", "LineageOS/android_device_xiaomi_garnet", "--select", "nope"]
    )
    assert result.exit_code == 2
    assert "not found" in result.output


def test_branches_pick_interactively(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.core.selections import SelectionStore

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "180")
    monkeypatch.setattr(cli, "GitHubClient", _BranchesFakeClient)
    # Default branch is listed first; choosing 2 selects lineage-23.0.
    result = runner.invoke(
        app,
        ["branches", "LineageOS/android_device_xiaomi_garnet", "--pick"],
        input="2\n",
    )
    assert result.exit_code == 0
    store = SelectionStore(tmp_path / "branch_selections.json")
    assert store.get("LineageOS/android_device_xiaomi_garnet") == "lineage-23.0"


def test_branches_invalid_repo_exits_2(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["branches", "invalid"])
    assert result.exit_code == 2


# ---------------------------------------------------------------- manifest command


class _ManifestFakeClient:
    items: list[dict] = []
    files: dict[str, str] = {}
    branches: dict[str, list[str]] = {}
    default_branch = "lineage-24.0"

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def search_repositories(self, query: str, **kwargs):
        return self.items

    def get_repository(self, full_name: str):
        return {"default_branch": self.default_branch, "pushed_at": None}

    def get_raw_file(self, full_name: str, ref: str, path: str):
        return self.files.get(path)

    def get_branches(self, full_name: str):
        names = self.branches.get(full_name.lower(), [self.default_branch])
        return [{"name": name} for name in names]


def _manifest_setup():
    from datetime import datetime, timezone
    import json

    now = datetime.now(timezone.utc).isoformat()
    device_item = _api_item(1, "LineageOS/android_device_xiaomi_garnet")
    device_item["owner"]["type"] = "Organization"
    device_item["default_branch"] = "lineage-24.0"
    device_item["updated_at"] = now
    kernel_item = _api_item(2, "LineageOS/android_kernel_xiaomi_sm7435")
    kernel_item["owner"]["type"] = "Organization"
    kernel_item["default_branch"] = "lineage-24.0"
    kernel_item["updated_at"] = now
    vendor_item = _api_item(3, "TheMuppets/proprietary_vendor_xiaomi_garnet")
    vendor_item["owner"]["type"] = "Organization"
    vendor_item["default_branch"] = "lineage-24.0"
    vendor_item["updated_at"] = now
    hardware_item = _api_item(4, "LineageOS/android_hardware_xiaomi")
    hardware_item["owner"]["type"] = "Organization"
    hardware_item["default_branch"] = "lineage-24.0"
    hardware_item["updated_at"] = now

    _ManifestFakeClient.items = [device_item, kernel_item, vendor_item, hardware_item]
    _ManifestFakeClient.branches = {
        "lineageos/android_kernel_xiaomi_sm7435": ["lineage-24.0", "lineage-23.0"],
    }
    _ManifestFakeClient.files = {
        "AndroidProducts.mk": "PRODUCT_MAKEFILES := $(LOCAL_DIR)/lineage_garnet.mk\n",
        "BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/xiaomi/sm7435\n",
        "device.mk": "$(call inherit-product, vendor/xiaomi/garnet/garnet-vendor.mk)\n",
        "lineage_garnet.mk": (
            "$(call inherit-product, vendor/lineage/config/common_full_phone.mk)\n"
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


def test_manifest_writes_and_preserves_existing(tmp_path, monkeypatch) -> None:
    import xml.etree.ElementTree as ET
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(cli, "GitHubClient", _ManifestFakeClient)
    _manifest_setup()
    try:
        result = runner.invoke(app, ["manifest", "garnet"])
        assert result.exit_code == 0
        marker = tmp_path / "manifests" / "garnet_local_manifest.xml"
        assert marker.exists()
        root = ET.fromstring(marker.read_text(encoding="utf-8"))
        paths = {elem.attrib["path"] for elem in root.findall("project")}
        assert paths == {
            "device/xiaomi/garnet",
            "kernel/xiaomi/sm7435",
            "vendor/xiaomi/garnet",
            "hardware/xiaomi",
        }
        assert "Manifest written" in result.output

        again = runner.invoke(app, ["manifest", "garnet"])
        assert again.exit_code == 0
        assert "Manifest unchanged" in again.output

        original = marker.read_text(encoding="utf-8")
        marker.write_text(original + "<!-- my custom edit -->\n", encoding="utf-8")
        custom = marker.read_text(encoding="utf-8")

        refused = runner.invoke(app, ["manifest", "garnet"])
        assert refused.exit_code == 1
        assert "Refused to overwrite" in refused.output
        assert marker.read_text(encoding="utf-8") == custom  # preserved

        forced = runner.invoke(app, ["manifest", "garnet", "--force"])
        assert forced.exit_code == 0
        assert "Manifest written" in forced.output
        assert marker.read_text(encoding="utf-8") == original
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


def test_manifest_print_with_branch_override(tmp_path, monkeypatch) -> None:
    import xml.etree.ElementTree as ET
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(cli, "GitHubClient", _ManifestFakeClient)
    _manifest_setup()
    try:
        result = runner.invoke(
            app,
            [
                "manifest",
                "garnet",
                "--print",
                "--branch",
                "LineageOS/android_kernel_xiaomi_sm7435=lineage-23.0",
            ],
        )
        assert result.exit_code == 0
        start = result.output.index("<?xml")
        xml_text = result.output[start:]
        root = ET.fromstring(xml_text)
        kernel_projects = [
            p for p in root.findall("project") if p.attrib["path"] == "kernel/xiaomi/sm7435"
        ]
        assert kernel_projects[0].attrib["revision"] == "lineage-23.0"
        assert not (tmp_path / "manifests" / "garnet_local_manifest.xml").exists()
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


def test_manifest_invalid_branch_override_exits_2(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["manifest", "garnet", "--branch", "nonsense"])
    assert result.exit_code == 2
    assert "Invalid branch override" in result.output


def test_manifest_project_override_and_exclude(tmp_path, monkeypatch) -> None:
    import xml.etree.ElementTree as ET
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(cli, "GitHubClient", _ManifestFakeClient)
    _manifest_setup()
    try:
        result = runner.invoke(
            app,
            [
                "manifest",
                "garnet",
                "--print",
                "--project",
                "vendor/xiaomi/garnet=TheMuppets/proprietary_vendor_xiaomi_garnet",
                "--exclude",
                "hardware/xiaomi",
            ],
        )
        assert result.exit_code == 0
        start = result.output.index("<?xml")
        root = ET.fromstring(result.output[start:])
        projects = {p.attrib["path"]: p.attrib for p in root.findall("project")}
        assert "hardware/xiaomi" not in projects
        assert (
            projects["vendor/xiaomi/garnet"]["name"]
            == "TheMuppets/proprietary_vendor_xiaomi_garnet"
        )
        assert "manual" in result.output.lower()
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


# -------------------------------------------------------------------- sync command


def _sync_setup(tmp_path, monkeypatch):
    from droidtree import cli

    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    (workspace / ".repo").mkdir(parents=True)
    monkeypatch.setenv("DROIDTREE_HOME", str(home))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(cli, "GitHubClient", _ManifestFakeClient)
    calls: list[tuple[list[str], str]] = []

    def fake_runner(command, cwd):
        calls.append((list(command), str(cwd)))
        return 0

    monkeypatch.setattr(cli, "_repo_executable", lambda: "/usr/bin/repo")
    monkeypatch.setattr(cli, "_run_repo_sync", fake_runner)
    _manifest_setup()
    return cli, workspace, calls


def test_sync_requires_repo_workspace(tmp_path, monkeypatch) -> None:

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLUMNS", "200")
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    result = runner.invoke(app, ["sync", "garnet", "--workspace", str(plain_dir)])
    assert result.exit_code == 1
    assert "not an Android Repo workspace" in result.output


def test_sync_dry_run_writes_nothing_and_runs_nothing(tmp_path, monkeypatch) -> None:
    cli, workspace, calls = _sync_setup(tmp_path, monkeypatch)
    try:
        result = runner.invoke(
            app, ["sync", "garnet", "--workspace", str(workspace), "--dry-run"]
        )
        assert result.exit_code == 0
        assert "Dry run" in result.output
        assert "Destination Paths" in result.output
        assert not (workspace / ".repo" / "local_manifests").exists()
        assert calls == []
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


def test_sync_yes_writes_manifest_and_runs_repo_sync(tmp_path, monkeypatch) -> None:
    import xml.etree.ElementTree as ET
    cli, workspace, calls = _sync_setup(tmp_path, monkeypatch)
    try:
        result = runner.invoke(
            app, ["sync", "garnet", "--workspace", str(workspace), "--yes"]
        )
        assert result.exit_code == 0, result.output
        manifest = workspace / ".repo" / "local_manifests" / "droidtree-garnet.xml"
        assert manifest.exists()
        root = ET.fromstring(manifest.read_text(encoding="utf-8"))
        assert len(root.findall("project")) == 4
        assert len(calls) == 1
        command, cwd = calls[0]
        assert command == [
            "/usr/bin/repo",
            "sync",
            "-c",
            "device/xiaomi/garnet",
            "kernel/xiaomi/sm7435",
            "vendor/xiaomi/garnet",
            "hardware/xiaomi",
        ]
        assert cwd == str(workspace.resolve())
        assert "repo sync completed successfully" in result.output
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


def test_sync_existing_manifest_requires_approval(tmp_path, monkeypatch) -> None:
    cli, workspace, calls = _sync_setup(tmp_path, monkeypatch)
    try:
        manifest = workspace / ".repo" / "local_manifests" / "droidtree-garnet.xml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("<manifest><!-- custom --></manifest>", encoding="utf-8")

        refused = runner.invoke(
            app,
            ["sync", "garnet", "--workspace", str(workspace)],
            input="n\n",
        )
        assert refused.exit_code == 1
        assert "preserved" in refused.output
        assert manifest.read_text(encoding="utf-8") == "<manifest><!-- custom --></manifest>"
        assert calls == []

        forced = runner.invoke(
            app,
            ["sync", "garnet", "--workspace", str(workspace), "--yes"],
        )
        assert forced.exit_code == 0
        assert "<!-- custom -->" not in manifest.read_text(encoding="utf-8")
        assert len(calls) == 1
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


def test_sync_conflict_blocks_all_modifications(tmp_path, monkeypatch) -> None:
    cli, workspace, calls = _sync_setup(tmp_path, monkeypatch)
    try:
        device_dir = workspace / "device" / "xiaomi" / "garnet"
        device_dir.mkdir(parents=True)
        (device_dir / "notes.txt").write_text("important", encoding="utf-8")

        result = runner.invoke(
            app, ["sync", "garnet", "--workspace", str(workspace), "--yes"]
        )
        assert result.exit_code == 1
        assert "Conflicts" in result.output
        assert not (workspace / ".repo" / "local_manifests").exists()
        assert calls == []
        assert (device_dir / "notes.txt").read_text(encoding="utf-8") == "important"
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


def test_sync_missing_repo_tool_errors(tmp_path, monkeypatch) -> None:
    cli, workspace, calls = _sync_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "_repo_executable", lambda: None)
    try:
        result = runner.invoke(
            app, ["sync", "garnet", "--workspace", str(workspace), "--yes"]
        )
        assert result.exit_code == 1
        assert "repo' tool not found" in result.output
        assert calls == []
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}


# -------------------------------------------------------------------- roms command


def test_roms_offline_renders_classification(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "260")
    monkeypatch.setattr(cli, "GitHubClient", _ManifestFakeClient)
    official = _api_item(1, "LineageOS/android_device_xiaomi_garnet")
    official["owner"]["type"] = "Organization"
    official["default_branch"] = "lineage-24.0"
    unofficial = _api_item(2, "someone/device_xiaomi_garnet-unofficial")
    unofficial["owner"]["type"] = "User"
    unofficial["description"] = "Unofficial LineageOS port"
    unofficial["default_branch"] = "main"
    kernel = _api_item(3, "LineageOS/android_kernel_xiaomi_sm7435")
    kernel["owner"]["type"] = "Organization"
    kernel["default_branch"] = "lineage-24.0"
    _ManifestFakeClient.items = [official, unofficial, kernel]
    try:
        result = runner.invoke(app, ["roms", "garnet", "--offline"])
    finally:
        _ManifestFakeClient.items = []
    assert result.exit_code == 0
    assert "ROM Compatibility" in result.output
    assert "LineageOS" in result.output
    assert "Official organisation repo" in result.output
    assert "not independently verified" in result.output
    assert "Unofficial personal ports" in result.output
    assert "Related source repositories" in result.output


def test_roms_invalid_codename_exits_2(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["roms", "bad codename!"])
    assert result.exit_code == 2


# ------------------------------------------------------------ report & history


class _ReportFakeClient(_ManifestFakeClient):
    commits: list[dict] = []

    def get_commits(self, full_name: str, ref=None, *, per_page: int = 1):
        return self.commits[:per_page]


def test_report_generates_files_and_history(tmp_path, monkeypatch) -> None:
    import json
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    from droidtree.commands import reporting

    monkeypatch.setattr(cli, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(reporting, "GitHubClient", _ReportFakeClient)
    _manifest_setup()
    _ReportFakeClient.commits = [_commit_item(5, "garnet: latest fix")]
    try:
        result = runner.invoke(app, ["report", "garnet", "--offline"])
        assert result.exit_code == 0, result.output
        reports_dir = tmp_path / "reports"
        json_path = reports_dir / "garnet_report.json"
        html_path = reports_dir / "garnet_report.html"
        txt_path = reports_dir / "garnet_report.txt"
        assert json_path.exists()
        assert html_path.exists()
        assert txt_path.exists()
        data = json.loads(json_path.read_text(encoding="utf-8"))
        assert data["codename"] == "garnet"
        assert data["selected_repositories"][0]["repository"]["full_name"] == (
            "LineageOS/android_device_xiaomi_garnet"
        )
        assert "Android 17" in txt_path.read_text(encoding="utf-8")
        assert "DroidTree Research Report" in html_path.read_text(encoding="utf-8")
        assert "Research Report" in result.output
        assert "Saved to history as report #1" in result.output

        listing = runner.invoke(app, ["history"])
        assert listing.exit_code == 0
        assert "Research History" in listing.output
        assert "garnet" in listing.output
        assert "LineageOS/android_device_xiaomi_garnet" in listing.output

        shown = runner.invoke(app, ["history", "1", "--format", "json"])
        assert shown.exit_code == 0
        assert json.loads(shown.output)["codename"] == "garnet"

        missing = runner.invoke(app, ["history", "999"])
        assert missing.exit_code == 1
        assert "No saved report with ID 999" in missing.output
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}
        _ReportFakeClient.commits = []


def test_report_invalid_format_exits_2(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["report", "garnet", "--format", "xml"])
    assert result.exit_code == 2
    assert "Unsupported format" in result.output


def test_report_no_save_skips_history(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    from droidtree.commands import reporting

    monkeypatch.setattr(cli, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(reporting, "GitHubClient", _ReportFakeClient)
    _manifest_setup()
    _ReportFakeClient.commits = [_commit_item(5, "fix")]
    try:
        result = runner.invoke(
            app, ["report", "garnet", "--offline", "--no-save", "--format", "txt"]
        )
        assert result.exit_code == 0, result.output
        assert (tmp_path / "reports" / "garnet_report.txt").exists()
        assert not (tmp_path / "reports" / "garnet_report.json").exists()
        assert not (tmp_path / "research.db").exists()
        listing = runner.invoke(app, ["history"])
        assert "No saved research history found" in listing.output
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}
        _ReportFakeClient.commits = []


def test_help_lists_all_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in (
        "search",
        "versions",
        "analyze",
        "branches",
        "dependencies",
        "manifest",
        "sync",
        "menuconfig",
        "roms",
        "report",
        "history",
    ):
        assert command in result.output


# --------------------------------------------------------------- menuconfig command


def test_menuconfig_requires_tty(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["menuconfig", "garnet"])
    assert result.exit_code == 1
    assert "interactive terminal" in result.output


def test_menuconfig_generate_writes_config_and_manifest(tmp_path, monkeypatch) -> None:
    import xml.etree.ElementTree as ET
    from droidtree import cli
    from droidtree.commands import menuconfig as mc
    from droidtree.core.device_config import load_device_config

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    monkeypatch.setattr(cli, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "_is_interactive", lambda: True)

    def fake_ui(state):
        entries = state.entries()
        index = next(i for i, entry in enumerate(entries) if entry.key == "generate")
        state.view_stack[-1].index = index
        state.handle_key("ENTER")
        state.exit_requested = True

    monkeypatch.setattr(mc, "_run_menuconfig_ui", fake_ui)
    _manifest_setup()
    _ReportFakeClient.commits = [_commit_item(5, "fix")]
    try:
        result = runner.invoke(app, ["menuconfig", "garnet"])
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}
        _ReportFakeClient.commits = []

    assert result.exit_code == 0, result.output
    cfg_path = tmp_path / "configs" / "garnet.config.json"
    assert cfg_path.exists()
    config = load_device_config(cfg_path)
    assert config.codename == "garnet"
    assert config.device_tree == "LineageOS/android_device_xiaomi_garnet"
    assert config.device_tree_branch == "lineage-24.0"
    assert {project.kind for project in config.projects} == {
        DependencyKind.KERNEL,
        DependencyKind.VENDOR,
        DependencyKind.HARDWARE,
    }
    manifest = tmp_path / "manifests" / "garnet_local_manifest.xml"
    assert manifest.exists()
    root = ET.fromstring(manifest.read_text(encoding="utf-8"))
    assert len(root.findall("project")) == 4
    assert "menuconfig closed" in result.output


def test_menuconfig_repairs_stale_config_with_zero_projects(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.commands import menuconfig as mc
    from droidtree.core.device_config import load_device_config, save_device_config
    from droidtree.models.menuconfig import DeviceConfig

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    monkeypatch.setattr(cli, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "_is_interactive", lambda: True)

    cfg_path = tmp_path / "configs" / "garnet.config.json"
    save_device_config(
        DeviceConfig(
            codename="garnet",
            device_tree="LineageOS/android_device_xiaomi_garnet",
            device_tree_branch="lineage-24.0",
            projects=[],
        ),
        cfg_path,
    )
    seen = []
    dialog_lines = []

    def fake_ui(state):
        seen.append([p.path for p in state.projects])
        entries = state.entries()
        index = next(i for i, entry in enumerate(entries) if entry.key == "save")
        state.view_stack[-1].index = index
        state.handle_key("ENTER")
        if state.dialog is not None:
            dialog_lines.extend(state.dialog.lines)
        state.exit_requested = True

    monkeypatch.setattr(mc, "_run_menuconfig_ui", fake_ui)
    _manifest_setup()
    _ReportFakeClient.commits = [_commit_item(5, "fix")]
    try:
        result = runner.invoke(app, ["menuconfig", "garnet"])
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}
        _ReportFakeClient.commits = []

    assert result.exit_code == 0, result.output
    assert seen and len(seen[0]) == 3
    config = load_device_config(cfg_path)
    assert len(config.projects) == 3
    assert all(project.enabled for project in config.projects)
    assert any("3 enabled" in line for line in dialog_lines)


def test_manifest_uses_menuconfig_file(tmp_path, monkeypatch) -> None:
    import xml.etree.ElementTree as ET
    from droidtree import cli
    from droidtree.core.device_config import save_device_config
    from droidtree.models.menuconfig import ConfigProject, DeviceConfig

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    monkeypatch.setattr(cli, "GitHubClient", _ManifestFakeClient)
    _manifest_setup()
    cfg_path = tmp_path / "my.config.json"
    save_device_config(
        DeviceConfig(
            codename="garnet",
            device_tree="LineageOS/android_device_xiaomi_garnet",
            device_tree_branch="lineage-24.0",
            projects=[
                ConfigProject(
                    path="kernel/xiaomi/sm7435",
                    repository="LineageOS/android_kernel_xiaomi_sm7435",
                    branch="lineage-23.0",
                    kind=DependencyKind.KERNEL,
                ),
                ConfigProject(
                    path="vendor/xiaomi/garnet",
                    repository="TheMuppets/proprietary_vendor_xiaomi_garnet",
                    branch="lineage-24.0",
                    kind=DependencyKind.VENDOR,
                ),
                ConfigProject(
                    path="hardware/xiaomi",
                    repository="LineageOS/android_hardware_xiaomi",
                    branch="lineage-24.0",
                    kind=DependencyKind.HARDWARE,
                    enabled=False,
                ),
            ],
        ),
        cfg_path,
    )
    try:
        result = runner.invoke(
            app, ["manifest", "garnet", "--config", str(cfg_path), "--print"]
        )
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}

    assert result.exit_code == 0, result.output
    xml_text = result.output[result.output.index("<?xml"):]
    root = ET.fromstring(xml_text)
    projects = {p.attrib["path"]: p.attrib for p in root.findall("project")}
    assert projects["kernel/xiaomi/sm7435"]["revision"] == "lineage-23.0"
    assert (
        projects["vendor/xiaomi/garnet"]["name"]
        == "TheMuppets/proprietary_vendor_xiaomi_garnet"
    )
    assert "hardware/xiaomi" not in projects


def test_manifest_config_codename_mismatch_exits_2(tmp_path, monkeypatch) -> None:
    from droidtree.core.device_config import save_device_config
    from droidtree.models.menuconfig import DeviceConfig

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    cfg_path = tmp_path / "other.config.json"
    save_device_config(
        DeviceConfig(codename="other", device_tree="o/r", device_tree_branch="main"),
        cfg_path,
    )
    result = runner.invoke(
        app, ["manifest", "garnet", "--config", str(cfg_path), "--print"]
    )
    assert result.exit_code == 2
    assert "for codename 'other'" in result.output


def test_sync_dry_run_uses_menuconfig_file(tmp_path, monkeypatch) -> None:
    from droidtree.core.device_config import save_device_config
    from droidtree.models.menuconfig import ConfigProject, DeviceConfig

    cli, workspace, calls = _sync_setup(tmp_path, monkeypatch)
    cfg_path = tmp_path / "garnet.config.json"
    save_device_config(
        DeviceConfig(
            codename="garnet",
            device_tree="LineageOS/android_device_xiaomi_garnet",
            device_tree_branch="lineage-24.0",
            projects=[
                ConfigProject(
                    path="kernel/xiaomi/sm7435",
                    repository="LineageOS/android_kernel_xiaomi_sm7435",
                    branch="lineage-23.0",
                    kind=DependencyKind.KERNEL,
                ),
            ],
        ),
        cfg_path,
    )
    try:
        result = runner.invoke(
            app,
            [
                "sync",
                "garnet",
                "--workspace",
                str(workspace),
                "--config",
                str(cfg_path),
                "--dry-run",
            ],
        )
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}
    assert result.exit_code == 0, result.output
    assert "lineage-23.0" in result.output
    assert calls == []


# ------------------------------------------------- menuconfig start screen


def test_menuconfig_start_screen_typed_codename(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.commands import menuconfig as mc
    from droidtree.ui.menuconfig import MenuConfigState, WelcomeState

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    monkeypatch.setattr(cli, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "_is_interactive", lambda: True)
    seen = []

    def fake_ui(state):
        seen.append(state)
        if isinstance(state, WelcomeState):
            index = next(i for i, e in enumerate(state.entries()) if e.key == "new")
            state.view_stack[-1].index = index
            state.handle_key("ENTER")
            for char in "garnet":
                state.handle_key(f"CHAR:{char}")
            state.handle_key("ENTER")
            assert state.chosen == ("garnet", None)
            assert state.exit_requested is True
        else:
            entries = state.entries()
            index = next(i for i, e in enumerate(entries) if e.key == "generate")
            state.view_stack[-1].index = index
            state.handle_key("ENTER")
            state.exit_requested = True

    monkeypatch.setattr(mc, "_run_menuconfig_ui", fake_ui)
    _manifest_setup()
    _ReportFakeClient.commits = [_commit_item(5, "fix")]
    try:
        result = runner.invoke(app, ["menuconfig"])
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}
        _ReportFakeClient.commits = []

    assert result.exit_code == 0, result.output
    assert len(seen) == 2
    assert isinstance(seen[0], WelcomeState)
    assert isinstance(seen[1], MenuConfigState)
    assert seen[1].codename == "garnet"
    assert (tmp_path / "configs" / "garnet.config.json").exists()
    assert (tmp_path / "manifests" / "garnet_local_manifest.xml").exists()
    assert "menuconfig closed" in result.output


def test_menuconfig_start_screen_saved_config_entry(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.commands import menuconfig as mc
    from droidtree.core.device_config import save_device_config
    from droidtree.models.menuconfig import ConfigProject, DeviceConfig
    from droidtree.ui.menuconfig import MenuConfigState, WelcomeState

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "220")
    monkeypatch.setattr(cli, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "_is_interactive", lambda: True)

    cfg_path = tmp_path / "configs" / "garnet.config.json"
    save_device_config(
        DeviceConfig(
            codename="garnet",
            device_tree="LineageOS/android_device_xiaomi_garnet",
            device_tree_branch="lineage-24.0",
            projects=[
                ConfigProject(
                    path="kernel/xiaomi/sm7435",
                    repository="LineageOS/android_kernel_xiaomi_sm7435",
                    branch="lineage-24.0",
                    kind=DependencyKind.KERNEL,
                )
            ],
        ),
        cfg_path,
    )
    seen = []

    def fake_ui(state):
        seen.append(state)
        if isinstance(state, WelcomeState):
            assert any(e.key == "saved:0" for e in state.entries())
            assert any("garnet" in e.label for e in state.entries())
            state.handle_key("ENTER")  # first entry is the saved config
            assert state.chosen == ("garnet", str(cfg_path))
        else:
            state.handle_key("QUIT")  # clean state exits immediately

    monkeypatch.setattr(mc, "_run_menuconfig_ui", fake_ui)
    _manifest_setup()
    _ReportFakeClient.commits = [_commit_item(5, "fix")]
    try:
        result = runner.invoke(app, ["menuconfig"])
    finally:
        _ManifestFakeClient.items = []
        _ManifestFakeClient.files = {}
        _ManifestFakeClient.branches = {}
        _ReportFakeClient.commits = []

    assert result.exit_code == 0, result.output
    assert len(seen) == 2
    assert isinstance(seen[0], WelcomeState)
    assert isinstance(seen[1], MenuConfigState)
    assert seen[1].codename == "garnet"


def test_menuconfig_start_screen_quit(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.commands import menuconfig as mc
    from droidtree.ui.menuconfig import WelcomeState

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "GitHubClient", _ReportFakeClient)
    monkeypatch.setattr(mc, "_is_interactive", lambda: True)
    seen = []

    def fake_ui(state):
        seen.append(state)
        state.handle_key("QUIT")

    monkeypatch.setattr(mc, "_run_menuconfig_ui", fake_ui)
    result = runner.invoke(app, ["menuconfig"])
    assert result.exit_code == 0
    assert len(seen) == 1 and isinstance(seen[0], WelcomeState)
    assert "menuconfig closed" in result.output
