"""Automatic git cloning of manifest projects with progress reporting.

This module creates and updates standalone git checkouts in a workspace
without requiring an initialized Android Repo workspace. Existing unrelated
directories or checkouts pointing at a different repository are never
modified; they are reported as conflicts and block cloning.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from droidtree.core.sync import _inspect_destination, git_is_dirty
from droidtree.models.clone import CloneAction, CloneItem, ClonePlan, CloneProject
from droidtree.models.manifest import ManifestPlan
from droidtree.models.sync import PathAction

GITHUB_FETCH = "https://github.com/"
_SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_PROGRESS_RE = re.compile(
    r"(Counting objects|Compressing objects|Receiving objects|Resolving deltas|Writing objects):\s+(\d+)%"
)
PHASE_NAMES = {
    "Counting objects": "Counting objects",
    "Compressing objects": "Compressing objects",
    "Receiving objects": "Receiving objects",
    "Resolving deltas": "Resolving deltas",
    "Writing objects": "Writing objects",
}

ProgressCallback = Callable[[str, int | None], None]
ProjectRunner = Callable[[CloneProject, Path, bool, ProgressCallback], str]


class CloneError(Exception):
    """A git clone/update command failed."""


def join_remote_url(fetch: str, repository: str) -> str:
    """Join a manifest remote fetch base with an owner/repository name."""
    base = fetch.strip().rstrip("/")
    name = repository.strip().lstrip("/")
    if not base:
        base = GITHUB_FETCH.rstrip("/")
    if not base.endswith(".git") and "/" not in base.split("://", 1)[-1]:
        # Base hosts are fine; normal joining handles both cases.
        pass
    return f"{base}/{name}"


def projects_from_plan(plan: ManifestPlan) -> list[CloneProject]:
    """Clone projects derived from a generated manifest plan."""
    projects: list[CloneProject] = []
    for project in plan.projects:
        projects.append(
            CloneProject(
                path=project.path,
                repository=project.name,
                url=join_remote_url(GITHUB_FETCH, project.name),
                revision=project.revision,
            )
        )
    return projects


def projects_from_manifest_xml(path: Path) -> list[CloneProject]:
    """Read projects and remote URLs from a Repo local manifest XML file."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise ValueError(f"Could not parse manifest '{path}': {exc}") from exc
    if root.tag != "manifest":
        raise ValueError(f"Manifest '{path}' root element must be <manifest>.")

    remotes: dict[str, str] = {}
    for element in root.findall("remote"):
        name = element.attrib.get("name", "").strip()
        fetch = element.attrib.get("fetch", "").strip()
        if name and fetch:
            remotes[name] = fetch
    default_remote = root.find("default")
    default_remote_name = (
        default_remote.attrib.get("remote", "").strip() if default_remote is not None else ""
    )

    projects: list[CloneProject] = []
    seen_paths: set[str] = set()
    seen_repos: set[str] = set()
    for element in root.findall("project"):
        name = element.attrib.get("name", "").strip()
        rel_path = (element.attrib.get("path") or name).strip().strip("/")
        revision = (element.attrib.get("revision") or "default").strip()
        remote_name = (
            element.attrib.get("remote", "").strip() or default_remote_name
        )
        fetch = remotes.get(remote_name) if remote_name else None
        if fetch is None:
            if not remote_name and not remotes:
                fetch = GITHUB_FETCH
            else:
                raise ValueError(
                    f"Manifest project '{name}' references unknown remote '{remote_name}'."
                )
        if "://" not in fetch and not fetch.startswith("git@"):
            raise ValueError(
                f"Manifest project '{name}' uses unsupported relative remote fetch "
                f"'{fetch}'."
            )
        if not _REPO_NAME_RE.fullmatch(name):
            raise ValueError(f"Invalid repository name '{name}' in manifest.")
        if not _SAFE_PATH_RE.fullmatch(rel_path) or ".." in rel_path.split("/"):
            raise ValueError(f"Unsafe destination path '{rel_path}' for '{name}'.")
        if not revision or any(char.isspace() for char in revision):
            raise ValueError(f"Invalid revision '{revision}' for '{name}'.")
        if rel_path.lower() in seen_paths:
            raise ValueError(f"Duplicate destination path '{rel_path}' in manifest.")
        if name.lower() in seen_repos:
            raise ValueError(f"Repository '{name}' appears more than once in manifest.")
        seen_paths.add(rel_path.lower())
        seen_repos.add(name.lower())
        projects.append(
            CloneProject(
                path=rel_path,
                repository=name,
                url=join_remote_url(fetch, name),
                revision=revision,
            )
        )
    if not projects:
        raise ValueError(f"Manifest '{path}' contains no <project> entries.")
    return projects


