"""Tests for menuconfig state machine, renderer and device config I/O."""

from datetime import datetime, timezone

import pytest

from droidtree.core.device_config import (
    build_device_tree_candidates,
    build_project_candidates,
    config_from_plan,
    default_config_path,
    format_branch_label,
    format_dependency_rows,
    load_device_config,
    make_branch_choices,
    merge_config_with_overrides,
    save_device_config,
)
from droidtree.models.branch import BranchInfo
from droidtree.models.dependency import (
    Dependency,
    DependencyKind,
    DependencyReport,
    MatchStatus,
)
from droidtree.models.evaluation import Evaluation, RepoClassification, ScoreFactor
from droidtree.models.manifest import BranchSource, ManifestPlan, ManifestProject
from droidtree.models.menuconfig import (
    BranchChoice,
    ConfigProject,
    DeviceConfig,
    RepositoryCandidate,
)
from droidtree.models.repository import RepoKind, Repository
from droidtree.ui.menuconfig import (
    MenuConfigState,
    ViewName,
    render_screen,
)


def make_repo(
    full_name: str,
    *,
    repo_id: int = 1,
    kind: RepoKind = RepoKind.KERNEL,
    default_branch: str = "lineage-24.0",
    classification: RepoClassification = RepoClassification.OFFICIAL,
) -> Repository:
    owner, name = full_name.split("/", 1)
    repo = Repository(
        id=repo_id,
        full_name=full_name,
        name=name,
        owner=owner,
        owner_type="Organization",
        html_url=f"https://github.com/{full_name}",
        default_branch=default_branch,
        kind=kind,
    )
    repo.evaluation = Evaluation(
        classification=classification,
        classification_reason="reason",
        confidence=80,
        factors=[ScoreFactor(label="x", points=80, detail="d")],
    )
    return repo


def base_config() -> DeviceConfig:
    return DeviceConfig(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ConfigProject(
                path="kernel/xiaomi/sm7435",
                repository="LineageOS/android_kernel_xiaomi_sm7435",
                branch="lineage-24.0",
                kind=DependencyKind.KERNEL,
            ),
            ConfigProject(
                path="vendor/xiaomi/garnet",
                repository="TheMuppets/proprietary_vendor_xiaomi_garnet",
                branch="lineage-24.0",
                kind=DependencyKind.VENDOR,
            ),
        ],
    )


def make_state(**kwargs):
    saved: list[DeviceConfig] = []
    manifests: list[DeviceConfig] = []

    def save_cb(config):
        saved.append(config)
        return f"Configuration saved to /tmp/{config.codename}.config.json\nProjects: {len(config.projects)}"

    def manifest_cb(config):
        manifests.append(config)
        return "Local manifest written: /tmp/manifest.xml\nProjects: 3"

    def branch_loader(repo_name):
        return [
            BranchChoice(name="lineage-24.0", label="(Android 17, 2026-12-16)"),
            BranchChoice(name="lineage-23.0", label="(Android 16, 2026-01-26)"),
            BranchChoice(name="lineage-22.2", label="(Android 15, 2025-09-01)"),
        ]

    defaults = dict(
        codename="garnet",
        config=base_config(),
        config_path="/tmp/garnet.config.json",
        device_tree_candidates=[
            RepositoryCandidate(
                full_name="LineageOS/android_device_xiaomi_garnet",
                default_branch="lineage-24.0",
                detail="Official, 80",
            ),
            RepositoryCandidate(
                full_name="someone/android_device_xiaomi_garnet",
                default_branch="main",
                detail="Personal Port, 30",
            ),
        ],
        project_candidates={
            "kernel/xiaomi/sm7435": [
                RepositoryCandidate(
                    full_name="LineageOS/android_kernel_xiaomi_sm7435",
                    default_branch="lineage-24.0",
                    detail="Official, 80",
                ),
                RepositoryCandidate(
                    full_name="someone/kernel_xiaomi_sm7435",
                    default_branch="main",
                    detail="Personal Port, 30",
                ),
            ],
            "vendor/xiaomi/garnet": [
                RepositoryCandidate(
                    full_name="TheMuppets/proprietary_vendor_xiaomi_garnet",
                    default_branch="lineage-24.0",
                    detail="Official, 75",
                ),
                RepositoryCandidate(
                    full_name="crdroidandroid/proprietary_vendor_xiaomi_garnet",
                    default_branch="17.0",
                    detail="Official, 85",
                ),
            ],
        },
        dependency_rows=[
            "[Kernel] [Verified] kernel/xiaomi/sm7435 → LineageOS/android_kernel_xiaomi_sm7435",
            "[Vendor] [Inferred] vendor/xiaomi/garnet → TheMuppets/proprietary_vendor_xiaomi_garnet",
        ],
        dependency_targets=["kernel/xiaomi/sm7435", "vendor/xiaomi/garnet"],
        branch_loader=branch_loader,
        save_callback=save_cb,
        manifest_callback=manifest_cb,
    )
    defaults.update(kwargs)
    state = MenuConfigState(**defaults)
    return state, saved, manifests


def select_entry(state: MenuConfigState, key: str) -> None:
    entries = state.entries()
    index = next(
        i for i, entry in enumerate(entries) if entry.key == key or key in entry.label
    )
    state.view_stack[-1].index = index


def enter_entry(state: MenuConfigState, key: str) -> None:
    select_entry(state, key)
    state.handle_key("ENTER")


# --------------------------------------------------------------- config models


def test_device_config_derivations() -> None:
    config = base_config()
    config.projects.append(
        ConfigProject(
            path="hardware/xiaomi",
            repository="LineageOS/android_hardware_xiaomi",
            branch="lineage-24.0",
            kind=DependencyKind.HARDWARE,
            enabled=False,
        )
    )
    assert config.branch_overrides() == {
        "lineageos/android_device_xiaomi_garnet": "lineage-24.0",
        "lineageos/android_kernel_xiaomi_sm7435": "lineage-24.0",
        "themuppets/proprietary_vendor_xiaomi_garnet": "lineage-24.0",
    }
    assert config.project_overrides() == {
        "kernel/xiaomi/sm7435": "LineageOS/android_kernel_xiaomi_sm7435",
        "vendor/xiaomi/garnet": "TheMuppets/proprietary_vendor_xiaomi_garnet",
    }
    assert config.exclude_paths() == ["hardware/xiaomi"]


