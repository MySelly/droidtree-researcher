"""Tests for ROM compatibility research and official support checkers."""

import httpx
import pytest

from droidtree.analyzers.rom_research import research_roms
from droidtree.core.cache import JsonCache
from droidtree.core.roms import ROM_DEFINITIONS, OfficialSupportChecker
from droidtree.models.rom import (
    OfficialCheckOutcome,
    OfficialCheckResult,
    RomSupportStatus,
)
from droidtree.models.repository import RepoKind, Repository


def rom_named(name: str):
    return next(rom for rom in ROM_DEFINITIONS if rom.name == name)


def make_checker(handler, **kwargs) -> OfficialSupportChecker:
    return OfficialSupportChecker(transport=httpx.MockTransport(handler), **kwargs)


# --------------------------------------------------------------- web checkers


def test_lineage_wiki_supported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "wiki.lineageos.org"
        assert request.url.path == "/devices/garnet/"
        return httpx.Response(
            200, text="<html><head><title>Info about garnet variants | LineageOS Wiki</title></head></html>"
        )

    with make_checker(handler) as checker:
        result = checker.check(rom_named("LineageOS"), "garnet")
    assert result.outcome is OfficialCheckOutcome.SUPPORTED
    assert result.url == "https://wiki.lineageos.org/devices/garnet/"
    assert "garnet" in result.detail.lower()


def test_lineage_wiki_not_listed_and_unavailable() -> None:
    with make_checker(lambda request: httpx.Response(404)) as checker:
        result = checker.check(rom_named("LineageOS"), "garnet")
    assert result.outcome is OfficialCheckOutcome.NOT_LISTED

    with make_checker(lambda request: httpx.Response(200, text="<title>LineageOS Wiki</title>")) as checker:
        result = checker.check(rom_named("LineageOS"), "garnet")
    assert result.outcome is OfficialCheckOutcome.NOT_LISTED

    with make_checker(lambda request: httpx.Response(503)) as checker:
        result = checker.check(rom_named("LineageOS"), "garnet")
    assert result.outcome is OfficialCheckOutcome.UNAVAILABLE


def test_checker_network_error_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    with make_checker(handler) as checker:
        result = checker.check(rom_named("LineageOS"), "garnet")
    assert result.outcome is OfficialCheckOutcome.UNAVAILABLE
    assert "Network error" in result.detail


def test_crdroid_devices_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/devices"
        return httpx.Response(200, text="<div class='card' id='garnet'><h5>garnet</h5></div>")

    with make_checker(handler) as checker:
        result = checker.check(rom_named("crDroid"), "garnet")
        missing = checker.check(rom_named("crDroid"), "notarealdevice")
    assert result.outcome is OfficialCheckOutcome.SUPPORTED
    assert missing.outcome is OfficialCheckOutcome.NOT_LISTED


def test_evolution_x_devices_page() -> None:
    html_text = (
        '<article data-oem="Xiaomi" data-device="Redmi" data-codename="garnet" '
        'data-maintained="true">card</article>'
    )
    with make_checker(lambda request: httpx.Response(200, text=html_text)) as checker:
        result = checker.check(rom_named("Evolution X"), "garnet")
        missing = checker.check(rom_named("Evolution X"), "other")
    assert result.outcome is OfficialCheckOutcome.SUPPORTED
    assert "not maintained" not in result.detail
    assert missing.outcome is OfficialCheckOutcome.NOT_LISTED


def test_evolution_x_unmaintained_note() -> None:
    html_text = '<article data-codename="garnet" data-maintained="false"></article>'
    with make_checker(lambda request: httpx.Response(200, text=html_text)) as checker:
        result = checker.check(rom_named("Evolution X"), "garnet")
    assert result.outcome is OfficialCheckOutcome.SUPPORTED
    assert "not maintained" in result.detail


def test_pixelos_download_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/download/garnet"
        return httpx.Response(
            200,
            text="<title>PixelOS - Redmi Note 13 Pro 5G / POCO X6 5G (garnet)</title>",
        )

    with make_checker(handler) as checker:
        result = checker.check(rom_named("PixelOS"), "garnet")
    assert result.outcome is OfficialCheckOutcome.SUPPORTED

    with make_checker(lambda request: httpx.Response(404)) as checker:
        missing = checker.check(rom_named("PixelOS"), "garnet")
    assert missing.outcome is OfficialCheckOutcome.NOT_LISTED

    with make_checker(lambda request: httpx.Response(200, text="<title>PixelOS</title>")) as checker:
        generic = checker.check(rom_named("PixelOS"), "garnet")
    assert generic.outcome is OfficialCheckOutcome.NOT_LISTED


