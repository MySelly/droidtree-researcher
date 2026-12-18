"""Workspace inspection for safe Android Repo synchronization.

This module never deletes, moves or overwrites source directories.  It only
inspects the workspace and reports what ``repo sync`` would do.  Writing the
local manifest and running ``repo sync`` are explicit, separate CLI actions.
"""

from __future__ import annotations

import difflib
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from droidtree.models.manifest import ManifestPlan
from droidtree.models.sync import PathAction, PathInspection, SyncInspection

LOCAL_MANIFEST_DIR = Path(".repo") / "local_manifests"
MAIN_MANIFEST_PATH = Path(".repo") / "manifest.xml"


class WorkspaceError(Exception):
    """The given directory is not a usable Android Repo workspace."""


def find_workspace(path: Path) -> Path:
    """Verify that ``path`` is an Android Repo workspace root."""
    resolved = path.expanduser().resolve()
    if not resolved.exists():
        raise WorkspaceError(f"Workspace path does not exist: {resolved}")
    if not resolved.is_dir():
        raise WorkspaceError(f"Workspace path is not a directory: {resolved}")
    if not (resolved / ".repo").is_dir():
        raise WorkspaceError(
            f"{resolved} is not an Android Repo workspace (no .repo directory found). "
            "Run from the workspace root or pass --workspace PATH."
        )
    return resolved


def local_manifest_path(workspace: Path, codename: str) -> Path:
    """Path of the DroidTree-owned local manifest inside a workspace."""
    safe = "".join(char if char.isalnum() or char in "._-" else "_" for char in codename)
    return workspace / LOCAL_MANIFEST_DIR / f"droidtree-{safe}.xml"


def write_local_manifest(path: Path, xml: str) -> None:
    """Atomically write a local manifest file (caller handles approval)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(xml, encoding="utf-8")
    tmp.replace(path)


def parse_manifest_projects(xml_path: Path) -> list[dict[str, str]]:
    """Parse <project> elements from an existing manifest XML file."""
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML in {xml_path}: {exc}") from exc
    root = tree.getroot()
    projects: list[dict[str, str]] = []
    for element in root.iter("project"):
        projects.append(dict(element.attrib))
    return projects


def normalize_repository_url(url: str) -> str:
    """Normalise common GitHub URL forms for comparison (no scheme host case)."""
    cleaned = url.strip()
    if cleaned.startswith("git@") and ":" in cleaned:
        host_path = cleaned[4:]
        host, path = host_path.split(":", 1)
        cleaned = f"https://{host}/{path}"
    cleaned = cleaned.replace("ssh://git@", "https://").replace("git://", "https://")
    if "://" in cleaned:
        scheme, rest = cleaned.split("://", 1)
        if "@" in rest.split("/", 1)[0]:
            rest = rest.split("@", 1)[1]
        cleaned = f"{scheme.lower()}://{rest}"
    cleaned = cleaned.rstrip("/")
    if cleaned.lower().endswith(".git"):
        cleaned = cleaned[:-4]
    return cleaned.lower()


def read_git_origin_url(repo_path: Path) -> str | None:
    """Read remote.origin.url from a repository's .git/config."""
    config = repo_path / ".git" / "config"
    if not config.is_file():
        return None
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    in_origin = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            in_origin = line == '[remote "origin"]'
            continue
        if in_origin and "=" in line:
            key, value = line.split("=", 1)
            if key.strip().lower() == "url":
                return value.strip() or None
    return None


def git_is_dirty(repo_path: Path) -> bool | None:
    """Return True if a git checkout has uncommitted changes, None if unknown."""
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return bool(result.stdout.strip())