def test_save_and_load_config_roundtrip(tmp_path) -> None:
    path = tmp_path / "configs" / "garnet.config.json"
    save_device_config(base_config(), path)
    loaded = load_device_config(path)
    assert loaded == base_config()


def test_load_missing_and_corrupt_config(tmp_path) -> None:
    with pytest.raises(ValueError, match="not found"):
        load_device_config(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid configuration"):
        load_device_config(bad)


def test_default_config_path(tmp_path) -> None:
    from droidtree.core.config import Settings

    settings = Settings(data_dir=tmp_path)
    assert default_config_path(settings, "garnet") == tmp_path / "configs" / "garnet.config.json"


def test_merge_config_with_overrides() -> None:
    config = base_config()
    config.projects[1].enabled = False
    device_tree, branches, projects, excludes = merge_config_with_overrides(
        config,
        "GARNET",
        device_tree="crdroidandroid/android_device_xiaomi_garnet",
        branch_overrides={"lineageos/android_kernel_xiaomi_sm7435": "lineage-23.0"},
        project_overrides={"hardware/xiaomi": "LineageOS/android_hardware_xiaomi"},
        exclude_paths=["extra/path"],
    )
    assert device_tree == "crdroidandroid/android_device_xiaomi_garnet"
    assert branches["lineageos/android_kernel_xiaomi_sm7435"] == "lineage-23.0"
    assert branches["lineageos/android_device_xiaomi_garnet"] == "lineage-24.0"
    assert projects == {"kernel/xiaomi/sm7435": "LineageOS/android_kernel_xiaomi_sm7435",
                        "hardware/xiaomi": "LineageOS/android_hardware_xiaomi"}
    assert excludes == ["vendor/xiaomi/garnet", "extra/path"]

    with pytest.raises(ValueError, match="for codename"):
        merge_config_with_overrides(
            config,
            "other",
            device_tree=None,
            branch_overrides={},
            project_overrides={},
            exclude_paths=[],
        )


def test_config_from_plan() -> None:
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
                branch_source=BranchSource.DEFAULT,
                status="device tree",
            ),
            ManifestProject(
                path="kernel/xiaomi/sm7435",
                name="LineageOS/android_kernel_xiaomi_sm7435",
                revision="lineage-24.0",
                kind=DependencyKind.KERNEL,
                branch_source=BranchSource.OVERRIDE,
                status="verified",
            ),
        ],
    )
    config = config_from_plan(plan)
    assert config.device_tree == "LineageOS/android_device_xiaomi_garnet"
    assert config.device_tree_branch == "lineage-24.0"
    assert len(config.projects) == 1
    project = config.projects[0]
    assert project.path == "kernel/xiaomi/sm7435"
    assert project.repository == "LineageOS/android_kernel_xiaomi_sm7435"
    assert project.branch == "lineage-24.0"
    assert project.branch_source == "override"


def test_candidate_and_row_helpers() -> None:
    repos = [
        make_repo("LineageOS/android_device_xiaomi_garnet", repo_id=1, kind=RepoKind.DEVICE_TREE),
        make_repo("someone/android_device_xiaomi_garnet", repo_id=2, kind=RepoKind.DEVICE_TREE,
                  classification=RepoClassification.PERSONAL),
        make_repo("LineageOS/android_kernel_xiaomi_sm7435", repo_id=3),
    ]
    dt_candidates = build_device_tree_candidates(
        repos, "LineageOS/android_device_xiaomi_garnet", "lineage-24.0"
    )
    assert [c.full_name for c in dt_candidates] == [
        "LineageOS/android_device_xiaomi_garnet",
        "someone/android_device_xiaomi_garnet",
    ]
    assert dt_candidates[0].detail == "Official, 80"

    plan = ManifestPlan(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ManifestProject(
                path="kernel/xiaomi/sm7435",
                name="LineageOS/android_kernel_xiaomi_sm7435",
                revision="lineage-24.0",
                kind=DependencyKind.KERNEL,
                status="verified",
            )
        ],
    )
    dep_report = DependencyReport(
        repository="LineageOS/android_device_xiaomi_garnet",
        branch="lineage-24.0",
        dependencies=[
            Dependency(
                kind=DependencyKind.KERNEL,
                target_path="kernel/xiaomi/sm7435",
                repository="LineageOS/android_kernel_xiaomi_sm7435",
                matched_repository=repos[2],
                other_matches=["someone/kernel_xiaomi_sm7435"],
                status=MatchStatus.VERIFIED,
            )
        ],
    )
    candidates = build_project_candidates(plan, dep_report, repos, "garnet")
    names = [c.full_name for c in candidates["kernel/xiaomi/sm7435"]]
    assert names[0] == "LineageOS/android_kernel_xiaomi_sm7435"
    assert "someone/kernel_xiaomi_sm7435" in names

    rows = format_dependency_rows(dep_report)
    assert rows == [
        "[Kernel] [Verified] kernel/xiaomi/sm7435 → LineageOS/android_kernel_xiaomi_sm7435"
    ]
    assert format_dependency_rows(None) == ["No dependency report available."]

    branch = BranchInfo(
        name="lineage-24.0",
        android_version=17,
        last_commit_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        last_commit_subject="garnet: fix camera",
    )
    label = format_branch_label(branch)
    assert "Android 17" in label and "2026-12-16" in label and "fix camera" in label
    choices = make_branch_choices([branch])
    assert choices[0].name == "lineage-24.0"
    assert choices[0].label == label


# --------------------------------------------------------------- state machine


def test_render_root_screen() -> None:
    state, _, _ = make_state()
    screen = render_screen(state, width=100, height=24)
    text = "\n".join(screen.lines)
    assert len(screen.lines) == 24
    assert all(len(line) <= 100 for line in screen.lines)
    assert ".config - DroidTree Configuration (garnet)" in text
    assert "Device tree: LineageOS/android_device_xiaomi_garnet" in text
    assert "Kernel dependencies (1)  --->" in text
    assert "Vendor dependencies (1)  --->" in text
    assert "Save configuration" in text
    assert "Exit" in text
    assert "Enter Open/Select" in text
    assert screen.highlight == 2