def test_aosp_is_not_applicable_without_http() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP must not be called for AOSP")

    with make_checker(handler) as checker:
        result = checker.check(rom_named("AOSP"), "garnet")
    assert result.outcome is OfficialCheckOutcome.NOT_APPLICABLE
    assert "base platform" in result.detail


def test_checker_caches_results(tmp_path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, text="<title>Info about garnet | LineageOS Wiki</title>")

    cache = JsonCache(tmp_path)
    with make_checker(handler, cache=cache) as checker:
        first = checker.check(rom_named("LineageOS"), "garnet")
        second = checker.check(rom_named("LineageOS"), "garnet")
    assert calls == 1
    assert first == second

    with make_checker(handler, cache=cache, refresh=True) as checker:
        checker.check(rom_named("LineageOS"), "garnet")
    assert calls == 2


# --------------------------------------------------------------- research logic


def make_repo(
    full_name: str,
    *,
    repo_id: int,
    kind: RepoKind,
    owner_type: str | None = "Organization",
    description: str | None = None,
    topics: list[str] | None = None,
) -> Repository:
    owner, name = full_name.split("/", 1)
    return Repository(
        id=repo_id,
        full_name=full_name,
        name=name,
        owner=owner,
        owner_type=owner_type,
        html_url=f"https://github.com/{full_name}",
        description=description,
        topics=topics or [],
        kind=kind,
    )


class FakeChecker:
    def __init__(self, outcomes: dict[str, OfficialCheckOutcome]) -> None:
        self.outcomes = outcomes
        self.calls: list[tuple[str, str]] = []

    def check(self, rom, codename: str) -> OfficialCheckResult:
        self.calls.append((rom.name, codename))
        outcome = self.outcomes[rom.name]
        return OfficialCheckResult(
            outcome=outcome,
            url=f"https://example.test/{rom.name}",
            detail=f"{rom.name} check detail",
        )


def scenario_repos() -> list[Repository]:
    return [
        make_repo(
            "LineageOS/android_device_xiaomi_garnet",
            repo_id=1,
            kind=RepoKind.DEVICE_TREE,
            owner_type="Organization",
        ),
        make_repo(
            "LineageOS/android_kernel_xiaomi_sm7435",
            repo_id=2,
            kind=RepoKind.KERNEL,
            owner_type="Organization",
        ),
        make_repo(
            "someone/android_device_xiaomi_garnet-unofficial",
            repo_id=3,
            kind=RepoKind.DEVICE_TREE,
            owner_type="User",
            description="Unofficial LineageOS build for garnet",
        ),
        make_repo(
            "PixelCommunity/device_xiaomi_garnet",
            repo_id=4,
            kind=RepoKind.DEVICE_TREE,
            owner_type="Organization",
            description="Community PixelOS port",
        ),
        make_repo(
            "random/android_kernel_xiaomi_sm7435",
            repo_id=5,
            kind=RepoKind.KERNEL,
            owner_type="User",
        ),
        make_repo(
            "SomeOrg/random-tools",
            repo_id=6,
            kind=RepoKind.OTHER,
            owner_type="Organization",
        ),
        make_repo(
            "Evolution-X-Devices/device_xiaomi_garnet",
            repo_id=7,
            kind=RepoKind.DEVICE_TREE,
            owner_type="Organization",
            description="Evolution X official device tree",
        ),
        make_repo(
            "personal/android_device_xiaomi_evox",
            repo_id=8,
            kind=RepoKind.DEVICE_TREE,
            owner_type="User",
            description="Evolution X unofficial port",
        ),
    ]


def full_outcomes() -> dict[str, OfficialCheckOutcome]:
    return {
        "LineageOS": OfficialCheckOutcome.SUPPORTED,
        "crDroid": OfficialCheckOutcome.NOT_LISTED,
        "Evolution X": OfficialCheckOutcome.SUPPORTED,
        "PixelOS": OfficialCheckOutcome.NOT_LISTED,
    }


