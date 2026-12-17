"""Thin HTTPX client for the GitHub REST API.

Design notes:
- Sync HTTPX client: the CLI is synchronous; async would add complexity with
  no benefit for a handful of sequential, rate-limited requests.
- Every request goes through ``_get``, which centralises auth headers, error
  mapping, rate-limit handling, retries and caching.
- Tests inject an ``httpx.MockTransport`` so no test touches the network.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

import httpx

from droidtree.core.cache import JsonCache

API_BASE = "https://api.github.com"
RAW_BASE = "https://raw.githubusercontent.com"
USER_AGENT = "DroidTree-Researcher"

# Search results change slowly; a longer TTL saves precious search quota.
SEARCH_CACHE_TTL = 60 * 60  # 1 hour
REPO_CACHE_TTL = 24 * 60 * 60  # 24 hours
BRANCH_CACHE_TTL = 6 * 60 * 60  # 6 hours
COMMIT_CACHE_TTL = 6 * 60 * 60  # 6 hours
RAW_CACHE_TTL = 6 * 60 * 60  # 6 hours

RETRYABLE_STATUS = {502, 503, 504}


class GitHubError(Exception):
    """Base class for all GitHub client failures."""


class GitHubAuthError(GitHubError):
    """Bad, missing or insufficient credentials (HTTP 401/403)."""


class GitHubNotFoundError(GitHubError):
    """Repository or endpoint does not exist (HTTP 404)."""


class GitHubRateLimitError(GitHubError):
    """API rate limit exhausted."""

    def __init__(self, message: str, reset_at: datetime | None = None) -> None:
        super().__init__(message)
        self.reset_at = reset_at


class GitHubNetworkError(GitHubError):
    """Connection-level failure or timeout."""


class GitHubClient:
    """Minimal GitHub REST client with caching and rate-limit awareness."""

    def __init__(
        self,
        token: str | None = None,
        *,
        cache: JsonCache | None = None,
        refresh: bool = False,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
        max_retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            base_url=API_BASE,
            headers=headers,
            timeout=timeout,
            transport=transport,
        )
        # Separate client for raw.githubusercontent.com: the API token is not
        # needed there and must not be sent to a different host.
        self._raw_client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )
        self._cache = cache
        self._refresh = refresh
        self._max_retries = max_retries
        self._sleep = sleep
        self.rate_limit_remaining: int | None = None
        self.rate_limit_reset: datetime | None = None

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()
        self._raw_client.close()

    # ------------------------------------------------------------------ public

    def search_repositories(
        self, query: str, *, per_page: int = 50, sort: str = "best-match"
    ) -> list[dict[str, Any]]:
        """Search repositories; returns raw API item dictionaries."""
        params: dict[str, Any] = {"q": query, "per_page": per_page}
        if sort != "best-match":
            params["sort"] = sort
        cache_key = f"search:{query}:{per_page}:{sort}"
        return self._cached_get(
            "/search/repositories",
            params=params,
            cache_key=cache_key,
            ttl=SEARCH_CACHE_TTL,
            extract=lambda data: data["items"],
        )

    def get_repository(self, full_name: str) -> dict[str, Any]:
        """Fetch metadata for a single repository."""
        return self._cached_get(
            f"/repos/{full_name}",
            params=None,
            cache_key=f"repo:{full_name.lower()}",
            ttl=REPO_CACHE_TTL,
        )

    def get_branches(self, full_name: str, *, per_page: int = 100) -> list[dict[str, Any]]:
        """List branches (name and head commit SHA)."""
        return self._cached_get(
            f"/repos/{full_name}/branches",
            params={"per_page": per_page},
            cache_key=f"branches:{full_name.lower()}:{per_page}",
            ttl=BRANCH_CACHE_TTL,
        )

    def get_commits(
        self, full_name: str, ref: str | None = None, *, per_page: int = 1
    ) -> list[dict[str, Any]]:
        """List recent commits for ``ref`` (newest first)."""
        params: dict[str, Any] = {"per_page": per_page}
        if ref:
            params["sha"] = ref
        return self._cached_get(
            f"/repos/{full_name}/commits",
            params=params,
            cache_key=f"commits:{full_name.lower()}:{ref or 'default'}:{per_page}",
            ttl=COMMIT_CACHE_TTL,
        )

    def get_raw_file(self, full_name: str, ref: str, path: str) -> str | None:
        """Fetch a file's text from raw.githubusercontent.com, or ``None`` if 404.

        Raw content does not consume the REST API rate limit (and needs no
        token for public repositories), which makes it ideal for reading build
        files such as BoardConfig.mk.
        """
        cache_key = f"raw:{full_name.lower()}:{ref}:{path}"
        if self._cache is not None and not self._refresh:
            cached = self._cache.get("github_raw", cache_key)
            if isinstance(cached, dict) and "present" in cached:
                return cached.get("content") if cached["present"] else None

        url = f"{RAW_BASE}/{full_name}/{quote(ref, safe='')}/{path}"
        attempt = 0
        while True:
            try:
                response = self._raw_client.get(url)
            except httpx.HTTPError as exc:
                if attempt < self._max_retries:
                    attempt += 1
                    self._sleep(2 ** attempt)
                    continue
                raise GitHubNetworkError(
                    f"Network error fetching raw file {full_name}@{ref}/{path}: {exc}"
                ) from exc

            if response.status_code in RETRYABLE_STATUS and attempt < self._max_retries:
                attempt += 1
                self._sleep(2 ** attempt)
                continue

            if response.status_code == 404:
                self._cache_set_raw(cache_key, {"present": False, "content": None})
                return None
            if response.is_success:
                text = response.text
                self._cache_set_raw(cache_key, {"present": True, "content": text})
                return text
            raise GitHubError(
                f"Failed to fetch raw file {full_name}@{ref}/{path}: HTTP {response.status_code}"
            )

    def _cache_set_raw(self, cache_key: str, payload: dict[str, Any]) -> None:
        if self._cache is not None:
            self._cache.set("github_raw", cache_key, payload, RAW_CACHE_TTL)

    # ----------------------------------------------------------------- internal

    def _cached_get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None,
        cache_key: str,
        ttl: float,
        extract: Callable[[Any], Any] | None = None,
    ) -> Any:
        if self._cache is not None and not self._refresh:
            cached = self._cache.get("github", cache_key)
            if cached is not None:
                return cached
        data = self._get(path, params)
        value = extract(data) if extract is not None else data
        if self._cache is not None:
            self._cache.set("github", cache_key, value, ttl)
        return value

    def _get(self, path: str, params: dict[str, Any] | None) -> Any:
        attempt = 0
        while True:
            self._ensure_not_rate_limited()
            try:
                response = self._client.get(path, params=params)
            except httpx.HTTPError as exc:
                if attempt < self._max_retries:
                    attempt += 1
                    self._sleep(2 ** attempt)
                    continue
                raise GitHubNetworkError(f"Network error talking to GitHub: {exc}") from exc

            self._record_rate_limit(response)

            if response.status_code in RETRYABLE_STATUS and attempt < self._max_retries:
                attempt += 1
                self._sleep(2 ** attempt)
                continue

            if response.is_success:
                return response.json()

            raise self._error_from_response(response)

    def _record_rate_limit(self, response: httpx.Response) -> None:
        remaining = response.headers.get("x-ratelimit-remaining")
        if remaining is not None and remaining.isdigit():
            self.rate_limit_remaining = int(remaining)
        reset = response.headers.get("x-ratelimit-reset")
        if reset is not None and reset.isdigit():
            self.rate_limit_reset = datetime.fromtimestamp(int(reset), tz=timezone.utc)

    def _ensure_not_rate_limited(self) -> None:
        if self.rate_limit_remaining == 0 and self.rate_limit_reset is not None:
            if datetime.now(timezone.utc) < self.rate_limit_reset:
                raise GitHubRateLimitError(
                    self._rate_limit_message(self.rate_limit_reset),
                    reset_at=self.rate_limit_reset,
                )

    @staticmethod
    def _rate_limit_message(reset_at: datetime | None) -> str:
        when = reset_at.astimezone().strftime("%H:%M:%S") if reset_at else "later"
        return (
            "GitHub API rate limit reached. "
            f"Try again after {when}, set GITHUB_TOKEN for a higher limit, "
            "or reuse cached results (without --refresh)."
        )

    def _error_from_response(self, response: httpx.Response) -> GitHubError:
        status = response.status_code
        message = self._api_message(response)
        if status == 401:
            return GitHubAuthError(f"GitHub rejected the token (401): {message}")
        if status == 404:
            return GitHubNotFoundError(f"Not found on GitHub (404): {message}")
        if status in (403, 429) and (
            response.headers.get("x-ratelimit-remaining") == "0" or status == 429
        ):
            return GitHubRateLimitError(
                self._rate_limit_message(self.rate_limit_reset),
                reset_at=self.rate_limit_reset,
            )
        if status == 403:
            return GitHubAuthError(f"GitHub denied the request (403): {message}")
        return GitHubError(f"GitHub API error {status}: {message}")

    @staticmethod
    def _api_message(response: httpx.Response) -> str:
        try:
            data = response.json()
        except ValueError:
            return response.text.strip() or response.reason_phrase
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])
        return response.reason_phrase