def test_navigation_toggle_checkbox_and_branch_selection() -> None:
    state, saved, _ = make_state()
    enter_entry(state, "group:kernel")
    assert state.view_stack[-1].name is ViewName.PROJECT_LIST
    entries = state.entries()
    assert entries[0].label.startswith("[x] kernel/xiaomi/sm7435")

    # Space toggles inclusion and marks the config dirty.
    state.handle_key("SPACE")
    assert state.entries()[0].label.startswith("[ ] kernel/xiaomi/sm7435")
    assert state.dirty is True
    assert state.to_config().projects[0].enabled is False

    # Enter opens the project detail submenu.
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    details = [entry.label for entry in state.entries()]
    assert any("Include this project" in label for label in details)
    assert any("Branch: lineage-24.0" in label for label in details)
    assert any("Repository: LineageOS/android_kernel_xiaomi_sm7435" in label for label in details)

    # Open branch selection (loads lazily via callback).
    state.handle_key("DOWN")
    assert state.view_stack[-1].index == 1
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.BRANCH_LIST
    branch_labels = [entry.label for entry in state.entries()]
    assert branch_labels[0].startswith("(*) lineage-24.0")
    assert any("lineage-23.0" in label for label in branch_labels)
    state.handle_key("DOWN")
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    assert state.to_config().projects[0].branch == "lineage-23.0"
    assert state.to_config().projects[0].branch_source == "override"

    # Repository selection asks which branch to take from the new repository.
    state.handle_key("DOWN")
    assert state.view_stack[-1].index == 2
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.REPO_LIST
    assert any("someone/kernel_xiaomi_sm7435" in e.label for e in state.entries())
    state.handle_key("DOWN")
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.BRANCH_LIST
    project = state.to_config().projects[0]
    assert project.repository == "someone/kernel_xiaomi_sm7435"
    assert project.branch == "main"  # default shown until a branch is chosen
    assert project.branch_source == "default"
    branch_labels = [entry.label for entry in state.entries()]
    assert branch_labels[0].startswith("(*) main")
    state.handle_key("DOWN")
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    project = state.to_config().projects[0]
    assert project.branch == "lineage-24.0"
    assert project.branch_source == "override"

    # Esc returns up the hierarchy.
    state.handle_key("ESC")
    assert state.view_stack[-1].name is ViewName.PROJECT_LIST
    state.handle_key("ESC")
    assert state.view_stack[-1].name is ViewName.ROOT


def test_branch_loader_error_shows_dialog() -> None:
    def failing_loader(repo_name):
        raise RuntimeError("rate limit")

    state, _, _ = make_state(branch_loader=failing_loader)
    enter_entry(state, "group:kernel")
    state.handle_key("ENTER")  # project detail
    state.handle_key("DOWN")
    state.handle_key("ENTER")  # branch list fails
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    assert state.dialog is not None
    assert state.dialog.title == "Branch lookup failed"
    assert "rate limit" in state.dialog.lines[0]
    state.handle_key("ENTER")
    assert state.dialog is None


def test_device_tree_selection_asks_for_branch() -> None:
    state, _, _ = make_state()
    enter_entry(state, "device_tree")
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE
    labels = [entry.label for entry in state.entries()]
    assert labels[0].startswith("(*) LineageOS/android_device_xiaomi_garnet")
    assert labels[1].startswith("( ) someone/android_device_xiaomi_garnet")
    state.handle_key("DOWN")
    state.handle_key("ENTER")
    # Selecting a different tree asks which branch to take first.
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE_BRANCH_LIST
    assert state.pending_device_tree is not None
    labels = [entry.label for entry in state.entries()]
    assert labels[0].startswith("(*) main")
    state.handle_key("DOWN")
    state.handle_key("ENTER")
    config = state.to_config()
    assert config.device_tree == "someone/android_device_xiaomi_garnet"
    assert config.device_tree_branch == "lineage-24.0"
    assert config.projects == []  # no reload callback supplied
    assert state.dirty is True
    assert state.view_stack[-1].name is ViewName.ROOT

    # Cancelling the branch prompt keeps the old device tree and projects.
    other, _, _ = make_state()
    enter_entry(other, "device_tree")
    other.handle_key("DOWN")
    other.handle_key("ENTER")
    assert other.view_stack[-1].name is ViewName.DEVICE_TREE_BRANCH_LIST
    other.handle_key("ESC")
    assert other.view_stack[-1].name is ViewName.DEVICE_TREE
    assert other.device_tree == "LineageOS/android_device_xiaomi_garnet"
    assert len(other.projects) == 2


def test_save_and_generate_actions() -> None:
    state, saved, manifests = make_state()
    enter_entry(state, "save")
    assert len(saved) == 1
    assert saved[0].codename == "garnet"
    assert state.dialog is not None and state.dialog.title == "Configuration saved"
    assert state.dirty is False
    state.handle_key("ENTER")  # close dialog
    assert state.dialog is None

    enter_entry(state, "group:vendor")
    state.handle_key("SPACE")  # disable vendor -> dirty
    assert state.dirty is True
    state.handle_key("ESC")
    enter_entry(state, "generate")
    assert len(saved) == 2
    assert len(manifests) == 1
    assert manifests[0].projects[1].enabled is False
    assert state.dialog is not None and state.dialog.title == "Local manifest"
    assert state.dirty is False


def test_exit_dialog_yes_no_cancel() -> None:
    state, saved, _ = make_state()
    enter_entry(state, "group:kernel")
    state.handle_key("SPACE")  # dirty
    state.handle_key("ESC")
    state.handle_key("QUIT")
    assert state.dialog is not None and state.dialog.kind == "exit_save"
    assert state.dialog.options == ["Yes", "No", "Cancel"]
    screen = render_screen(state, width=90, height=24)
    dialog_text = "\n".join(screen.lines)
    assert "Save your configuration before exiting?" in dialog_text
    assert "[ Yes ]" in dialog_text and "No" in dialog_text and "Cancel" in dialog_text
    assert screen.highlight is not None

    # Cancel via Esc keeps the editor open.
    state.handle_key("ESC")
    assert state.dialog is None
    assert not state.exit_requested

    # No exits without saving.
    state.handle_key("QUIT")
    state.handle_key("RIGHT")
    assert state.dialog.selected == 1
    state.handle_key("ENTER")
    assert state.exit_requested is True
    assert saved == []

    # Yes saves and exits.
    state2, saved2, _ = make_state()
    enter_entry(state2, "group:kernel")
    state2.handle_key("SPACE")
    state2.handle_key("ESC")
    state2.handle_key("QUIT")
    state2.handle_key("ENTER")  # Yes
    assert state2.exit_requested is True
    assert len(saved2) == 1
    assert saved2[0].projects[0].enabled is False