def prepare_sync(
    workspace: Path,
    plan: ManifestPlan,
    xml: str,
    *,
    dirty_checker: Callable[[Path], bool | None] = git_is_dirty,
) -> SyncInspection:
    """Inspect the workspace and plan for potential conflicts (read-only)."""
    resolved = find_workspace(workspace)
    manifest_path = local_manifest_path(resolved, plan.codename)

    conflicts: list[str] = []
    warnings: list[str] = []
    inspections: list[PathInspection] = []

    # ---------------------------------------------------- existing manifest(s)
    manifest_exists = manifest_path.is_file()
    manifest_changed = True
    manifest_diff: str | None = None
    if manifest_exists:
        existing_text = manifest_path.read_text(encoding="utf-8", errors="replace")
        manifest_changed = existing_text != xml
        if manifest_changed:
            manifest_diff = "\n".join(
                difflib.unified_diff(
                    existing_text.splitlines(),
                    xml.splitlines(),
                    fromfile=str(manifest_path),
                    tofile=f"{manifest_path} (new)",
                    lineterm="",
                )
            )

    declared: dict[str, tuple[str, str, str]] = {}  # path_lower -> (name, rev, source)
    declared_by_name: dict[str, tuple[str, str, str]] = {}

    def record_declared(xml_file: Path) -> None:
        try:
            entries = parse_manifest_projects(xml_file)
        except ValueError as exc:
            conflicts.append(
                f"Could not parse existing manifest '{xml_file}': {exc}. "
                "Inspect the workspace before syncing."
            )
            return
        for entry in entries:
            path = entry.get("path") or entry.get("name", "")
            name = entry.get("name", "")
            revision = entry.get("revision", "default")
            if not path:
                continue
            declared[path.lower()] = (name, revision, str(xml_file))
            if name:
                declared_by_name[name.lower()] = (path, revision, str(xml_file))

    main_manifest = resolved / MAIN_MANIFEST_PATH
    if main_manifest.exists():
        record_declared(main_manifest)

    local_dir = resolved / LOCAL_MANIFEST_DIR
    if local_dir.is_dir():
        for other in sorted(local_dir.glob("*.xml")):
            if other.resolve() == manifest_path.resolve():
                continue
            record_declared(other)

    # ------------------------------------------------- destination directories
    for project in plan.projects:
        destination = (resolved / project.path).resolve()
        try:
            destination.relative_to(resolved)
        except ValueError:
            conflicts.append(
                f"Destination path '{project.path}' escapes the workspace; refusing."
            )
            inspections.append(
                PathInspection(
                    path=project.path,
                    repository=project.name,
                    url=project.url,
                    branch=project.revision,
                    action=PathAction.CONFLICT,
                    message="Path escapes workspace.",
                )
            )
            continue

        declared_entry = declared.get(project.path.lower())
        if declared_entry is not None:
            other_name, other_rev, source = declared_entry
            conflicts.append(
                f"Repository path '{project.path}' is already declared in '{source}' "
                f"({other_name} @ {other_rev}); remove or update that manifest first."
            )
        else:
            declared_name = declared_by_name.get(project.name.lower())
            if declared_name is not None:
                other_path, other_rev, source = declared_name
                conflicts.append(
                    f"Repository '{project.name}' is already declared at path "
                    f"'{other_path}' ({other_rev}) in '{source}'; planned path "
                    f"'{project.path}' conflicts."
                )

        inspection = _inspect_destination(
            destination, project.path, project.name, project.url, project.revision,
            dirty_checker=dirty_checker,
        )
        inspections.append(inspection)
        if inspection.action is PathAction.CONFLICT:
            conflicts.append(inspection.message)
        elif inspection.dirty:
            warnings.append(
                f"Existing checkout '{project.path}' has uncommitted changes; "
                "repo sync may fail or you may want to commit/stash them first. "
                "Nothing will be discarded automatically."
            )

    return SyncInspection(
        workspace=str(resolved),
        codename=plan.codename,
        device_tree=plan.device_tree,
        manifest_path=str(manifest_path),
        manifest_exists=manifest_exists,
        manifest_changed=manifest_changed,
        manifest_diff=manifest_diff,
        project_inspections=inspections,
        conflicts=conflicts,
        warnings=warnings,
        can_sync=not conflicts,
    )


def _inspect_destination(
    destination: Path,
    relative_path: str,
    repository: str,
    planned_url: str,
    branch: str,
    *,
    dirty_checker: Callable[[Path], bool | None],
) -> PathInspection:
    if not destination.exists():
        return PathInspection(
            path=relative_path,
            repository=repository,
            url=planned_url,
            branch=branch,
            action=PathAction.CREATE,
            exists=False,
            message="New project directory will be created by repo sync.",
        )
    if not destination.is_dir():
        return PathInspection(
            path=relative_path,
            repository=repository,
            url=planned_url,
            branch=branch,
            action=PathAction.CONFLICT,
            exists=True,
            message=f"'{relative_path}' exists but is not a directory; refusing to touch it.",
        )

    try:
        entries = list(destination.iterdir())
    except OSError as exc:
        return PathInspection(
            path=relative_path,
            repository=repository,
            url=planned_url,
            branch=branch,
            action=PathAction.CONFLICT,
            exists=True,
            message=f"Cannot inspect '{relative_path}': {exc}",
        )

    if not entries:
        return PathInspection(
            path=relative_path,
            repository=repository,
            url=planned_url,
            branch=branch,
            action=PathAction.CREATE,
            exists=True,
            message="Empty directory exists; repo sync will populate it.",
        )

    if (destination / ".git").is_dir():
        remote_url = read_git_origin_url(destination)
        if remote_url and normalize_repository_url(remote_url) == normalize_repository_url(
            planned_url
        ):
            dirty = dirty_checker(destination)
            message = "Existing checkout matches this repository; repo sync will update it."
            if dirty:
                message += " (has uncommitted changes)"
            return PathInspection(
                path=relative_path,
                repository=repository,
                url=planned_url,
                branch=branch,
                action=PathAction.UPDATE,
                exists=True,
                is_git_repository=True,
                remote_url=remote_url,
                dirty=dirty,
                message=message,
            )
        return PathInspection(
            path=relative_path,
            repository=repository,
            url=planned_url,
            branch=branch,
            action=PathAction.CONFLICT,
            exists=True,
            is_git_repository=True,
            remote_url=remote_url,
            message=(
                f"Existing git repository at '{relative_path}' points to "
                f"'{remote_url or 'unknown'}' instead of '{planned_url}'; refusing to "
                "overwrite or repoint it."
            ),
        )

    return PathInspection(
        path=relative_path,
        repository=repository,
        url=planned_url,
        branch=branch,
        action=PathAction.CONFLICT,
        exists=True,
        message=(
            f"'{relative_path}' already contains files unrelated to '{repository}' "
            "(not a matching git checkout); refusing to touch them."
        ),
    )
