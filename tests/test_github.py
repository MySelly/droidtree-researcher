"""Tests for GitHubClient using httpx.MockTransport (no real network)."""

from datetime import datetime, timezone

import httpx
import pytest

from droidtree.core.cache import JsonCache
from droidtree.core.github import (
    GitHubAuthError,
    GitHubClient,
    GitHubNetworkError,
    GitHubNotFoundError,
    GitHubRateLimitError,
)

SEARCH_PAYLOAD = {
    "total_count": 1,
    "items": [
        {
            "id": 42,
            "full_name": "LineageOS/android_device_nothing_garnet",
            "name": "android_device_nothing_garnet",
            "owner": {"login": "LineageOS"},
            "html_url": "https://github.com/LineageOS/android_device_nothing_garnet",
            "description": "Device tree",
            "stargazers_count": 123,
            "forks_count": 45,
            "created_at": "2023-01-01T00:00:00Z",
            "updated_at": "2024-06-01T00:00:00Z",
            "pushed_at": "2024-05-30T00:00:00Z",
            "archived": False,
            "fork": False,
            "default_branch": "lineage-22",
            "topics": ["android", "device-tree"],
            "language": "Makefile",
        }
    ],
}


def make_client(handler, **kwargs) -> GitHubClient:
    transport = httpx.MockTransport(handler)
    kwargs.setdefault("sleep", lambda _: None)
    return GitHubClient(transport=transport, **kwargs)


def test_search_returns_items_and_sends_auth(monkeypatch) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SEARCH_PAYLOAD)

    with make_client(handler, token="secret-token") as client:
        items = client.search_repositories("garnet in:name device")
        client.search_repositories("garnet in:name device")  # second call cached?

    assert len(items) == 1
    assert len(seen) == 2  # no cache passed -> both hit the API
    assert seen[0].headers["Authorization"] == "Bearer secret-token"
    assert seen[0].headers["User-Agent"] == "DroidTree-Researcher"
    assert seen[0].url.params["q"] == "garnet in:name device"
    assert seen[0].url.params["per_page"] == "50"


def test_cache_prevents_second_request(tmp_path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=SEARCH_PAYLOAD)

    cache = JsonCache(tmp_path)
    with make_client(handler, cache=cache) as client:
        first = client.search_repositories("garnet in:name device")
        second = client.search_repositories("garnet in:name device")
    assert calls == 1
    assert first == second


def test_refresh_bypasses_cache(tmp_path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=SEARCH_PAYLOAD)

    cache = JsonCache(tmp_path)
    with make_client(handler, cache=cache) as client:
        client.search_repositories("q")
    with make_client(handler, cache=cache, refresh=True) as client:
        client.search_repositories("q")
    assert calls == 2


def test_get_repository() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/LineageOS/android_device_nothing_garnet"
        return httpx.Response(200, json=SEARCH_PAYLOAD["items"][0])

    with make_client(handler) as client:
        data = client.get_repository("LineageOS/android_device_nothing_garnet")
    assert data["id"] == 42


def test_401_raises_auth_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Bad credentials"})

    with make_client(handler) as client:
        with pytest.raises(GitHubAuthError, match="Bad credentials"):
            client.search_repositories("q")


def test_404_raises_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    with make_client(handler) as client:
        with pytest.raises(GitHubNotFoundError):
            client.get_repository("nope/nope")


def test_rate_limit_403_raises_with_reset_time() -> None:
    reset = 2_000_000_000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
            json={"message": "API rate limit exceeded"},
        )

    with make_client(handler) as client:
        with pytest.raises(GitHubRateLimitError) as info:
            client.search_repositories("q")
    assert info.value.reset_at == datetime.fromtimestamp(reset, tz=timezone.utc)


def test_known_exhausted_limit_short_circuits_next_request() -> None:
    calls = 0
    reset = 2_000_000_000

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
            json={"message": "API rate limit exceeded"},
        )

    with make_client(handler) as client:
        with pytest.raises(GitHubRateLimitError):
            client.search_repositories("q1")
        with pytest.raises(GitHubRateLimitError):
            client.search_repositories("q2")
    assert calls == 1  # second call never reached the network


def test_retries_retryable_status_then_succeeds() -> None:
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json=SEARCH_PAYLOAD)

    with make_client(handler, sleep=sleeps.append) as client:
        items = client.search_repositories("q")
    assert len(items) == 1
    assert calls == 2
    assert sleeps == [2]


def test_network_error_after_retries() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectTimeout("timed out", request=request)

    with make_client(handler, max_retries=1) as client:
        with pytest.raises(GitHubNetworkError):
            client.search_repositories("q")
    assert calls == 2


def test_plain_403_is_auth_error_not_rate_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "Resource not accessible"})

    with make_client(handler) as client:
        with pytest.raises(GitHubAuthError):
            client.search_repositories("q")


# ------------------------------------------------------- branches/commits/raw


def test_get_branches_and_commits() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/branches"):
            return httpx.Response(200, json=[{"name": "main", "commit": {"sha": "abc"}}])
        return httpx.Response(
            200,
            json=[
                {
                    "sha": "abc",
                    "commit": {
                        "message": "first line\n\nbody",
                        "committer": {"date": "2024-01-02T03:04:05Z"},
                    },
                }
            ],
        )

    with make_client(handler) as client:
        branches = client.get_branches("o/r")
        commits = client.get_commits("o/r", ref="main", per_page=5)

    assert branches[0]["name"] == "main"
    assert commits[0]["sha"] == "abc"
    assert seen[0].url.path == "/repos/o/r/branches"
    assert seen[1].url.path == "/repos/o/r/commits"
    assert seen[1].url.params["sha"] == "main"
    assert seen[1].url.params["per_page"] == "5"


def test_get_raw_file_uses_raw_host_without_auth_and_caches(tmp_path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.host == "raw.githubusercontent.com"
        assert "Authorization" not in request.headers
        assert request.url.path == "/o/r/lineage-22.2/BoardConfig.mk"
        return httpx.Response(200, text="TARGET_BOARD_PLATFORM := lahaina\n")

    cache = JsonCache(tmp_path)
    with make_client(handler, token="secret", cache=cache) as client:
        first = client.get_raw_file("o/r", "lineage-22.2", "BoardConfig.mk")
        second = client.get_raw_file("o/r", "lineage-22.2", "BoardConfig.mk")
    assert first == "TARGET_BOARD_PLATFORM := lahaina\n"
    assert second == first
    assert calls == 1


def test_get_raw_file_404_is_none_and_cached(tmp_path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, text="Not Found")

    cache = JsonCache(tmp_path)
    with make_client(handler, cache=cache) as client:
        assert client.get_raw_file("o/r", "main", "missing.mk") is None
        assert client.get_raw_file("o/r", "main", "missing.mk") is None
    assert calls == 1
