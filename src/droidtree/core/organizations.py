"""Registry of recognised Android/ROM development organisations.

Only organisations listed here are treated as "established".  A GitHub
organisation badge alone is not enough to be called official — anyone can
create an organisation.  This list is deliberately small and conservative;
it is the single place to extend when adding trusted organisations.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KnownOrganization:
    """An established Android development organisation."""

    login: str
    name: str
    rom_project: str | None
    note: str


KNOWN_ORGANIZATIONS: dict[str, KnownOrganization] = {
    org.login.lower(): org
    for org in (
        KnownOrganization(
            login="LineageOS",
            name="LineageOS",
            rom_project="LineageOS",
            note="Official LineageOS project organisation",
        ),
        KnownOrganization(
            login="crdroidandroid",
            name="crDroid",
            rom_project="crDroid",
            note="Official crDroid Android project organisation",
        ),
        KnownOrganization(
            login="Evolution-X",
            name="Evolution X",
            rom_project="Evolution X",
            note="Official Evolution X project organisation",
        ),
        KnownOrganization(
            login="Evolution-X-Devices",
            name="Evolution X Devices",
            rom_project="Evolution X",
            note="Official Evolution X device tree and kernel organisation",
        ),
        KnownOrganization(
            login="PixelOS-AOSP",
            name="PixelOS",
            rom_project="PixelOS",
            note="Official PixelOS project organisation",
        ),
        KnownOrganization(
            login="TheMuppets",
            name="TheMuppets",
            rom_project=None,
            note="Maintains proprietary vendor trees used by LineageOS and other ROMs",
        ),
    )
}

# Lowercase owner login -> display ROM project name.
ROM_OWNERS: dict[str, str] = {
    login: org.rom_project
    for login, org in KNOWN_ORGANIZATIONS.items()
    if org.rom_project is not None
}


def known_organization(owner: str) -> KnownOrganization | None:
    """Return registry info for an owner login, if it is an established org."""
    return KNOWN_ORGANIZATIONS.get(owner.lower())
