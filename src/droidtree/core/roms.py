"""ROM project registry and official supported-device checkers.

Official support is only claimed when a ROM's own support source lists the
device codename (wiki page, downloads page, devices page).  A repository in an
official ROM organisation is reported as an indicator, never as proof.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

import httpx

from droidtree.core.cache import JsonCache
from droidtree.core.github import USER_AGENT
from droidtree.models.rom import OfficialCheckOutcome, OfficialCheckResult

CHECK_CACHE_TTL = 6 * 60 * 60  # 6 hours
CHECK_CACHE_NAMESPACE = "rom_check"

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class RomDefinition:
    """A ROM project we know how to research."""

    name: str
    official_orgs: tuple[str, ...]
    aliases: tuple[str, ...]
    check_kind: str  # lineage_wiki | crdroid_devices | evolution_devices | pixelos_download | none
    url_template: str | None = None
    devices_url: str | None = None
    notes: str = ""


ROM_DEFINITIONS: tuple[RomDefinition, ...] = (
    RomDefinition(
        name="LineageOS",
        official_orgs=("lineageos",),
        aliases=("lineageos", "lineage"),
        check_kind="lineage_wiki",
        url_template="https://wiki.lineageos.org/devices/{codename}/",
    ),
    RomDefinition(
        name="crDroid",
        official_orgs=("crdroidandroid",),
        aliases=("crdroid",),
        check_kind="crdroid_devices",
        devices_url="https://crdroid.net/devices",
    ),
    RomDefinition(
        name="Evolution X",
        official_orgs=("evolution-x", "evolution-x-devices"),
        aliases=("evolution x", "evolutionx", "evolution-x"),
        check_kind="evolution_devices",
        devices_url="https://evolution-x.org/devices",
    ),
    RomDefinition(
        name="PixelOS",
        official_orgs=("pixelos-aosp",),
        aliases=("pixelos",),
        check_kind="pixelos_download",
        url_template="https://pixelos.net/download/{codename}",
    ),
    RomDefinition(
        name="AOSP",
        official_orgs=(),
        aliases=("aosp", "android open source project"),
        check_kind="none",
        notes=(
            "AOSP is the base platform and does not publish a per-device official support "
            "list; device trees target AOSP indirectly."
        ),
    ),
)


def _page_title(text: str) -> str:
    match = _TITLE_RE.search(text)
    if not match:
        return ""
    return html.unescape(_TAG_RE.sub("", match.group(1))).strip()


class OfficialSupportChecker:
    """Checks ROM websites for an official device codename listing."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 12.0,
        cache: JsonCache | None = None,
        refresh: bool = False,
    ) -> None:
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )
        self._cache = cache
        self._refresh = refresh

    def __enter__(self) -> "OfficialSupportChecker":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def check(self, rom: RomDefinition, codename: str) -> OfficialCheckResult:
        code = codename.strip().lower()
        if rom.check_kind == "none":
            return OfficialCheckResult(
                outcome=OfficialCheckOutcome.NOT_APPLICABLE,
                url=None,
                detail=rom.notes or f"{rom.name} has no per-device official support list.",
            )

        cache_key = f"{rom.name.lower()}:{code}"
        if self._cache is not None and not self._refresh:
            cached = self._cache.get(CHECK_CACHE_NAMESPACE, cache_key)
            if isinstance(cached, dict):
                try:
                    return OfficialCheckResult.model_validate(cached)
                except ValueError:
                    pass

        try:
            result = self._perform_check(rom, code)
        except httpx.HTTPError as exc:
            result = OfficialCheckResult(
                outcome=OfficialCheckOutcome.UNAVAILABLE,
                url=self._target_url(rom, code),
                detail=f"Network error checking {rom.name}: {exc}",
            )

        if self._cache is not None:
            self._cache.set(
                CHECK_CACHE_NAMESPACE,
                cache_key,
                result.model_dump(mode="json"),
                CHECK_CACHE_TTL,
            )
        return result

    @staticmethod
    def _target_url(rom: RomDefinition, code: str) -> str | None:
        if rom.check_kind in ("lineage_wiki", "pixelos_download") and rom.url_template:
            return rom.url_template.format(codename=code)
        return rom.devices_url

    def _get(self, url: str) -> httpx.Response:
        return self._client.get(url)

    def _perform_check(self, rom: RomDefinition, code: str) -> OfficialCheckResult:
        if rom.check_kind == "lineage_wiki":
            url = rom.url_template.format(codename=code)  # type: ignore[union-attr]
            response = self._get(url)
            if response.status_code == 404:
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.NOT_LISTED,
                    url=url,
                    detail=f"LineageOS wiki has no device page for '{code}' (HTTP 404).",
                )
            if response.status_code != 200:
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.UNAVAILABLE,
                    url=url,
                    detail=f"LineageOS wiki returned HTTP {response.status_code}.",
                )
            title = _page_title(response.text)
            if code in title.lower():
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.SUPPORTED,
                    url=url,
                    detail=f"LineageOS wiki device page exists: {title}",
                )
            return OfficialCheckResult(
                outcome=OfficialCheckOutcome.NOT_LISTED,
                url=url,
                detail="LineageOS wiki page did not identify the device codename.",
            )

        if rom.check_kind == "crdroid_devices":
            url = rom.devices_url or ""
            response = self._get(url)
            if response.status_code != 200:
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.UNAVAILABLE,
                    url=url,
                    detail=f"crDroid devices page returned HTTP {response.status_code}.",
                )
            pattern = re.compile(rf"id=[\"']{re.escape(code)}[\"']", re.IGNORECASE)
            if pattern.search(response.text):
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.SUPPORTED,
                    url=url,
                    detail=f"Device card for '{code}' found on crdroid.net/devices.",
                )
            return OfficialCheckResult(
                outcome=OfficialCheckOutcome.NOT_LISTED,
                url=url,
                detail=f"No device card for '{code}' found on crdroid.net/devices.",
            )

        if rom.check_kind == "evolution_devices":
            url = rom.devices_url or ""
            response = self._get(url)
            if response.status_code != 200:
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.UNAVAILABLE,
                    url=url,
                    detail=f"Evolution X devices page returned HTTP {response.status_code}.",
                )
            tag_pattern = re.compile(
                rf"<[^>]*data-codename=[\"']{re.escape(code)}[\"'][^>]*>", re.IGNORECASE
            )
            match = tag_pattern.search(response.text)
            if not match:
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.NOT_LISTED,
                    url=url,
                    detail=f"No device card for '{code}' found on evolution-x.org/devices.",
                )
            maintained_match = re.search(
                r"data-maintained=[\"']([^\"']+)[\"']", match.group(0), re.IGNORECASE
            )
            detail = f"Device card for '{code}' found on evolution-x.org/devices."
            if maintained_match and maintained_match.group(1).lower() == "false":
                detail += " The page marks this device as not maintained."
            return OfficialCheckResult(
                outcome=OfficialCheckOutcome.SUPPORTED, url=url, detail=detail
            )

        if rom.check_kind == "pixelos_download":
            url = rom.url_template.format(codename=code)  # type: ignore[union-attr]
            response = self._get(url)
            if response.status_code == 404:
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.NOT_LISTED,
                    url=url,
                    detail=f"PixelOS download page for '{code}' not found (HTTP 404).",
                )
            if response.status_code != 200:
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.UNAVAILABLE,
                    url=url,
                    detail=f"PixelOS download page returned HTTP {response.status_code}.",
                )
            title = _page_title(response.text)
            if code in title.lower():
                return OfficialCheckResult(
                    outcome=OfficialCheckOutcome.SUPPORTED,
                    url=url,
                    detail=f"PixelOS download page exists: {title}",
                )
            return OfficialCheckResult(
                outcome=OfficialCheckOutcome.NOT_LISTED,
                url=url,
                detail="PixelOS download page does not identify this device codename.",
            )

        return OfficialCheckResult(
            outcome=OfficialCheckOutcome.UNAVAILABLE,
            url=None,
            detail=f"No official support checker implemented for {rom.name}.",
        )
