"""Pure menuconfig-style state machine and text renderer.

The interactive logic is kept independent from curses so navigation, toggles,
branch/repository selection, saving and dialogs can be unit tested as plain
Python using key tokens (``UP``, ``DOWN``, ``ENTER``, ``SPACE``, ``ESC`` …).
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from droidtree.core.discovery import normalize_codename
from droidtree.models.dependency import DependencyKind
from droidtree.models.menuconfig import (
    BranchChoice,
    ConfigProject,
    DeviceConfig,
    RepositoryCandidate,
)


class ViewName(str, Enum):
    ROOT = "root"
    DEVICE_TREE = "device_tree"
    PROJECT_LIST = "project_list"
    PROJECT_DETAIL = "project_detail"
    BRANCH_LIST = "branch_list"
    DEVICE_TREE_BRANCH_LIST = "device_tree_branch_list"
    REPO_LIST = "repo_list"
    DEPENDENCIES = "dependencies"


@dataclass
class ViewState:
    name: ViewName
    context: str | None = None
    index: int = 0


@dataclass
class Entry:
    key: str
    label: str
    help: str = ""
    selectable: bool = True


@dataclass
class EditableProject:
    path: str
    repository: str
    branch: str
    kind: DependencyKind
    enabled: bool = True
    branch_source: str = "default"
    candidates: list[RepositoryCandidate] = field(default_factory=list)
    branches: list[BranchChoice] | None = None


@dataclass
class TreeContext:
    """Dependency data reloaded after changing the device tree or its branch."""

    projects: list[ConfigProject] = field(default_factory=list)
    project_candidates: dict[str, list[RepositoryCandidate]] = field(default_factory=dict)
    dependency_rows: list[str] = field(default_factory=list)
    dependency_targets: list[str | None] = field(default_factory=list)


class ManifestOverwriteRequired(Exception):
    """Raised by the manifest callback when an existing manifest differs."""


@dataclass
class Dialog:
    title: str
    lines: list[str]
    options: list[str] = field(default_factory=lambda: ["OK"])
    selected: int = 0
    kind: str = "message"  # "message" | "exit_save"


@dataclass
class RenderedScreen:
    lines: list[str]
    highlight: int | None = None
    # Screen row -> index into state.entries() for clickable menu rows.
    entry_rows: dict[int, int] = field(default_factory=dict)
    # (screen row, start_col, end_col_exclusive, option_index) for dialog buttons.
    option_spans: list[tuple[int, int, int, int]] = field(default_factory=list)


ProjectGroups = tuple[tuple[str, str, tuple[DependencyKind, ...]], ...]
GROUPS: ProjectGroups = (
    ("kernel", "Kernel dependencies", (DependencyKind.KERNEL,)),
    ("device", "Device tree dependencies", (DependencyKind.DEVICE,)),
    ("vendor", "Vendor dependencies", (DependencyKind.VENDOR,)),
    ("hardware", "Hardware dependencies", (DependencyKind.HARDWARE,)),
    (
        "other",
        "Other dependencies",
        (DependencyKind.UNKNOWN, DependencyKind.PLATFORM),
    ),
)

LEGEND = " ↑↓/jk Move   Enter Open/Select   Space Toggle   Esc/← Back   ? Help   s Save   q Quit"

SPINNER_FRAMES = ("|", "/", "-", "\\")


class MenuConfigState:
    """State machine for the menuconfig interface."""

    def __init__(
        self,
        *,
        codename: str,
        config: DeviceConfig,
        device_label: str = "",
        config_path: str = "",
        device_tree_candidates: list[RepositoryCandidate] | None = None,
        project_candidates: dict[str, list[RepositoryCandidate]] | None = None,
        dependency_rows: list[str] | None = None,
        dependency_targets: list[str | None] | None = None,
        branch_loader: Callable[[str], list[BranchChoice]] | None = None,
        save_callback: Callable[[DeviceConfig], str] | None = None,
        manifest_callback: Callable[[DeviceConfig], str] | None = None,
        manifest_overwrite_callback: Callable[[DeviceConfig], str] | None = None,
        tree_context_loader: Callable[[str, str | None], TreeContext] | None = None,
    ) -> None:
        self.codename = codename
        self.device_label = device_label
        self.config_path = config_path
        self._saved_config = config.model_copy(deep=True)
        self.device_tree = config.device_tree
        self.device_tree_branch = config.device_tree_branch
        self.device_tree_branches: list[BranchChoice] | None = None
        self.device_tree_branches_repo: str | None = None
        self.pending_device_tree: RepositoryCandidate | None = None
        self.loading_message: str | None = None
        self.project_candidates = {
            key.lower(): list(value) for key, value in (project_candidates or {}).items()
        }
        self.projects: list[EditableProject] = self._editable_projects(config.projects)

        self.device_tree_candidates = list(device_tree_candidates or [])
        if self.device_tree and not any(
            candidate.full_name.lower() == self.device_tree.lower()
            for candidate in self.device_tree_candidates
        ):
            self.device_tree_candidates.insert(
                0,
                RepositoryCandidate(
                    full_name=self.device_tree,
                    default_branch=self.device_tree_branch,
                    detail="configured",
                ),
            )
        self.dependency_rows = list(dependency_rows or [])
        self.dependency_targets = list(dependency_targets or [])
        self.branch_loader = branch_loader or (lambda _repo: [])
        self.save_callback = save_callback or (lambda _cfg: "Configuration saved.")
        self.manifest_callback = manifest_callback or (
            lambda _cfg: "Local manifest generation is not configured."
        )
        self.manifest_overwrite_callback = manifest_overwrite_callback
        self.tree_context_loader = tree_context_loader

        self.view_stack: list[ViewState] = [ViewState(ViewName.ROOT)]
        self.dialog: Dialog | None = None
        self.status_message = ""
        self.exit_requested = False
        self.intro_lines: list[str] = []

    # ---------------------------------------------------------------- deriving

    def _editable_projects(self, config_projects) -> list[EditableProject]:
        projects: list[EditableProject] = []
        for project in config_projects:
            candidates = list(self.project_candidates.get(project.path.lower(), []))
            if project.repository and not any(
                candidate.full_name.lower() == project.repository.lower()
                for candidate in candidates
            ):
                candidates.insert(
                    0,
                    RepositoryCandidate(
                        full_name=project.repository, detail="configured"
                    ),
                )
            projects.append(
                EditableProject(
                    path=project.path,
                    repository=project.repository,
                    branch=project.branch,
                    kind=project.kind,
                    enabled=project.enabled,
                    branch_source=project.branch_source,
                    candidates=candidates,
                    branches=None,
                )
            )
        return projects

    def _project_for_target(self, target: str | None) -> EditableProject | None:
        if not target:
            return None
        project = self._project(target)
        if project is not None:
            return project
        lower = target.lower()
        return next(
            (item for item in self.projects if item.repository.lower() == lower),
            None,
        )

    def _apply_tree_context(
        self, repo_name: str, branch: str | None, context: TreeContext
    ) -> None:
        self.device_tree = repo_name
        self.device_tree_branch = branch
        self.project_candidates = {
            key.lower(): list(value)
            for key, value in context.project_candidates.items()
        }
        self.dependency_rows = list(context.dependency_rows)
        self.dependency_targets = list(context.dependency_targets)
        self.projects = self._editable_projects(context.projects)

    def _apply_device_tree_selection(self, repo_name: str, branch: str | None) -> bool:
        changed_repo = repo_name.lower() != self.device_tree.lower()
        changed_branch = branch != self.device_tree_branch
        if not changed_repo and not changed_branch:
            self.status_message = "Device tree unchanged."
            return True
        if self.tree_context_loader is not None:
            self.loading_message = (
                f"Loading dependencies for {repo_name} ({branch or 'default'})…"
            )
            try:
                context = self.tree_context_loader(repo_name, branch)
            except Exception as exc:  # noqa: BLE001 - shown in a dialog
                self.dialog = Dialog(
                    "Device tree reload failed",
                    [str(exc)],
                    options=["OK"],
                    kind="message",
                )
                return False
            finally:
                self.loading_message = None
            self._apply_tree_context(repo_name, branch, context)
            self.status_message = (
                f"Selected {repo_name} @ {branch or 'unknown'}; dependency projects reloaded."
            )
            return True
        if changed_repo:
            self.projects = []
        self.device_tree = repo_name
        self.device_tree_branch = branch
        self.status_message = (
            f"Device tree changed to {repo_name} @ {branch or 'unknown'}; dependency slots "
            "were reset. Reopen menuconfig to configure the new dependencies."
            if changed_repo
            else f"Selected branch '{branch}' for {repo_name}."
        )
        return True

    def to_config(self) -> DeviceConfig:
        return DeviceConfig(
            schema_version=1,
            codename=self.codename,
            device_tree=self.device_tree,
            device_tree_branch=self.device_tree_branch,
            projects=[
                ConfigProject(
                    path=project.path,
                    repository=project.repository,
                    branch=project.branch,
                    kind=project.kind,
                    enabled=project.enabled,
                    branch_source=project.branch_source,
                )
                for project in self.projects
            ],
        )

    @property
    def dirty(self) -> bool:
        return self.to_config() != self._saved_config

    def _project(self, path: str | None) -> EditableProject | None:
        if path is None:
            return None
        return next((p for p in self.projects if p.path == path), None)

    def _group_projects(self, group_key: str) -> list[EditableProject]:
        kinds = next(
            (group[2] for group in GROUPS if group[0] == group_key), ()
        )
        return [project for project in self.projects if project.kind in kinds]

    def breadcrumb(self) -> str:
        view = self.view_stack[-1]
        parts = ["Main Menu"]
        if view.name is ViewName.DEVICE_TREE:
            parts.append("Device Tree")
        elif view.name is ViewName.PROJECT_LIST:
            label = next((g[1] for g in GROUPS if g[0] == view.context), "Projects")
            parts.append(label)
        elif view.name is ViewName.PROJECT_DETAIL:
            parts.append(f"Project {view.context}")
        elif view.name is ViewName.BRANCH_LIST:
            parts.append("Branch Selection")
        elif view.name is ViewName.DEVICE_TREE_BRANCH_LIST:
            parts.append("Device Tree Branch Selection")
        elif view.name is ViewName.REPO_LIST:
            parts.append("Repository Selection")
        elif view.name is ViewName.DEPENDENCIES:
            parts.append("Dependency Report")
        return " › ".join(parts)

    # ----------------------------------------------------------------- entries

    def entries(self) -> list[Entry]:
        view = self.view_stack[-1]
        if view.name is ViewName.ROOT:
            entries = [
                Entry(
                    "device_tree",
                    f"Device tree: {self.device_tree}  (branch: {self.device_tree_branch or 'unknown'})  --->",
                    help=(
                        "Select the device tree repository. Changing it resets dependency "
                        "slots for the new tree."
                    ),
                )
            ]
            for group_key, group_label, _kinds in GROUPS:
                count = len(self._group_projects(group_key))
                if count:
                    entries.append(
                        Entry(
                            f"group:{group_key}",
                            f"{group_label} ({count})  --->",
                            help=f"Configure repositories and branches for {group_label.lower()}.",
                        )
                    )
            entries.extend(
                [
                    Entry(
                        "dependency_report",
                        f"Dependency report ({len(self.dependency_rows)} rows)  --->",
                        help="Read-only view of detected dependencies and verification statuses.",
                    ),
                    Entry(
                        "save",
                        "Save configuration",
                        help=(
                            f"Write the configuration file to {self.config_path}."
                            if self.config_path
                            else "Write the configuration file."
                        ),
                    ),
                    Entry(
                        "generate",
                        "Save & generate local manifest",
                        help="Save the configuration and write/update the local manifest XML.",
                    ),
                    Entry(
                        "exit",
                        "Exit",
                        help="Close the configuration editor (prompts to save if modified).",
                    ),
                ]
            )
            return entries

        if view.name is ViewName.DEVICE_TREE:
            entries = []
            for candidate in self.device_tree_candidates:
                marker = "(*)" if candidate.full_name == self.device_tree else "( )"
                label = f"{marker} {candidate.full_name}"
                if candidate.detail:
                    label += f"  [{candidate.detail}]"
                if candidate.default_branch:
                    label += f"  (default: {candidate.default_branch})"
                entries.append(
                    Entry(candidate.full_name, label, help="Select this device tree repository.")
                )
            entries.append(
                Entry(
                    "device_tree_branch",
                    f"Branch: {self.device_tree_branch or 'unknown'}  --->",
                    help=(
                        f"Choose a branch for {self.device_tree} "
                        "(branches are loaded when this entry is opened)."
                    ),
                )
            )
            return entries

        if view.name is ViewName.DEVICE_TREE_BRANCH_LIST:
            if not self.device_tree_branches:
                return []
            target_repo = view.context or self.device_tree
            marker_branch = self.device_tree_branch
            if (
                self.pending_device_tree is not None
                and self.pending_device_tree.full_name.lower() == target_repo.lower()
            ):
                marker_branch = self.pending_device_tree.default_branch
            entries = []
            for branch in self.device_tree_branches:
                marker = "(*)" if branch.name == marker_branch else "( )"
                suffix = f"  {branch.label}" if branch.label else ""
                entries.append(
                    Entry(
                        branch.name,
                        f"{marker} {branch.name}{suffix}",
                        help=f"Select branch '{branch.name}' for {target_repo}.",
                    )
                )
            return entries

        if view.name is ViewName.PROJECT_LIST:
            entries = []
            for project in self._group_projects(view.context or "other"):
                check = "[x]" if project.enabled else "[ ]"
                entries.append(
                    Entry(
                        project.path,
                        f"{check} {project.path} -> {project.repository}  "
                        f"(branch: {project.branch or 'unset'})  --->",
                        help=(
                            "Enter: configure repository/branch. Space: include or exclude "
                            "this project."
                        ),
                    )
                )
            return entries

        if view.name is ViewName.PROJECT_DETAIL:
            project = self._project(view.context)
            if project is None:
                return []
            check = "[*]" if project.enabled else "[ ]"
            return [
                Entry(
                    "enabled",
                    f"{check} Include this project",
                    help="Space/Enter toggles whether this project is written to the manifest.",
                ),
                Entry(
                    "branch",
                    f"Branch: {project.branch or '(choose branch)'}  --->",
                    help=f"Choose the branch for {project.repository} (loaded when opened).",
                ),
                Entry(
                    "repository",
                    f"Repository: {project.repository}  --->",
                    help="Choose an alternative repository for this destination path.",
                ),
            ]

        if view.name is ViewName.BRANCH_LIST:
            project = self._project(view.context)
            if project is None or not project.branches:
                return []
            entries = []
            for branch in project.branches:
                marker = "(*)" if branch.name == project.branch else "( )"
                suffix = f"  {branch.label}" if branch.label else ""
                entries.append(
                    Entry(
                        branch.name,
                        f"{marker} {branch.name}{suffix}",
                        help=f"Select branch '{branch.name}' for {project.repository}.",
                    )
                )
            return entries

        if view.name is ViewName.REPO_LIST:
            project = self._project(view.context)
            if project is None:
                return []
            entries = []
            for candidate in project.candidates:
                marker = "(*)" if candidate.full_name.lower() == project.repository.lower() else "( )"
                label = f"{marker} {candidate.full_name}"
                if candidate.detail:
                    label += f"  [{candidate.detail}]"
                if candidate.default_branch:
                    label += f"  (default: {candidate.default_branch})"
                entries.append(
                    Entry(
                        candidate.full_name,
                        label,
                        help=f"Use repository '{candidate.full_name}' for path '{project.path}'.",
                    )
                )
            return entries

        # DEPENDENCIES: rows link to editable projects where possible
        if not self.dependency_rows:
            return [
                Entry(
                    "row:none",
                    "No dependencies detected.",
                    help="Press Esc or Enter to go back.",
                    selectable=False,
                )
            ]
        entries = []
        for index, row in enumerate(self.dependency_rows):
            target = (
                self.dependency_targets[index]
                if index < len(self.dependency_targets)
                else None
            )
            project = self._project_for_target(target)
            if project is not None:
                help_text = (
                    f"Enter: configure repository and branch for '{project.path}' "
                    f"({project.repository})."
                )
            else:
                help_text = (
                    "No editable project for this dependency; choose a repository "
                    "manually with --project or from a group above."
                )
            entries.append(
                Entry(
                    f"dep:{index}",
                    row,
                    help=help_text,
                    selectable=project is not None,
                )
            )
        return entries

    def current_index(self) -> int:
        entries = self.entries()
        if not entries:
            return 0
        view = self.view_stack[-1]
        view.index = max(0, min(view.index, len(entries) - 1))
        return view.index

    def current_entry(self) -> Entry | None:
        entries = self.entries()
        if not entries:
            return None
        return entries[self.current_index()]

    def current_help(self) -> str:
        if self.dialog is not None:
            return "Use ←/→ (or ↑/↓) to choose an option, Enter to confirm, Esc to cancel."
        entry = self.current_entry()
        if entry is not None and entry.help:
            return entry.help
        return self.legend()

    def legend(self) -> str:
        return LEGEND

    # ------------------------------------------------------------------- input

    def handle_key(self, key: str) -> None:
        if self.exit_requested:
            return
        if self.dialog is not None:
            self._handle_dialog_key(key)
            return

        self.status_message = ""
        if key in ("HELP", "?", "h"):
            self._open_help()
            return
        if key in ("SAVE", "s"):
            self._save_config(show_dialog=True)
            return
        if key in ("QUIT", "q"):
            self._request_exit()
            return

        entries = self.entries()
        view = self.view_stack[-1]
        if key in ("UP", "k"):
            if entries:
                view.index = max(0, min(view.index, len(entries) - 1) - 1)
            return
        if key in ("DOWN", "j"):
            if entries:
                view.index = min(len(entries) - 1, max(0, view.index) + 1)
            return
        if key in ("ESC", "LEFT", "BACKSPACE"):
            if len(self.view_stack) > 1:
                if view.name is ViewName.DEVICE_TREE_BRANCH_LIST:
                    self.pending_device_tree = None
                self.view_stack.pop()
            else:
                self._request_exit()
            return
        if key == "SPACE":
            self._handle_space(entries)
            return
        if key in ("ENTER", "RIGHT"):
            self._handle_enter(entries)

    def _toggle_project_enabled(self, project: EditableProject) -> None:
        if project.enabled:
            project.enabled = False
            self.status_message = f"Disabled project '{project.path}'."
            return
        if not project.branch:
            self.status_message = (
                f"Choose a branch for {project.repository} to include '{project.path}'."
            )
            if self._load_branches(project):
                current = next(
                    (
                        i
                        for i, branch in enumerate(project.branches or [])
                        if branch.name == project.branch
                    ),
                    0,
                )
                self.view_stack.append(
                    ViewState(ViewName.BRANCH_LIST, context=project.path, index=current)
                )
            return
        project.enabled = True
        self.status_message = f"Enabled project '{project.path}'."

    def _handle_space(self, entries: list[Entry]) -> None:
        view = self.view_stack[-1]
        if not entries:
            return
        index = self.current_index()
        if view.name is ViewName.PROJECT_LIST:
            project = self._group_projects(view.context or "other")[index]
            self._toggle_project_enabled(project)
        elif view.name is ViewName.PROJECT_DETAIL:
            entry = entries[index]
            if entry.key == "enabled":
                project = self._project(view.context)
                if project is not None:
                    self._toggle_project_enabled(project)

    def _handle_enter(self, entries: list[Entry]) -> None:
        view = self.view_stack[-1]
        if not entries:
            return
        index = self.current_index()

        if view.name is ViewName.ROOT:
            key = entries[index].key
            if key == "device_tree":
                current = next(
                    (
                        i
                        for i, candidate in enumerate(self.device_tree_candidates)
                        if candidate.full_name.lower() == self.device_tree.lower()
                    ),
                    0,
                )
                self.view_stack.append(ViewState(ViewName.DEVICE_TREE, index=current))
            elif key.startswith("group:"):
                self.view_stack.append(
                    ViewState(ViewName.PROJECT_LIST, context=key.split(":", 1)[1], index=0)
                )
            elif key == "dependency_report":
                self.view_stack.append(ViewState(ViewName.DEPENDENCIES, index=0))
            elif key == "save":
                self._save_config(show_dialog=True)
            elif key == "generate":
                self._generate_manifest()
            elif key == "exit":
                self._request_exit()
            return

        if view.name is ViewName.DEVICE_TREE:
            key = entries[index].key
            if key == "device_tree_branch":
                self.pending_device_tree = None
                if self._load_device_tree_branches(
                    self.device_tree, self.device_tree_branch
                ):
                    branches = self.device_tree_branches or []
                    current = next(
                        (
                            i
                            for i, branch in enumerate(branches)
                            if branch.name == self.device_tree_branch
                        ),
                        0,
                    )
                    self.view_stack.append(
                        ViewState(
                            ViewName.DEVICE_TREE_BRANCH_LIST,
                            context=self.device_tree,
                            index=current,
                        )
                    )
                return
            candidate = next(
                (
                    item
                    for item in self.device_tree_candidates
                    if item.full_name == key
                ),
                self.device_tree_candidates[min(index, len(self.device_tree_candidates) - 1)],
            )
            if candidate.full_name.lower() == self.device_tree.lower():
                self.pending_device_tree = None
                self.status_message = "Device tree unchanged."
                self.view_stack.pop()
                return
            # Ask which branch to use for the newly selected repository.
            self.pending_device_tree = candidate
            if self._load_device_tree_branches(
                candidate.full_name, candidate.default_branch
            ):
                branches = self.device_tree_branches or []
                current = next(
                    (
                        i
                        for i, branch in enumerate(branches)
                        if branch.name == candidate.default_branch
                    ),
                    0,
                )
                self.view_stack.append(
                    ViewState(
                        ViewName.DEVICE_TREE_BRANCH_LIST,
                        context=candidate.full_name,
                        index=current,
                    )
                )
            return

        if view.name is ViewName.PROJECT_LIST:
            project = self._group_projects(view.context or "other")[index]
            self.view_stack.append(
                ViewState(ViewName.PROJECT_DETAIL, context=project.path, index=0)
            )
            return

        if view.name is ViewName.PROJECT_DETAIL:
            project = self._project(view.context)
            if project is None:
                return
            key = entries[index].key
            if key == "enabled":
                self._toggle_project_enabled(project)
            elif key == "branch":
                if self._load_branches(project):
                    current = next(
                        (
                            i
                            for i, branch in enumerate(project.branches or [])
                            if branch.name == project.branch
                        ),
                        0,
                    )
                    self.view_stack.append(
                        ViewState(ViewName.BRANCH_LIST, context=project.path, index=current)
                    )
            elif key == "repository":
                current = next(
                    (
                        i
                        for i, candidate in enumerate(project.candidates)
                        if candidate.full_name.lower() == project.repository.lower()
                    ),
                    0,
                )
                self.view_stack.append(
                    ViewState(ViewName.REPO_LIST, context=project.path, index=current)
                )
            return

        if view.name is ViewName.BRANCH_LIST:
            project = self._project(view.context)
            if project is None or not project.branches:
                return
            choice = project.branches[index]
            was_unset = not project.branch
            project.branch = choice.name
            project.branch_source = "override"
            if was_unset and not project.enabled:
                project.enabled = True
                self.status_message = (
                    f"Selected branch '{choice.name}' for {project.repository}; "
                    f"project '{project.path}' enabled."
                )
            else:
                self.status_message = (
                    f"Selected branch '{choice.name}' for {project.repository}."
                )
            self.view_stack.pop()
            return

        if view.name is ViewName.DEVICE_TREE_BRANCH_LIST:
            if not self.device_tree_branches:
                return
            choice = self.device_tree_branches[index]
            target_repo = view.context or self.device_tree
            changed_repo = target_repo.lower() != self.device_tree.lower()
            if self._apply_device_tree_selection(target_repo, choice.name):
                self.pending_device_tree = None
                self.device_tree_branches = None
                self.device_tree_branches_repo = None
                self.view_stack.pop()  # close branch list
                if changed_repo and self.view_stack[-1].name is ViewName.DEVICE_TREE:
                    self.view_stack.pop()  # return to root after switching tree
            return

        if view.name is ViewName.REPO_LIST:
            project = self._project(view.context)
            if project is None:
                return
            candidate = project.candidates[index]
            if candidate.full_name.lower() != project.repository.lower():
                project.repository = candidate.full_name
                project.branch = candidate.default_branch or ""
                project.branch_source = "default"
                project.branches = None
                self.status_message = (
                    f"Selected repository '{candidate.full_name}' for '{project.path}'"
                )
                self.view_stack.pop()  # back to project detail
                # Ask which branch to take from the new repository.
                if self._load_branches(project):
                    branches = project.branches or []
                    current = next(
                        (
                            i
                            for i, branch in enumerate(branches)
                            if branch.name == project.branch
                        ),
                        0,
                    )
                    self.view_stack.append(
                        ViewState(ViewName.BRANCH_LIST, context=project.path, index=current)
                    )
            else:
                self.status_message = "Repository unchanged."
                self.view_stack.pop()
            return

        if view.name is ViewName.DEPENDENCIES:
            key = entries[index].key
            if key.startswith("dep:"):
                dep_index = int(key.split(":", 1)[1])
                target = (
                    self.dependency_targets[dep_index]
                    if dep_index < len(self.dependency_targets)
                    else None
                )
                project = self._project_for_target(target)
                if project is not None:
                    self.view_stack.append(
                        ViewState(ViewName.PROJECT_DETAIL, context=project.path, index=0)
                    )
                    return
            self.view_stack.pop()

    def _fetch_branch_choices(
        self, repo_name: str, current_branch: str | None
    ) -> list[BranchChoice] | None:
        self.loading_message = f"Loading branches for {repo_name}…"
        try:
            choices = list(self.branch_loader(repo_name))
        except Exception as exc:  # noqa: BLE001 - shown to the user in a dialog
            self.dialog = Dialog(
                "Branch lookup failed", [str(exc)], options=["OK"], kind="message"
            )
            return None
        finally:
            self.loading_message = None
        if not choices:
            self.dialog = Dialog(
                "Branches",
                [f"No branches could be loaded for {repo_name}."],
                options=["OK"],
                kind="message",
            )
            return None
        if current_branch and not any(branch.name == current_branch for branch in choices):
            choices.insert(0, BranchChoice(name=current_branch, label="current value"))
        return choices

    def _load_branches(self, project: EditableProject) -> bool:
        if project.branches is not None:
            return True
        choices = self._fetch_branch_choices(project.repository, project.branch)
        if choices is None:
            return False
        project.branches = choices
        return True

    def _load_device_tree_branches(
        self, repo_name: str, current_branch: str | None
    ) -> bool:
        if (
            self.device_tree_branches is not None
            and self.device_tree_branches_repo == repo_name.lower()
        ):
            return True
        choices = self._fetch_branch_choices(repo_name, current_branch)
        if choices is None:
            return False
        self.device_tree_branches = choices
        self.device_tree_branches_repo = repo_name.lower()
        return True

    # ---------------------------------------------------------------- actions

    def _save_config(self, *, show_dialog: bool) -> bool:
        config = self.to_config()
        self.loading_message = "Saving configuration…"
        try:
            message = self.save_callback(config)
        except Exception as exc:  # noqa: BLE001 - shown in a dialog
            self.dialog = Dialog(
                "Save failed", [str(exc)], options=["OK"], kind="message"
            )
            return False
        finally:
            self.loading_message = None
        self._saved_config = config
        lines = message.splitlines() or ["Configuration saved."]
        self.status_message = lines[0]
        if show_dialog:
            self.dialog = Dialog(
                "Configuration saved", lines, options=["OK"], kind="message"
            )
        return True

    def _generate_manifest(self) -> None:
        if not self._save_config(show_dialog=False):
            return
        self._run_manifest(force=False)

    def _run_manifest(self, *, force: bool) -> None:
        self.loading_message = "Generating local manifest…"
        try:
            if force and self.manifest_overwrite_callback is not None:
                message = self.manifest_overwrite_callback(self.to_config())
            else:
                message = self.manifest_callback(self.to_config())
        except ManifestOverwriteRequired as exc:
            self.dialog = Dialog(
                "Overwrite local manifest?",
                [str(exc)],
                options=["Yes", "No"],
                selected=0,
                kind="manifest_overwrite",
            )
            return
        except Exception as exc:  # noqa: BLE001 - shown to a dialog
            self.dialog = Dialog(
                "Manifest generation failed", [str(exc)], options=["OK"], kind="message"
            )
            return
        finally:
            self.loading_message = None
        lines = message.splitlines() or ["Done."]
        self.status_message = lines[0]
        self.dialog = Dialog("Local manifest", lines, options=["OK"], kind="message")

    def _request_exit(self) -> None:
        if self.dirty:
            self.dialog = Dialog(
                "Exit",
                ["Save your configuration before exiting?"],
                options=["Yes", "No", "Cancel"],
                selected=0,
                kind="exit_save",
            )
        else:
            self.exit_requested = True

    def _open_help(self) -> None:
        entry = self.current_entry()
        lines = [entry.help] if entry is not None and entry.help else ["No help available."]
        lines.append("")
        lines.append(
            "Keys: ↑/↓ or j/k move, Enter open/select, Space toggle, Esc/← back, "
            "?/h help, s save, q quit."
        )
        lines.append(
            "Mouse: click an entry to open/activate it, click dialog buttons, "
            "and use the scroll wheel to move."
        )
        lines.append(
            "Dependency report rows open the matching project so you can pick its "
            "repository and branch; selecting a repository asks for a branch."
        )
        lines.append(
            "If a local manifest already exists and differs, generation asks "
            "whether to overwrite it instead of failing."
        )
        self.dialog = Dialog("Help", lines, options=["OK"], kind="message")

    def _handle_dialog_key(self, key: str) -> None:
        dialog = self.dialog
        if dialog is None:
            return
        if key in ("LEFT", "UP", "k"):
            dialog.selected = (dialog.selected - 1) % len(dialog.options)
            return
        if key in ("RIGHT", "DOWN", "j"):
            dialog.selected = (dialog.selected + 1) % len(dialog.options)
            return
        if key == "ESC":
            self.dialog = None
            return
        if key in ("ENTER", "SPACE"):
            choice = dialog.options[dialog.selected]
            kind = dialog.kind
            self.dialog = None
            if kind == "exit_save":
                if choice == "Yes":
                    if self._save_config(show_dialog=False):
                        self.exit_requested = True
                elif choice == "No":
                    self.exit_requested = True
            elif kind == "manifest_overwrite":
                if choice == "Yes":
                    self._run_manifest(force=True)
                else:
                    self.status_message = "Existing local manifest preserved."


@dataclass
class SavedConfig:
    """A saved configuration discoverable from the start screen."""

    codename: str
    device_tree: str
    branch: str | None = None
    path: str = ""


class WelcomeState:
    """Start/help screen shown when ``droidtree menuconfig`` has no codename.

    Implements the same small interface as :class:`MenuConfigState` so the
    renderer and curses loop work with both.
    """

    def __init__(self, saved_configs: list[SavedConfig] | None = None) -> None:
        self.saved_configs = list(saved_configs or [])
        self.codename = "setup"
        self.config_path = ""
        self.dirty = False
        self.dialog: Dialog | None = None
        self.status_message = ""
        self.exit_requested = False
        self.chosen: tuple[str, str | None] | None = None  # (codename, config_path)
        self._input_buffer = ""
        self.intro_lines = [
            "DroidTree menuconfig configures repositories and branches for a device codename.",
            "Pick a saved configuration below, or enter a new codename to discover repositories.",
        ]
        self.view_stack = [ViewState(ViewName.ROOT)]

    def breadcrumb(self) -> str:
        return "Start / Help"

    def legend(self) -> str:
        return LEGEND

    def current_index(self) -> int:
        entries = self.entries()
        if not entries:
            return 0
        view = self.view_stack[-1]
        view.index = max(0, min(view.index, len(entries) - 1))
        return view.index

    def entries(self) -> list[Entry]:
        entries: list[Entry] = []
        for index, saved in enumerate(self.saved_configs):
            branch = saved.branch or "unknown branch"
            entries.append(
                Entry(
                    f"saved:{index}",
                    f"{saved.codename}  —  {saved.device_tree} @ {branch}",
                    help=f"Open saved configuration {saved.path or saved.codename}.",
                )
            )
        entries.append(
            Entry(
                "new",
                "Enter a device codename…  --->",
                help="Type a codename (for example: garnet) to discover and configure repositories.",
            )
        )
        entries.append(
            Entry(
                "help",
                "Help  --->",
                help="Show usage instructions and key bindings.",
            )
        )
        entries.append(Entry("quit", "Quit", help="Leave menuconfig."))
        return entries

    def current_entry(self) -> Entry | None:
        entries = self.entries()
        if not entries:
            return None
        return entries[self.current_index()]

    def current_help(self) -> str:
        if self.dialog is not None:
            if self.dialog.kind == "input":
                return "Type letters, digits, '.', '_' or '-'; Enter confirms, Esc cancels."
            return "Press Enter (or Esc) to close this dialog."
        entry = self.current_entry()
        if entry is not None and entry.help:
            return entry.help
        return LEGEND

    def handle_key(self, key: str) -> None:
        if self.exit_requested:
            return
        if self.dialog is not None:
            self._handle_dialog_key(key)
            return
        self.status_message = ""
        entries = self.entries()
        view = self.view_stack[-1]
        if key in ("UP", "k"):
            if entries:
                view.index = max(0, min(view.index, len(entries) - 1) - 1)
            return
        if key in ("DOWN", "j"):
            if entries:
                view.index = min(len(entries) - 1, max(0, view.index) + 1)
            return
        if key in ("QUIT", "q", "ESC", "LEFT", "BACKSPACE"):
            self.exit_requested = True
            return
        if key in ("HELP", "?", "h"):
            self.dialog = Dialog(
                "Help",
                [
                    "menuconfig helps you build a per-device configuration file:",
                    "choose the device tree, include/exclude dependency repositories,",
                    "pick a branch and repository for each project, then save or",
                    "generate a local manifest.",
                    "",
                    "Inside the config screen: Space toggles [x], Enter opens a submenu,",
                    "Esc goes back, ? shows help, s saves, q quits.",
                    "",
                    "Mouse: click an entry to open/activate it, click dialog buttons,",
                    "and use the scroll wheel to move.",
                ],
                options=["OK"],
                kind="message",
            )
            return
        if key in ("ENTER", "RIGHT"):
            entry = entries[self.current_index()]
            if entry.key.startswith("saved:"):
                index = int(entry.key.split(":", 1)[1])
                saved = self.saved_configs[index]
                self.chosen = (saved.codename, saved.path or None)
                self.exit_requested = True
            elif entry.key == "new":
                self._input_buffer = ""
                self.dialog = Dialog(
                    "Device Codename",
                    self._input_lines(),
                    options=["OK", "Cancel"],
                    kind="input",
                )
            elif entry.key == "help":
                self.handle_key("HELP")
            elif entry.key == "quit":
                self.exit_requested = True

    def _input_lines(self) -> list[str]:
        return [
            "Enter the device codename (for example: garnet)",
            f"> {self._input_buffer}_",
        ]

    def _refresh_input_dialog(self) -> None:
        if self.dialog is not None and self.dialog.kind == "input":
            self.dialog.lines = self._input_lines()

    def _handle_dialog_key(self, key: str) -> None:
        dialog = self.dialog
        if dialog is None:
            return
        if key in ("LEFT", "UP"):
            dialog.selected = (dialog.selected - 1) % len(dialog.options)
            return
        if key in ("RIGHT", "DOWN"):
            dialog.selected = (dialog.selected + 1) % len(dialog.options)
            return
        if dialog.kind == "input":
            if key == "ESC":
                self.dialog = None
                return
            if key == "BACKSPACE":
                self._input_buffer = self._input_buffer[:-1]
                self._refresh_input_dialog()
                return
            if key == "ENTER":
                if dialog.options[dialog.selected].lower() == "cancel":
                    self.dialog = None
                    return
                try:
                    clean = normalize_codename(self._input_buffer)
                except ValueError as exc:
                    dialog.lines = [str(exc), f"> {self._input_buffer}_"]
                    return
                self.dialog = None
                self.chosen = (clean, None)
                self.exit_requested = True
                return
            if key.startswith("CHAR:"):
                char = key[5:]
                if char and char in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-":
                    self._input_buffer += char
                    self._refresh_input_dialog()
                return
            return
        if key in ("ESC", "ENTER", "SPACE"):
            self.dialog = None


# -------------------------------------------------------------------- renderer


def _fit(text: str, width: int) -> str:
    text = text.replace("\t", " ")
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


def _dialog_content(
    dialog: Dialog, width: int, rows: int
) -> tuple[list[str], int | None, list[tuple[int, int, int, int]]]:
    max_text = max([len(line) for line in dialog.lines] + [len(dialog.title) + 4, 20])
    box_width = max(24, min(width - 4, max_text + 6))
    inner_width = box_width - 2
    body: list[str] = []
    for line in dialog.lines:
        wrapped = textwrap.wrap(line, width=max(4, inner_width - 2)) or [""]
        body.extend(wrapped)
    option_parts: list[str] = []
    option_offsets: list[tuple[int, int, int]] = []
    cursor = 0
    for i, option in enumerate(dialog.options):
        if i:
            cursor += 1  # join separator space
        part = f"[ {option} ]" if i == dialog.selected else f"  {option}  "
        option_offsets.append((cursor, cursor + len(part), i))
        option_parts.append(part)
        cursor += len(part)
    options_line = " ".join(option_parts)
    max_body = max(1, rows - 4)
    if len(body) > max_body:
        body = body[: max_body - 1] + ["..."]

    def box_line(text: str, left: str, right: str) -> str:
        return left + text.center(inner_width)[:inner_width] + right

    box = [
        "┌" + f" {dialog.title} ".ljust(inner_width, "─") + "┐",
        "├" + "─" * inner_width + "┤",
    ]
    for line in body:
        box.append(box_line(line, "│", "│"))
    option_box_index = len(box)
    box.append(box_line(options_line, "│", "│"))
    box.append("└" + "─" * inner_width + "┘")

    left_pad = max(0, (width - box_width) // 2)
    top_pad = max(0, (rows - len(box)) // 2)
    content = [""] * top_pad + [" " * left_pad + line for line in box]
    content += [""] * max(0, rows - len(content))
    content = content[:rows]
    option_content_row = top_pad + option_box_index
    center_left = max(0, (inner_width - len(options_line)) // 2)
    spans: list[tuple[int, int, int, int]] = []
    if option_content_row < rows:
        screen_row = 2 + option_content_row
        for start, end, index in option_offsets:
            x_start = left_pad + 1 + center_left + start
            x_end = left_pad + 1 + center_left + end
            spans.append((screen_row, x_start, min(x_end, width), index))
    highlight = 2 + top_pad + option_box_index
    if highlight >= 2 + rows:
        highlight = None
    return [_fit(line, width) for line in content], highlight, spans


def render_screen(state: MenuConfigState | WelcomeState, width: int = 80, height: int = 24) -> RenderedScreen:
    """Render the current state into plain text lines for the terminal."""
    width = max(40, width)
    height = max(10, height)
    content_rows = height - 6
    lines: list[str] = []
    dirty_mark = " *" if state.dirty else ""
    title = (
        f" .config - DroidTree Configuration ({state.codename}){dirty_mark}"
        f"  —  {state.breadcrumb()}"
    )
    lines.append(_fit(title, width))
    lines.append("─" * width)

    highlight: int | None = None
    entry_rows: dict[int, int] = {}
    option_spans: list[tuple[int, int, int, int]] = []
    if state.dialog is not None:
        content, highlight, option_spans = _dialog_content(
            state.dialog, width, content_rows
        )
        lines.extend(content)
    else:
        entries = state.entries()
        selected = state.current_index()
        intro: list[str] = []
        for intro_text in getattr(state, "intro_lines", []):
            wrapped = textwrap.wrap(intro_text, width=max(10, width - 2)) or [""]
            intro.extend(" " + line for line in wrapped)
        if intro:
            intro.append("")
        if len(intro) >= content_rows:
            intro = intro[:content_rows]
        available_rows = content_rows - len(intro)
        content = list(intro)
        if available_rows > 0:
            if not entries:
                entry_lines = ["   (no entries)"]
            else:
                if len(entries) > available_rows:
                    start = max(
                        0,
                        min(selected - available_rows // 2, len(entries) - available_rows),
                    )
                else:
                    start = 0
                visible = entries[start : start + available_rows]
                entry_lines = []
                for offset, entry in enumerate(visible):
                    index = start + offset
                    cursor = " > " if index == selected else "   "
                    line = cursor + entry.label
                    if len(visible) < len(entries):
                        if offset == 0 and start > 0:
                            line += "  ▲"
                        if offset == len(visible) - 1 and start + available_rows < len(entries):
                            line += "  ▼"
                    entry_lines.append(_fit(line, width))
                    entry_rows[2 + len(intro) + offset] = index
                    if index == selected:
                        highlight = 2 + len(intro) + offset
            content.extend(entry_lines)
        content += [""] * max(0, content_rows - len(content))
        lines.extend(content[:content_rows])

    lines.append("─" * width)
    lines.append(_fit(" " + state.current_help(), width))
    lines.append(_fit(state.legend(), width))
    status = state.status_message or (
        f"Config: {state.config_path}" if state.config_path else ""
    )
    lines.append(_fit(" " + status, width))
    return RenderedScreen(
        lines=lines,
        highlight=highlight,
        entry_rows=entry_rows,
        option_spans=option_spans,
    )


def render_loading_screen(
    codename: str,
    message: str,
    frame: int = 0,
    width: int = 80,
    height: int = 24,
) -> RenderedScreen:
    """Render a full-screen loading box with an animated spinner."""
    width = max(40, width)
    height = max(10, height)
    content_rows = height - 6
    spinner = SPINNER_FRAMES[frame % len(SPINNER_FRAMES)]
    lines: list[str] = [
        _fit(f" .config - DroidTree Configuration ({codename})  —  Loading", width),
        "─" * width,
    ]
    max_text = max(len(message) + 6, 28)
    box_width = max(24, min(width - 4, max_text))
    inner_width = box_width - 2
    body = textwrap.wrap(f"{spinner} {message}", width=max(4, inner_width - 4)) or [""]
    max_body = max(1, content_rows - 4)
    if len(body) > max_body:
        body = body[:max_body]
    box = ["┌" + "─" * inner_width + "┐"]
    for body_line in body:
        box.append("│" + body_line.center(inner_width)[:inner_width] + "│")
    box.append("└" + "─" * inner_width + "┘")
    left_pad = max(0, (width - box_width) // 2)
    top_pad = max(0, (content_rows - len(box)) // 2)
    content = [""] * top_pad
    content.extend(" " * left_pad + line for line in box)
    content += [""] * max(0, content_rows - len(content))
    lines.extend(_fit(line, width) for line in content[:content_rows])
    lines.append("─" * width)
    lines.append(_fit(" Loading, please wait…", width))
    lines.append("")
    lines.append("")
    return RenderedScreen(lines=lines, highlight=None)


# ----------------------------------------------------------------------- mouse


def handle_mouse(
    state: MenuConfigState | WelcomeState,
    rendered: RenderedScreen,
    token: str,
    x: int,
    y: int,
) -> bool:
    """Handle a mouse event against the last rendered screen.

    ``token`` is ``"CLICK"``, ``"WHEEL_UP"`` or ``"WHEEL_DOWN"``. A click on a
    menu row selects and activates that entry; a click on a dialog button
    selects and confirms that button. Returns True when the event was handled.
    """
    if token in ("WHEEL_UP", "WHEEL_DOWN"):
        state.handle_key("UP" if token == "WHEEL_UP" else "DOWN")
        return True
    if token != "CLICK":
        return False
    dialog = getattr(state, "dialog", None)
    if dialog is not None:
        for row, start, end, option_index in rendered.option_spans:
            if row == y and start <= x < end:
                dialog.selected = option_index
                state.handle_key("ENTER")
                return True
        return False
    entry_index = rendered.entry_rows.get(y)
    if entry_index is None:
        return False
    state.view_stack[-1].index = entry_index
    state.handle_key("ENTER")
    return True
