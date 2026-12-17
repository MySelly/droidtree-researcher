"""Tests for repository classification and device discovery."""

import pytest

from droidtree.core.discovery import (
    build_queries,
    classify_repository,
    detect_rom_project,
    discover_device,
    infer_device_info,
    normalize_codename,
    vendor_from_repo_name,
)
from droidtree.models.repository import RepoKind, Repository


def make_repo(
    name: str,
    owner: str = "someone",
    *,
    repo_id: int = 1,
    stars: int = 0,
    topics: list[str] | None = None,
    description: str | None = None,
) -> Repository:
    return Repository(
        id=repo_id,
        full_name=f"{owner}/{name}",
        name=name,
        owner=owner,
        html_url=f"https://github.com/{owner}/{name}",
        stars=stars,
        topics=topics or [],
        description=description,
    )


class FakeClient:
    """Stands in for GitHubClient: maps query substring -> raw API items."""

    def __init__(self, responses: dict[str, list[dict]], fail: set[str] | None = None) -> None:
        self.responses = responses
        self.fail = fail or set()
        self.queries: list[str] = []

    def search_repositories(self, query: str, *, per_page: int = 50, sort: str = "best-match"):
        self.queries.append(query)
        for marker in self.fail:
            if marker in query:
                from droidtree.core.github import GitHubError

                raise GitHubError(f"boom: {query}")
        for marker, items in self.responses.items():
            if marker in query:
                return items
        return []


def api_item(repo_id: int, full_name: str, **extra) -> dict:
    owner = full_name.split("/", 1)[0]
    item = {
        "id": repo_id,
        "full_name": full_name,
        "name": full_name.split("/", 1)[1],
        "owner": {"login": owner},
        "html_url": f"https://github.com/{full_name}",
        "description": extra.pop("description", None),
        "stargazers_count": 0,
        "forks_count": 0,
        "archived": False,
        "fork": False,
        "topics": [],
        "default_branch": "main",
    }
    item.update(extra)
    return item


# ---------------------------------------------------------------- unit helpers


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("android_device_nothing_garnet", RepoKind.DEVICE_TREE),
        ("device_xiaomi_garnet", RepoKind.DEVICE_TREE),
        ("android_kernel_nothing_sm7325", RepoKind.KERNEL),
        ("kernel_xiaomi_garnet", RepoKind.KERNEL),
        ("proprietary_vendor_nothing_garnet", RepoKind.VENDOR),
        ("vendor_nothing_garnet", RepoKind.VENDOR),
        ("random_scripts", RepoKind.OTHER),
    ],
)
def test_classify_by_name(name: str, expected: RepoKind) -> None:
    assert classify_repository(name) is expected


def test_classify_uses_topics_when_name_is_ambiguous() -> None:
    assert classify_repository("garnet", ["android-kernel"]) is RepoKind.KERNEL
    assert classify_repository("garnet", ["device-tree"]) is RepoKind.DEVICE_TREE
    assert classify_repository("garnet", ["proprietary-vendor"]) is RepoKind.VENDOR


def test_detect_rom_project() -> None:
    assert detect_rom_project("LineageOS") == "LineageOS"
    assert detect_rom_project("crdroidandroid") == "crDroid"
    assert detect_rom_project("some-random-person") is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("android_device_nothing_garnet", "nothing"),
        ("device_xiaomi_garnet", "xiaomi"),
        ("vendor_xiaomi_garnet", "xiaomi"),
        ("proprietary_vendor_xiaomi_garnet", "xiaomi"),
        ("android_device_nothing_Spacewar", "nothing"),
        ("garnet-notes", None),
        ("android_device_xiaomi_garnet_extra", None),
    ],
)
def test_vendor_from_repo_name(name: str, expected: str | None) -> None:
    assert vendor_from_repo_name(name, "garnet" if "garnet" in name.lower() else "spacewar") == expected


def test_infer_device_info_picks_most_cited_vendor() -> None:
    repos = [
        make_repo("android_device_xiaomi_garnet", repo_id=1),
        make_repo("vendor_xiaomi_garnet", "org", repo_id=2),
        make_repo("android_device_nothing_garnet", "other", repo_id=3),
    ]
    info = infer_device_info("garnet", repos)
    assert info.manufacturer == "xiaomi"
    assert len(info.evidence) == 3
    assert info.manufacturer_inferred is True


def test_infer_device_info_without_evidence() -> None:
    info = infer_device_info("garnet", [make_repo("garnet-notes")])
    assert info.manufacturer is None
    assert info.evidence == []


@pytest.mark.parametrize("bad", ["", "   ", "foo bar", "../etc", "a;b"])
def test_normalize_codename_rejects_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        normalize_codename(bad)


def test_normalize_codename_strips() -> None:
    assert normalize_codename("  garnet ") == "garnet"


def test_build_queries_cover_all_kinds() -> None:
    queries = build_queries("garnet")
    joined = " ".join(queries)
    for word in ("device", "kernel", "vendor", "garnet"):
        assert word in joined


# ------------------------------------------------------------------- discovery


def test_discover_dedups_and_classifies() -> None:
    items = [
        api_item(1, "LineageOS/android_device_nothing_garnet", stargazers_count=50),
        api_item(2, "someone/proprietary_vendor_nothing_garnet"),
        api_item(3, "someone/kernel_nothing_garnet"),
        api_item(4, "someone/garnet-notes"),
        api_item(5, "someone/random"),
    ]
    client = FakeClient({"device": items[:2] + items[3:4], "kernel": items, "vendor": items, "topics": items})
    result = discover_device("garnet", client)

    assert len(result.repositories) == 5  # deduplicated by id
    assert [r.kind for r in result.repositories] == [
        RepoKind.DEVICE_TREE,
        RepoKind.KERNEL,
        RepoKind.VENDOR,
        RepoKind.OTHER,
        RepoKind.OTHER,
    ]
    lineage = result.repositories[0]
    assert lineage.rom_project == "LineageOS"
    assert lineage.stars == 50
    assert result.device.manufacturer == "nothing"
    assert not result.errors


def test_discover_records_query_errors_and_keeps_going() -> None:
    items = [api_item(1, "someone/android_device_garnet")]
    client = FakeClient({"topics": items}, fail={"description kernel"})
    result = discover_device("garnet", client)
    assert len(result.repositories) == 1
    assert len(result.errors) == 1
    assert "boom" in result.errors[0]
    assert result.fatal_error is None


def test_discover_stops_on_rate_limit() -> None:
    from droidtree.core.github import GitHubRateLimitError

    class RateLimited(FakeClient):
        def search_repositories(self, query, **kwargs):
            self.queries.append(query)
            raise GitHubRateLimitError("rate limited")

    client = RateLimited({})
    result = discover_device("garnet", client)
    assert len(client.queries) == 1  # stopped after the first failure
    assert result.errors == ["rate limited"]
    assert result.fatal_error == "rate limited"
    assert result.repositories == []