def prepare_clone(
    workspace: Path, projects: list[CloneProject]
) -> ClonePlan:
    """Inspect destinations before cloning anything (read-only)."""
    resolved = workspace.expanduser().resolve()
    items: list[CloneItem] = []
    conflicts: list[str] = []
    warnings: list[str] = []
    if resolved.exists() and not resolved.is_dir():
        return ClonePlan(
            workspace=str(resolved),
            conflicts=[f"Workspace path is not a directory: {resolved}"],
        )
    for project in projects:
        destination = (resolved / project.path).resolve()
        try:
            destination.relative_to(resolved)
        except ValueError:
            conflicts.append(
                f"Destination path '{project.path}' escapes the workspace; refusing."
            )
            items.append(
                CloneItem(
                    project=project,
                    action=CloneAction.CONFLICT,
                    message="Path escapes workspace.",
                )
            )
            continue
        inspection = _inspect_destination(
            destination,
            project.path,
            project.repository,
            project.url,
            project.revision,
            dirty_checker=git_is_dirty,
        )
        if inspection.action is PathAction.CONFLICT:
            action = CloneAction.CONFLICT
            conflicts.append(inspection.message)
        elif inspection.action is PathAction.UPDATE:
            action = CloneAction.UPDATE
            if inspection.dirty:
                warnings.append(
                    f"Existing checkout '{project.path}' has uncommitted changes; "
                    "it will be left untouched."
                )
        else:
            action = CloneAction.CLONE
        items.append(
            CloneItem(
                project=project,
                action=action,
                exists=inspection.exists,
                dirty=bool(inspection.dirty),
                message=inspection.message,
            )
        )
    return ClonePlan(
        workspace=str(resolved),
        items=items,
        conflicts=conflicts,
        warnings=warnings,
    )


def _parse_progress_line(line: str) -> tuple[str, int] | None:
    match = _PROGRESS_RE.search(line)
    if not match:
        return None
    return match.group(1), int(match.group(2))


def run_git(
    args: list[str],
    *,
    cwd: Path | None = None,
    progress: ProgressCallback | None = None,
) -> str:
    """Run git capturing progress lines; raise CloneError on failure."""
    try:
        proc = subprocess.Popen(
            args,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        raise CloneError(f"Could not run git: {exc}") from exc
    tail: list[str] = []
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.strip()
        if not line:
            continue
        tail.append(line)
        if len(tail) > 8:
            tail.pop(0)
        parsed = _parse_progress_line(line)
        if parsed is not None and progress is not None:
            progress(parsed[0], parsed[1])
    returncode = proc.wait()
    if returncode != 0:
        detail = " | ".join(tail[-3:]) if tail else f"exit code {returncode}"
        raise CloneError(f"git failed (exit {returncode}): {detail}")
    return " | ".join(tail[-3:])


def _git_output(args: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def update_checkout(
    project: CloneProject,
    destination: Path,
    progress: ProgressCallback | None = None,
    depth: int | None = None,
) -> str:
    """Fetch and fast-forward an existing matching checkout without discarding work."""
    progress = progress or (lambda _phase, _pct: None)
    if git_is_dirty(destination):
        progress("Skipped (local changes)", 100)
        return f"Skipped '{project.path}': existing checkout has uncommitted changes."
    progress("Fetching", None)
    fetch_args = ["git", "fetch", "--progress"]
    if depth is not None:
        fetch_args.extend(["--depth", str(depth)])
    fetch_args.extend(["origin", project.revision])
    run_git(
        fetch_args,
        cwd=destination,
        progress=progress,
    )
    current_branch = _git_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], destination)
    if current_branch != project.revision:
        checkout = subprocess.run(
            ["git", "checkout", project.revision],
            cwd=str(destination),
            capture_output=True,
            text=True,
            check=False,
        )
        if checkout.returncode != 0:
            run_git(
                ["git", "checkout", "-B", project.revision, "FETCH_HEAD"],
                cwd=destination,
            )
    run_git(["git", "merge", "--ff-only", "FETCH_HEAD"], cwd=destination)
    progress("Updated", 100)
    return f"Updated '{project.path}' to {project.repository} @ {project.revision}."


def clone_project(
    project: CloneProject,
    workspace: Path,
    *,
    update: bool = False,
    progress: ProgressCallback | None = None,
    runner: ProjectRunner | None = None,
    depth: int | None = None,
) -> str:
    """Clone or update one project, reporting progress through the callback."""
    destination = workspace.expanduser().resolve() / project.path
    callback = progress or (lambda _phase, _pct: None)
    if runner is not None:
        return runner(project, destination, update, callback)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if update:
        return update_checkout(project, destination, callback, depth=depth)
    callback("Cloning", 0)
    clone_args = ["git", "clone", "--progress"]
    if depth is not None:
        clone_args.extend(["--depth", str(depth), "--single-branch"])
    clone_args.extend(
        ["--branch", project.revision, project.url, str(destination)]
    )
    run_git(clone_args, progress=callback)
    callback("Done", 100)
    return f"Cloned '{project.path}' ({project.repository} @ {project.revision})."


def execute_clone(
    plan: ClonePlan,
    *,
    progress_factory: Callable[[CloneItem], ProgressCallback] | None = None,
    runner: ProjectRunner | None = None,
    depth: int | None = None,
) -> list[str]:
    """Execute all non-conflicting clone/update items in order."""
    messages: list[str] = []
    workspace = Path(plan.workspace)
    for item in plan.items:
        if item.action is CloneAction.CONFLICT:
            continue
        callback = (
            progress_factory(item) if progress_factory is not None else None
        )
        messages.append(
            clone_project(
                item.project,
                workspace,
                update=item.action is CloneAction.UPDATE,
                progress=callback,
                runner=runner,
                depth=depth,
            )
        )
    return messages


def git_executable() -> str | None:
    return shutil.which("git")
