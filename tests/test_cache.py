"""Tests for the JSON file cache."""

import time

import pytest

from droidtree.core.cache import JsonCache


def test_set_and_get(tmp_path) -> None:
    cache = JsonCache(tmp_path)
    cache.set("github", "key", {"a": 1}, ttl=60)
    assert cache.get("github", "key") == {"a": 1}


def test_expired_entry_is_a_miss(tmp_path) -> None:
    cache = JsonCache(tmp_path)
    cache.set("github", "key", [1, 2], ttl=0)
    time.sleep(0.01)
    assert cache.get("github", "key") is None


def test_missing_entry_is_a_miss(tmp_path) -> None:
    cache = JsonCache(tmp_path)
    assert cache.get("github", "nope") is None


def test_corrupt_file_is_a_miss(tmp_path) -> None:
    cache = JsonCache(tmp_path)
    cache.set("github", "key", "value", ttl=60)
    path = cache._path("github", "key")
    path.write_text("{not json", encoding="utf-8")
    assert cache.get("github", "key") is None


def test_namespaces_are_isolated(tmp_path) -> None:
    cache = JsonCache(tmp_path)
    cache.set("a", "key", 1, ttl=60)
    cache.set("b", "key", 2, ttl=60)
    assert cache.get("a", "key") == 1
    assert cache.get("b", "key") == 2


def test_invalid_namespace_rejected(tmp_path) -> None:
    cache = JsonCache(tmp_path)
    with pytest.raises(ValueError):
        cache.get("../escape", "key")
