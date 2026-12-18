"""ROM compatibility research for a device codename.

Official support is only claimed from a ROM's own support source.  GitHub
organisations and repositories are reported separately, and personal device
tree repos are labelled unofficial ports rather than official builds.
"""

from __future__ import annotations

from droidtree.core.roms import ROM_DEFINITIONS, OfficialSupportChecker, RomDefinition
from droidtree.models.repository import RepoKind, Repository
from droidtree.models.rom import (
    OfficialCheckOutcome,
    OfficialCheckResult,
    RomProjectResult,
    RomResearchReport,
    RomSupportStatus,
)


def _mentions_rom(repo: Repository, rom: RomDefinition) -> bool:
    haystack = " ".join(
        part for part in (repo.name, repo.description or "", " ".join(repo.topics)) if part
    ).lower()
    return any(alias in haystack for alias in rom.aliases)


def research_roms(
    codename: str,
    repositories: list[Repository],
    *,
    checker: OfficialSupportChecker | None = None,
    check_official: bool = True,
) -> RomResearchReport:
    """Research ROM support and classify discovered repositories."""
    code = codename.strip()
    if not code:
        raise ValueError("Codename must not be empty")

    official_owner_rom: dict[str, RomDefinition] = {}
    for rom in ROM_DEFINITIONS:
        for org in rom.official_orgs:
            official_owner_rom[org.lower()] = rom

    community_builds: list[str] = []
    unofficial_ports: list[str] = []
    related_code: list[str] = []

    for repo in repositories:
        owner = repo.owner.lower()
        if repo.kind is RepoKind.DEVICE_TREE:
            if owner in official_owner_rom:
                continue  # reported under the ROM's official repositories
            if repo.owner_type == "User" or repo.owner_type is None:
                unofficial_ports.append(repo.full_name)
            else:
                community_builds.append(repo.full_name)
        else:
            related_code.append(repo.full_name)

    results: list[RomProjectResult] = []
    for rom in ROM_DEFINITIONS:
        official_repos: list[str] = []
        community_repos: list[str] = []
        unofficial_repos: list[str] = []
        for repo in repositories:
            owner = repo.owner.lower()
            if owner in rom.official_orgs:
                official_repos.append(repo.full_name)
            elif repo.kind is RepoKind.DEVICE_TREE and _mentions_rom(repo, rom):
                if repo.owner_type == "User" or repo.owner_type is None:
                    unofficial_repos.append(repo.full_name)
                else:
                    community_repos.append(repo.full_name)

        if rom.check_kind == "none":
            check = OfficialCheckResult(
                outcome=OfficialCheckOutcome.NOT_APPLICABLE,
                url=None,
                detail=rom.notes or f"{rom.name} has no per-device official support list.",
            )
        elif not check_official:
            check = OfficialCheckResult(
                outcome=OfficialCheckOutcome.UNAVAILABLE,
                url=None,
                detail="Official support check was skipped (offline mode).",
            )
        elif checker is None:
            check = OfficialCheckResult(
                outcome=OfficialCheckOutcome.UNAVAILABLE,
                url=None,
                detail="No official support checker was provided.",
            )
        else:
            check = checker.check(rom, code)

        notes: list[str] = []
        if check.outcome is OfficialCheckOutcome.SUPPORTED:
            status = RomSupportStatus.OFFICIAL_VERIFIED
            detail = check.detail
            if not official_repos:
                notes.append(
                    f"Device is listed on {rom.name}'s official support source, but no "
                    "repository under its official GitHub organisation was found in discovery."
                )
        elif check.outcome is OfficialCheckOutcome.NOT_LISTED:
            status = RomSupportStatus.NOT_FOUND
            detail = check.detail
            if official_repos:
                notes.append(
                    f"Official {rom.name} organisation repositories exist "
                    f"({', '.join(official_repos)}), but the device is not listed on the "
                    "official support source; repository existence alone is not proof of "
                    "official support."
                )
        elif check.outcome is OfficialCheckOutcome.NOT_APPLICABLE:
            status = RomSupportStatus.UNKNOWN
            detail = check.detail
        else:  # UNAVAILABLE
            if official_repos:
                status = RomSupportStatus.OFFICIAL_ORG_REPO
                detail = (
                    f"Official support could not be verified ({check.detail}). "
                    "An official organisation repository exists, but support is not "
                    "independently verified."
                )
                notes.append(
                    "A repository inside an official ROM organisation is a strong indicator, "
                    "not proof of official support."
                )
            else:
                status = RomSupportStatus.UNKNOWN
                detail = check.detail
                if unofficial_repos or community_repos:
                    notes.append(
                        "Only unofficial/community repositories were found; support is not "
                        "official."
                    )

        results.append(
            RomProjectResult(
                rom=rom.name,
                official_orgs=list(rom.official_orgs),
                support_status=status,
                support_detail=detail,
                official_check=check,
                official_repositories=official_repos,
                community_repositories=community_repos,
                unofficial_repositories=unofficial_repos,
                notes=notes,
            )
        )

    verified = sum(
        1 for item in results if item.support_status is RomSupportStatus.OFFICIAL_VERIFIED
    )
    org_only = sum(
        1 for item in results if item.support_status is RomSupportStatus.OFFICIAL_ORG_REPO
    )
    not_found = sum(
        1 for item in results if item.support_status is RomSupportStatus.NOT_FOUND
    )
    unknown = sum(1 for item in results if item.support_status is RomSupportStatus.UNKNOWN)
    summary = (
        f"ROM research for '{code}': {len(results)} projects checked — {verified} verified "
        f"official support, {org_only} official-organisation-repo-only, {not_found} not "
        f"listed, {unknown} unverified; {len(community_builds)} community device trees, "
        f"{len(unofficial_ports)} unofficial personal ports, {len(related_code)} related "
        "source repositories."
    )
    notes = [
        "Official support is only claimed when the ROM's own support source lists the "
        "codename; GitHub repositories alone are not treated as proof of official support."
    ]
    return RomResearchReport(
        codename=code,
        roms=results,
        community_builds=community_builds,
        unofficial_ports=unofficial_ports,
        related_code_repositories=related_code,
        summary=summary,
        notes=notes,
    )