def test_clean_quit_exits_immediately() -> None:
    state, _, _ = make_state()
    state.handle_key("QUIT")
    assert state.exit_requested is True
    assert state.dialog is None


def test_help_dialog_and_dependency_report() -> None:
    state, _, _ = make_state()
    state.handle_key("HELP")
    assert state.dialog is not None and state.dialog.title == "Help"
    text = "\n".join(render_screen(state, width=100, height=24).lines)
    assert "Keys:" in text
    state.handle_key("ENTER")
    assert state.dialog is None

    enter_entry(state, "dependency_report")
    assert state.view_stack[-1].name is ViewName.DEPENDENCIES
    rows = [entry.label for entry in state.entries()]
    assert rows[0].startswith("[Kernel] [Verified]")
    assert all(entry.selectable is True for entry in state.entries())
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    assert state.view_stack[-1].context == "kernel/xiaomi/sm7435"
    state.handle_key("ESC")
    assert state.view_stack[-1].name is ViewName.DEPENDENCIES
    state.handle_key("ESC")
    assert state.view_stack[-1].name is ViewName.ROOT


def test_esc_at_root_requests_exit_when_clean() -> None:
    state, _, _ = make_state()
    state.handle_key("ESC")
    assert state.exit_requested is True


def test_list_scrolling_shows_indicators() -> None:
    state, _, _ = make_state(
        device_tree_candidates=[
            RepositoryCandidate(full_name=f"org{i}/android_device_xiaomi_garnet", default_branch="main")
            for i in range(30)
        ]
    )
    enter_entry(state, "device_tree")
    for _ in range(10):
        state.handle_key("DOWN")
    screen = render_screen(state, width=70, height=12)
    text = "\n".join(screen.lines)
    assert "▲" in text and "▼" in text
    assert len(screen.lines) == 12


def test_map_key_tokens() -> None:
    import curses

    from droidtree.ui.curses_app import map_key

    assert map_key(curses.KEY_UP) == "UP"
    assert map_key(curses.KEY_DOWN) == "DOWN"
    assert map_key(curses.KEY_ENTER) == "ENTER"
    assert map_key(10) == "ENTER"
    assert map_key(27) == "ESC"
    assert map_key(ord(" ")) == "SPACE"
    assert map_key(ord("q")) == "QUIT"
    assert map_key(ord("s")) == "SAVE"
    assert map_key(ord("?")) == "HELP"
    assert map_key(ord("z")) == "CHAR:z"


# ------------------------------------------------------------- welcome screen


def test_welcome_screen_renders_help_and_choices() -> None:
    from droidtree.ui.menuconfig import SavedConfig, WelcomeState

    welcome = WelcomeState(
        saved_configs=[
            SavedConfig(
                codename="garnet",
                device_tree="LineageOS/android_device_xiaomi_garnet",
                branch="lineage-24.0",
                path="/tmp/garnet.config.json",
            )
        ]
    )
    screen = render_screen(welcome, width=100, height=24)
    text = "\n".join(screen.lines)
    assert ".config - DroidTree Configuration (setup)  —  Start / Help" in text
    assert "DroidTree menuconfig configures repositories and branches" in text
    assert "garnet  —  LineageOS/android_device_xiaomi_garnet @ lineage-24.0" in text
    assert "Enter a device codename" in text
    assert "Help  --->" in text
    assert "Quit" in text
    assert screen.highlight is not None
    assert screen.lines[screen.highlight].startswith(" > ")


def test_welcome_select_saved_config() -> None:
    from droidtree.ui.menuconfig import SavedConfig, WelcomeState

    welcome = WelcomeState(
        saved_configs=[
            SavedConfig(
                codename="garnet",
                device_tree="LineageOS/android_device_xiaomi_garnet",
                branch="lineage-24.0",
                path="/tmp/garnet.config.json",
            )
        ]
    )
    welcome.handle_key("ENTER")
    assert welcome.exit_requested is True
    assert welcome.chosen == ("garnet", "/tmp/garnet.config.json")


def test_welcome_typing_new_codename_with_q_characters() -> None:
    from droidtree.ui.menuconfig import WelcomeState

    welcome = WelcomeState()
    # Select "Enter a device codename..." (first entry when no saved configs).
    assert welcome.entries()[0].key == "new"
    welcome.handle_key("ENTER")
    assert welcome.dialog is not None and welcome.dialog.kind == "input"

    state = render_screen(welcome, width=90, height=24)
    assert "Device Codename" in "\n".join(state.lines)

    for char in "qcyx":
        welcome.handle_key(f"CHAR:{char}")
    welcome.handle_key("BACKSPACE")  # remove x -> "qcy"
    for char in "garnet":  # q and s/h/k letters must be typeable, not shortcuts
        welcome.handle_key(f"CHAR:{char}")
    welcome.handle_key("CHAR: ")  # invalid character ignored
    welcome.handle_key("CHAR:!")
    assert welcome.dialog.lines[-1] == "> qcygarnet_"

    welcome.handle_key("ENTER")
    assert welcome.dialog is None
    assert welcome.exit_requested is True
    assert welcome.chosen == ("qcygarnet", None)


def test_welcome_empty_codename_shows_error_and_esc_cancels() -> None:
    from droidtree.ui.menuconfig import WelcomeState

    welcome = WelcomeState()
    welcome.handle_key("ENTER")  # new
    welcome.handle_key("ENTER")  # empty buffer
    assert welcome.dialog is not None
    assert "Invalid codename" in welcome.dialog.lines[0]
    assert not welcome.exit_requested
    welcome.handle_key("ESC")
    assert welcome.dialog is None
    assert welcome.chosen is None