def test_research_roms_classifies_support_and_repositories() -> None:
    checker = FakeChecker(full_outcomes())
    report = research_roms("garnet", scenario_repos(), checker=checker)
    by_rom = {item.rom: item for item in report.roms}
    assert list(by_rom) == ["LineageOS", "crDroid", "Evolution X", "PixelOS", "AOSP"]

    lineage = by_rom["LineageOS"]
    assert lineage.support_status is RomSupportStatus.OFFICIAL_VERIFIED
    assert lineage.support_detail == "LineageOS check detail"
    assert set(lineage.official_repositories) == {
        "LineageOS/android_device_xiaomi_garnet",
        "LineageOS/android_kernel_xiaomi_sm7435",
    }
    assert lineage.unofficial_repositories == [
        "someone/android_device_xiaomi_garnet-unofficial"
    ]

    crdroid = by_rom["crDroid"]
    assert crdroid.support_status is RomSupportStatus.NOT_FOUND
    assert crdroid.official_repositories == []

    evolution = by_rom["Evolution X"]
    assert evolution.support_status is RomSupportStatus.OFFICIAL_VERIFIED
    assert evolution.official_repositories == ["Evolution-X-Devices/device_xiaomi_garnet"]
    assert evolution.unofficial_repositories == ["personal/android_device_xiaomi_evox"]

    pixelos = by_rom["PixelOS"]
    assert pixelos.support_status is RomSupportStatus.NOT_FOUND
    assert pixelos.community_repositories == ["PixelCommunity/device_xiaomi_garnet"]

    aosp = by_rom["AOSP"]
    assert aosp.support_status is RomSupportStatus.UNKNOWN
    assert aosp.official_check is not None
    assert aosp.official_check.outcome is OfficialCheckOutcome.NOT_APPLICABLE
    assert "base platform" in aosp.support_detail

    assert report.community_builds == ["PixelCommunity/device_xiaomi_garnet"]
    assert set(report.unofficial_ports) == {
        "someone/android_device_xiaomi_garnet-unofficial",
        "personal/android_device_xiaomi_evox",
    }
    assert set(report.related_code_repositories) == {
        "LineageOS/android_kernel_xiaomi_sm7435",
        "random/android_kernel_xiaomi_sm7435",
        "SomeOrg/random-tools",
    }
    assert [call[0] for call in checker.calls] == [
        "LineageOS",
        "crDroid",
        "Evolution X",
        "PixelOS",
    ]
    assert "2 verified official support" in report.summary
    assert "2 not listed, 1 unverified" in report.summary
    assert "1 community device trees, 2 unofficial personal ports" in report.summary
    assert any("not treated as proof" in note for note in report.notes)


def test_official_org_repo_alone_does_not_prove_support() -> None:
    checker = FakeChecker(
        {
            "LineageOS": OfficialCheckOutcome.NOT_LISTED,
            "crDroid": OfficialCheckOutcome.NOT_LISTED,
            "Evolution X": OfficialCheckOutcome.NOT_LISTED,
            "PixelOS": OfficialCheckOutcome.NOT_LISTED,
        }
    )
    report = research_roms("garnet", scenario_repos(), checker=checker)
    lineage = next(item for item in report.roms if item.rom == "LineageOS")
    assert lineage.support_status is RomSupportStatus.NOT_FOUND
    assert lineage.official_repositories  # repo exists
    assert any("not proof of official support" in note for note in lineage.notes)


def test_unavailable_check_with_org_repo_is_org_repo_only() -> None:
    checker = FakeChecker(
        {
            "LineageOS": OfficialCheckOutcome.UNAVAILABLE,
            "crDroid": OfficialCheckOutcome.UNAVAILABLE,
            "Evolution X": OfficialCheckOutcome.UNAVAILABLE,
            "PixelOS": OfficialCheckOutcome.UNAVAILABLE,
        }
    )
    report = research_roms("garnet", scenario_repos(), checker=checker)
    by_rom = {item.rom: item for item in report.roms}
    lineage = by_rom["LineageOS"]
    assert lineage.support_status is RomSupportStatus.OFFICIAL_ORG_REPO
    assert any("not proof of official support" in note for note in lineage.notes)

    crdroid = by_rom["crDroid"]
    assert crdroid.support_status is RomSupportStatus.UNKNOWN

    pixelos = by_rom["PixelOS"]
    assert pixelos.support_status is RomSupportStatus.UNKNOWN
    assert any("not official" in note for note in pixelos.notes)


def test_offline_mode_skips_checks() -> None:
    checker = FakeChecker(full_outcomes())
    report = research_roms(
        "garnet", scenario_repos(), checker=checker, check_official=False
    )
    assert checker.calls == []
    by_rom = {item.rom: item for item in report.roms}
    assert by_rom["LineageOS"].support_status is RomSupportStatus.OFFICIAL_ORG_REPO
    assert by_rom["crDroid"].support_status is RomSupportStatus.UNKNOWN
    assert by_rom["AOSP"].support_status is RomSupportStatus.UNKNOWN
    assert any("offline mode" in item.support_detail for item in report.roms)


def test_official_listed_without_discovered_repo_is_noted() -> None:
    checker = FakeChecker(full_outcomes())
    report = research_roms("garnet", [], checker=checker)
    lineage = next(item for item in report.roms if item.rom == "LineageOS")
    assert lineage.support_status is RomSupportStatus.OFFICIAL_VERIFIED
    assert any("no repository" in note for note in lineage.notes)


def test_research_roms_rejects_empty_codename() -> None:
    with pytest.raises(ValueError):
        research_roms("   ", [])