def test_welcome_help_entry_quit_and_dialog() -> None:
    from droidtree.ui.menuconfig import WelcomeState

    welcome = WelcomeState()
    # Help entry opens the help dialog.
    index = next(i for i, e in enumerate(welcome.entries()) if e.key == "help")
    welcome.view_stack[-1].index = index
    welcome.handle_key("ENTER")
    assert welcome.dialog is not None and welcome.dialog.title == "Help"
    welcome.handle_key("ENTER")
    assert welcome.dialog is None
    # Help key also works.
    welcome.handle_key("HELP")
    assert welcome.dialog is not None
    welcome.handle_key("ESC")
    assert welcome.dialog is None
    # Quit exits without a selection.
    index = next(i for i, e in enumerate(welcome.entries()) if e.key == "quit")
    welcome.view_stack[-1].index = index
    welcome.handle_key("ENTER")
    assert welcome.exit_requested is True
    assert welcome.chosen is None

    other = WelcomeState()
    other.handle_key("QUIT")
    assert other.exit_requested is True


def test_map_key_text_input_mode() -> None:
    from droidtree.ui.curses_app import map_key

    assert map_key(ord("q"), text_input=True) == "CHAR:q"
    assert map_key(ord("k"), text_input=True) == "CHAR:k"
    assert map_key(ord("s"), text_input=True) == "CHAR:s"
    assert map_key(10, text_input=True) == "ENTER"
    assert map_key(27, text_input=True) == "ESC"
    assert map_key(127, text_input=True) == "BACKSPACE"
    assert map_key(ord(" "), text_input=True) == "CHAR: "
    assert map_key(ord("q")) == "QUIT"


def test_device_tree_branch_can_be_changed() -> None:
    state, _saved, _manifests = make_state()
    assert state.entries()[0].key == "device_tree"
    state.handle_key("ENTER")  # open device tree view
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE
    entries = state.entries()
    assert entries[-1].key == "device_tree_branch"
    assert "lineage-24.0" in entries[-1].label

    enter_entry(state, "device_tree_branch")  # open branch list
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE_BRANCH_LIST
    branch_entries = state.entries()
    assert [e.key for e in branch_entries] == ["lineage-24.0", "lineage-23.0", "lineage-22.2"]
    assert branch_entries[0].label.startswith("(*)")
    # The default branch (lineage-24.0) is preselected.
    assert state.view_stack[-1].index == 0
    screen = render_screen(state, width=100, height=24)
    assert "Device Tree Branch Selection" in screen.lines[0]

    state.handle_key("DOWN")
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE
    assert state.device_tree_branch == "lineage-23.0"
    assert "Selected branch 'lineage-23.0'" in state.status_message
    assert state.dirty is True
    # Projects are preserved when only the device tree branch changes.
    assert len(state.projects) == 2
    config = state.to_config()
    assert config.device_tree_branch == "lineage-23.0"
    assert config.branch_overrides()[config.device_tree.lower()] == "lineage-23.0"


def test_device_tree_branch_loader_error_shows_dialog() -> None:
    def failing_loader(repo_name):
        raise RuntimeError("GitHub unavailable")

    state, _saved, _manifests = make_state(branch_loader=failing_loader)
    state.handle_key("ENTER")
    enter_entry(state, "device_tree_branch")
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE
    assert state.dialog is not None and state.dialog.title == "Branch lookup failed"
    assert state.device_tree_branch == "lineage-24.0"


def test_render_loading_screen_shows_spinner_and_message() -> None:
    from droidtree.ui.menuconfig import render_loading_screen

    screen = render_loading_screen(
        "garnet", "Loading branches for LineageOS/android_kernel_xiaomi_sm7435…", 0, 80, 24
    )
    text = "\n".join(screen.lines)
    assert len(screen.lines) == 24
    assert all(len(line) <= 80 for line in screen.lines)
    assert "DroidTree Configuration (garnet)  —  Loading" in screen.lines[0]
    assert "| Loading branches for" in text
    assert "Loading, please wait…" in text
    assert screen.highlight is None

    frame_one = render_loading_screen("garnet", "Working…", 1, 80, 24)
    assert "/ Working…" in "\n".join(frame_one.lines)


def test_loading_message_set_during_slow_callbacks() -> None:
    holder: dict[str, object] = {}
    seen: list[tuple[str, str | None]] = []

    def branch_loader(repo_name: str):
        seen.append(("branch", holder["state"].loading_message))
        return [BranchChoice(name="lineage-24.0", label="")]

    def save_cb(config):
        seen.append(("save", holder["state"].loading_message))
        return "Saved."

    def manifest_cb(config):
        seen.append(("manifest", holder["state"].loading_message))
        return "Manifest written."

    state, _saved, _manifests = make_state(
        branch_loader=branch_loader,
        save_callback=save_cb,
        manifest_callback=manifest_cb,
    )
    holder["state"] = state

    state.handle_key("ENTER")  # Device tree view
    enter_entry(state, "device_tree_branch")
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE_BRANCH_LIST
    assert ("branch", "Loading branches for LineageOS/android_device_xiaomi_garnet…") in seen
    assert state.loading_message is None
    state.handle_key("ESC")  # back to device tree view
    state.handle_key("ESC")  # back to root

    enter_entry(state, "save")
    assert ("save", "Saving configuration…") in seen
    assert state.loading_message is None
    if state.dialog is not None:
        state.handle_key("ENTER")

    enter_entry(state, "generate")
    assert ("manifest", "Generating local manifest…") in seen
    assert state.loading_message is None


def test_loading_message_cleared_after_loader_failure() -> None:
    def failing_loader(repo_name):
        raise RuntimeError("boom")

    state, _saved, _manifests = make_state(branch_loader=failing_loader)
    state.handle_key("ENTER")
    enter_entry(state, "device_tree_branch")
    assert state.loading_message is None
    assert state.dialog is not None and state.dialog.title == "Branch lookup failed"


def test_run_loading_screen_runs_task_when_worker_finishes_fast() -> None:
    from droidtree.ui.curses_app import run_loading_screen

    # With an instant task the worker finishes before curses is entered, so
    # the result is returned directly (no terminal required in unit tests).
    assert run_loading_screen("garnet", "Loading…", lambda: 42) == 42


def test_run_loading_screen_reraises_task_error() -> None:
    from droidtree.ui.curses_app import run_loading_screen

    def boom():
        raise RuntimeError("failed")

    with pytest.raises(RuntimeError, match="failed"):
        run_loading_screen("garnet", "Loading…", boom)


# ------------------------------------------------------------------- mouse


def test_rendered_screen_exposes_clickable_entry_rows() -> None:
    state, _saved, _manifests = make_state()
    screen = render_screen(state, width=100, height=24)
    entries = state.entries()
    assert set(screen.entry_rows.values()) == set(range(len(entries)))
    for row, index in screen.entry_rows.items():
        assert row < len(screen.lines)
        assert screen.lines[row].startswith(" > " if index == state.current_index() else "   ")
    first_row = next(row for row, index in screen.entry_rows.items() if index == 0)
    assert "Device tree:" in screen.lines[first_row]


def test_mouse_click_activates_entry_and_opens_submenu() -> None:
    from droidtree.ui.menuconfig import handle_mouse

    state, _saved, _manifests = make_state()
    screen = render_screen(state, width=100, height=24)
    dt_row = next(row for row, index in screen.entry_rows.items() if index == 0)

    assert handle_mouse(state, screen, "CLICK", 10, 0) is False  # title row
    assert state.view_stack[-1].name is ViewName.ROOT
    assert handle_mouse(state, screen, "CLICK", 10, dt_row) is True
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE


def test_mouse_wheel_moves_selection() -> None:
    from droidtree.ui.menuconfig import handle_mouse

    state, _saved, _manifests = make_state()
    screen = render_screen(state, width=100, height=24)
    assert state.current_index() == 0
    assert handle_mouse(state, screen, "WHEEL_DOWN", 0, 0) is True
    assert state.current_index() == 1
    assert handle_mouse(state, screen, "WHEEL_DOWN", 0, 0) is True
    assert state.current_index() == 2
    assert handle_mouse(state, screen, "WHEEL_UP", 0, 0) is True
    assert state.current_index() == 1
    assert handle_mouse(state, screen, "MIDDLE", 0, 0) is False


def test_mouse_click_on_dialog_buttons() -> None:
    from droidtree.ui.menuconfig import handle_mouse

    state, saved, _manifests = make_state()
    root = render_screen(state, width=100, height=24)
    save_row = next(
        row for row, index in root.entry_rows.items() if state.entries()[index].key == "save"
    )
    assert handle_mouse(state, root, "CLICK", 5, save_row) is True
    assert state.dialog is not None and state.dialog.title == "Configuration saved"
    assert len(saved) == 1

    dialog_screen = render_screen(state, width=100, height=24)
    assert dialog_screen.option_spans
    row, start, end, option_index = dialog_screen.option_spans[0]
    assert option_index == 0
    assert handle_mouse(state, dialog_screen, "CLICK", start - 1, row) is False
    assert handle_mouse(state, dialog_screen, "CLICK", start, row) is True
    assert state.dialog is None

    # Exit-save dialog: click "No" (option index 1) to exit without saving.
    state.device_tree_branch = "lineage-23.0"
    assert state.dirty
    root = render_screen(state, width=100, height=24)
    exit_row = next(
        row for row, index in root.entry_rows.items() if state.entries()[index].key == "exit"
    )
    assert handle_mouse(state, root, "CLICK", 5, exit_row) is True
    exit_screen = render_screen(state, width=100, height=24)
    no_span = next(span for span in exit_screen.option_spans if span[3] == 1)
    assert handle_mouse(state, exit_screen, "CLICK", no_span[1], no_span[0]) is True
    assert state.exit_requested is True
    assert len(saved) == 1  # "No" did not save again


def test_mouse_wheel_moves_dialog_option_selection() -> None:
    from droidtree.ui.menuconfig import handle_mouse

    state, _saved, _manifests = make_state()
    state.device_tree_branch = "lineage-23.0"  # dirty -> exit dialog has 3 options
    state.handle_key("QUIT")
    assert state.dialog is not None and state.dialog.options == ["Yes", "No", "Cancel"]
    screen = render_screen(state, width=100, height=24)
    assert handle_mouse(state, screen, "WHEEL_DOWN", 0, 0) is True
    assert state.dialog.selected == 1
    assert handle_mouse(state, screen, "WHEEL_UP", 0, 0) is True
    assert state.dialog.selected == 0


def test_mouse_click_on_welcome_screen_and_input_dialog() -> None:
    from droidtree.ui.menuconfig import WelcomeState, handle_mouse

    welcome = WelcomeState()
    screen = render_screen(welcome, width=100, height=24)
    new_row = next(
        row for row, index in screen.entry_rows.items() if welcome.entries()[index].key == "new"
    )
    assert handle_mouse(welcome, screen, "CLICK", 5, new_row) is True
    assert welcome.dialog is not None and welcome.dialog.kind == "input"

    input_screen = render_screen(welcome, width=100, height=24)
    cancel_span = next(span for span in input_screen.option_spans if span[3] == 1)
    assert handle_mouse(welcome, input_screen, "CLICK", cancel_span[1], cancel_span[0]) is True
    assert welcome.dialog is None
    assert not welcome.exit_requested

    # Open again, type, and click OK.
    screen = render_screen(welcome, width=100, height=24)
    handle_mouse(welcome, screen, "CLICK", 5, new_row)
    for char in "garnet":
        welcome.handle_key(f"CHAR:{char}")
    input_screen = render_screen(welcome, width=100, height=24)
    ok_span = next(span for span in input_screen.option_spans if span[3] == 0)
    assert handle_mouse(welcome, input_screen, "CLICK", ok_span[1], ok_span[0]) is True
    assert welcome.exit_requested is True
    assert welcome.chosen == ("garnet", None)


def test_welcome_input_dialog_keyboard_can_select_cancel() -> None:
    from droidtree.ui.menuconfig import WelcomeState

    welcome = WelcomeState()
    enter_entry(welcome, "new")
    assert welcome.dialog is not None and welcome.dialog.selected == 0
    welcome.handle_key("RIGHT")
    assert welcome.dialog.selected == 1
    welcome.handle_key("ENTER")
    assert welcome.dialog is None
    assert welcome.chosen is None
    assert not welcome.exit_requested


def test_map_mouse_tokens() -> None:
    import curses

    from droidtree.ui.curses_app import map_mouse

    assert map_mouse(curses.BUTTON1_CLICKED, 4, 5) == ("CLICK", 4, 5)
    assert map_mouse(curses.BUTTON4_PRESSED, 1, 2) == ("WHEEL_UP", 1, 2)
    button5 = getattr(curses, "BUTTON5_PRESSED", 0)
    if button5:
        assert map_mouse(button5, 3, 4) == ("WHEEL_DOWN", 3, 4)
    assert map_mouse(0, 0, 0) is None


# ---------------------------------------------------- dependency & tree fixes


def test_config_from_plan_includes_unresolved_and_merges_missing() -> None:
    from droidtree.core.device_config import merge_config_with_plan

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
    report = DependencyReport(
        repository=plan.device_tree,
        branch="lineage-24.0",
        dependencies=[
            Dependency(
                kind=DependencyKind.KERNEL,
                target_path="kernel/xiaomi/sm7435",
                repository="LineageOS/android_kernel_xiaomi_sm7435",
                matched_repository=make_repo("LineageOS/android_kernel_xiaomi_sm7435"),
                status=MatchStatus.VERIFIED,
            ),
            Dependency(
                kind=DependencyKind.HARDWARE,
                target_path="hardware/nothing/dolby",
                suggested_repository="crdroidandroid/android_hardware_nothing_dolby",
                status=MatchStatus.UNRESOLVED,
            ),
        ],
    )
    config = config_from_plan(plan, report)
    assert [project.path for project in config.projects] == [
        "kernel/xiaomi/sm7435",
        "hardware/nothing/dolby",
    ]
    unresolved = config.projects[1]
    assert unresolved.enabled is False
    assert unresolved.branch == ""
    assert unresolved.branch_source == "unresolved"
    assert unresolved.repository == "crdroidandroid/android_hardware_nothing_dolby"

    # An existing config with zero projects is repaired from the fresh plan.
    stale = DeviceConfig(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[],
    )
    repaired = merge_config_with_plan(stale, config)
    assert [project.path for project in repaired.projects] == [
        "kernel/xiaomi/sm7435",
        "hardware/nothing/dolby",
    ]

    # Explicit user choices are preserved when merging.
    custom = DeviceConfig(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ConfigProject(
                path="kernel/xiaomi/sm7435",
                repository="someone/android_kernel_xiaomi_sm7435",
                branch="lineage-23.0",
                kind=DependencyKind.KERNEL,
                enabled=False,
            )
        ],
    )
    merged = merge_config_with_plan(custom, config)
    assert len(merged.projects) == 2
    assert merged.projects[0].repository == "someone/android_kernel_xiaomi_sm7435"
    assert merged.projects[0].branch == "lineage-23.0"
    assert merged.projects[0].enabled is False
    assert merged.projects[1].path == "hardware/nothing/dolby"

    # A different device tree is not merged with the other tree's projects.
    other = stale.model_copy(update={"device_tree": "someone/android_device_xiaomi_garnet"})
    assert merge_config_with_plan(other, config).projects == []


def test_dependency_groups_are_separated_by_kind() -> None:
    config = DeviceConfig(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ConfigProject(
                path="kernel/xiaomi/sm7435",
                repository="LineageOS/android_kernel_xiaomi_sm7435",
                branch="lineage-24.0",
                kind=DependencyKind.KERNEL,
            ),
            ConfigProject(
                path="device/xiaomi/garnet-common",
                repository="LineageOS/android_device_xiaomi_garnet-common",
                branch="lineage-24.0",
                kind=DependencyKind.DEVICE,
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
            ),
        ],
    )
    state, _, _ = make_state(config=config)
    labels = [entry.label for entry in state.entries()]
    assert "Kernel dependencies (1)  --->" in labels
    assert "Device tree dependencies (1)  --->" in labels
    assert "Vendor dependencies (1)  --->" in labels
    assert "Hardware dependencies (1)  --->" in labels
    assert not any(label.startswith("Other dependencies") for label in labels)
    enter_entry(state, "group:device")
    assert [p.path for p in state._group_projects("device")] == [
        "device/xiaomi/garnet-common"
    ]


def test_unresolved_dependency_branch_prompt_from_report() -> None:
    config = DeviceConfig(
        codename="garnet",
        device_tree="LineageOS/android_device_xiaomi_garnet",
        device_tree_branch="lineage-24.0",
        projects=[
            ConfigProject(
                path="hardware/nothing/dolby",
                repository="crdroidandroid/android_hardware_nothing_dolby",
                branch="",
                kind=DependencyKind.HARDWARE,
                enabled=False,
                branch_source="unresolved",
            )
        ],
    )
    state, _, _ = make_state(
        config=config,
        dependency_rows=[
            "[Hardware] [Unresolved] hardware/nothing/dolby → "
            "crdroidandroid/android_hardware_nothing_dolby"
        ],
        dependency_targets=["hardware/nothing/dolby"],
    )
    enter_entry(state, "dependency_report")
    entry = state.entries()[0]
    assert entry.selectable is True
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    assert state.view_stack[-1].context == "hardware/nothing/dolby"
    assert any("(choose branch)" in entry.label for entry in state.entries())

    # Enabling a project without a branch asks for a branch first.
    state.view_stack[-1].index = 0
    state.handle_key("SPACE")
    assert state.view_stack[-1].name is ViewName.BRANCH_LIST
    assert state.to_config().projects[0].enabled is False
    state.handle_key("ENTER")  # first loaded branch (lineage-24.0)
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    project = state.to_config().projects[0]
    assert project.enabled is True
    assert project.branch == "lineage-24.0"
    assert project.branch_source == "override"


def test_device_tree_change_reloads_dependency_projects() -> None:
    from droidtree.ui.menuconfig import TreeContext

    holder: dict[str, object] = {}
    calls: list[tuple[str, str | None, str | None]] = []

    def tree_loader(repo_name: str, branch: str | None) -> TreeContext:
        calls.append((repo_name, branch, holder["state"].loading_message))
        return TreeContext(
            projects=[
                ConfigProject(
                    path="kernel/new/foo",
                    repository="someone/android_kernel_new_foo",
                    branch=branch or "main",
                    kind=DependencyKind.KERNEL,
                )
            ],
            project_candidates={
                "kernel/new/foo": [
                    RepositoryCandidate(
                        full_name="someone/android_kernel_new_foo",
                        default_branch=branch or "main",
                    )
                ]
            },
            dependency_rows=["[Kernel] [Verified] kernel/new/foo → someone/android_kernel_new_foo"],
            dependency_targets=["kernel/new/foo"],
        )

    state, _, _ = make_state(tree_context_loader=tree_loader)
    holder["state"] = state
    enter_entry(state, "device_tree")
    state.handle_key("DOWN")
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE_BRANCH_LIST
    state.handle_key("DOWN")  # lineage-24.0 (main is inserted as current value first)
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.ROOT
    assert calls and calls[0][0] == "someone/android_device_xiaomi_garnet"
    assert calls[0][1] == "lineage-24.0"
    assert calls[0][2] and "Loading dependencies" in calls[0][2]
    config = state.to_config()
    assert config.device_tree == "someone/android_device_xiaomi_garnet"
    assert config.device_tree_branch == "lineage-24.0"
    assert [project.path for project in config.projects] == ["kernel/new/foo"]
    assert state.dependency_rows == [
        "[Kernel] [Verified] kernel/new/foo → someone/android_kernel_new_foo"
    ]
    assert state.loading_message is None
    assert "reloaded" in state.status_message


def test_device_tree_branch_change_reloads_current_tree() -> None:
    from droidtree.ui.menuconfig import TreeContext

    calls: list[tuple[str, str | None]] = []

    def tree_loader(repo_name: str, branch: str | None) -> TreeContext:
        calls.append((repo_name, branch))
        return TreeContext(
            projects=[
                ConfigProject(
                    path="kernel/xiaomi/sm7435",
                    repository="LineageOS/android_kernel_xiaomi_sm7435",
                    branch=branch or "lineage-24.0",
                    kind=DependencyKind.KERNEL,
                )
            ],
            dependency_rows=["row"],
            dependency_targets=["kernel/xiaomi/sm7435"],
        )

    state, _, _ = make_state(tree_context_loader=tree_loader)
    enter_entry(state, "device_tree")
    state.view_stack[-1].index = len(state.entries()) - 1  # Branch entry
    state.handle_key("ENTER")
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE_BRANCH_LIST
    state.handle_key("DOWN")  # lineage-23.0
    state.handle_key("ENTER")
    assert calls == [("LineageOS/android_device_xiaomi_garnet", "lineage-23.0")]
    assert state.device_tree_branch == "lineage-23.0"
    assert state.view_stack[-1].name is ViewName.DEVICE_TREE
    assert [p.path for p in state.to_config().projects] == ["kernel/xiaomi/sm7435"]


def test_repository_selection_branch_lookup_failure_shows_dialog() -> None:
    def loader(repo_name):
        if "someone/" in repo_name:
            raise RuntimeError("repository not found")
        return [BranchChoice(name="lineage-24.0", label="")]

    state, _, _ = make_state(branch_loader=loader)
    enter_entry(state, "group:kernel")
    state.handle_key("ENTER")
    state.handle_key("DOWN")
    state.handle_key("DOWN")
    state.handle_key("ENTER")  # Repository entry
    assert state.view_stack[-1].name is ViewName.REPO_LIST
    state.handle_key("DOWN")
    state.handle_key("ENTER")  # someone/kernel...
    assert state.view_stack[-1].name is ViewName.PROJECT_DETAIL
    assert state.dialog is not None and state.dialog.title == "Branch lookup failed"
    assert state.to_config().projects[0].repository == "someone/kernel_xiaomi_sm7435"


def test_manifest_overwrite_asks_confirmation_yes_no() -> None:
    from droidtree.ui.menuconfig import ManifestOverwriteRequired, handle_mouse

    calls: list[str] = []

    def manifest_cb(config):
        calls.append("normal")
        raise ManifestOverwriteRequired(
            "Existing manifest differs: /tmp/garnet_local_manifest.xml\n"
            "Overwrite it with the newly generated manifest?"
        )

    def overwrite_cb(config):
        calls.append("overwrite")
        return "Local manifest overwritten: /tmp/garnet_local_manifest.xml\nProjects: 2"

    state, _, _ = make_state(
        manifest_callback=manifest_cb,
        manifest_overwrite_callback=overwrite_cb,
    )
    enter_entry(state, "generate")
    assert state.dialog is not None
    assert state.dialog.title == "Overwrite local manifest?"
    assert state.dialog.kind == "manifest_overwrite"
    assert state.dialog.options == ["Yes", "No"]
    assert "Existing manifest differs" in state.dialog.lines[0]
    assert calls == ["normal"]

    # Choosing No preserves the existing manifest and makes no overwrite call.
    state.handle_key("RIGHT")
    assert state.dialog.selected == 1
    state.handle_key("ENTER")
    assert state.dialog is None
    assert state.status_message == "Existing local manifest preserved."
    assert calls == ["normal"]  # No did not retry generation

    # Choosing Yes overwrites and shows the normal manifest result dialog.
    state.handle_key("ENTER")  # generate again
    assert state.dialog is not None and state.dialog.kind == "manifest_overwrite"
    state.handle_key("ENTER")  # default option Yes
    assert calls == ["normal", "normal", "overwrite"]
    assert state.dialog is not None and state.dialog.title == "Local manifest"
    assert any("overwritten" in line for line in state.dialog.lines)

    # Mouse click on Yes works the same way.
    state.handle_key("ENTER")  # close result dialog
    state.handle_key("ENTER")  # generate -> overwrite prompt
    screen = render_screen(state, width=100, height=24)
    yes_span = next(span for span in screen.option_spans if span[3] == 0)
    assert handle_mouse(state, screen, "CLICK", yes_span[1], yes_span[0]) is True
    assert calls[-1] == "overwrite"
    assert state.dialog is not None and state.dialog.title == "Local manifest"
