"""Simple JSON file cache for GitHub API responses.

Why a file cache instead of an in-memory dict?  CLI commands are short-lived
processes: an in-memory cache dies when the process exits, so every repeated
search would hit the GitHub API again.  Files in ``~/.droidtree/cache`` survive
between runs and protect the strict (and small) GitHub rate limits.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any


class JsonCache:
    """Namespace-based cache of JSON-serialisable values with per-entry TTL."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, namespace: str, key: str) -> Path:
        # Namespaces become directory names, so restrict them to safe characters.
        if not re.fullmatch(r"[A-Za-z0-9_-]+", namespace):
            raise ValueError(f"Invalid cache namespace: {namespace!r}")
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.root / namespace / f"{digest}.json"

    def get(self, namespace: str, key: str) -> Any | None:
        """Return the cached value, or ``None`` if missing, expired or corrupt."""
        path = self._path(namespace, key)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or payload.get("expires_at", 0) < time.time():
            return None
        return payload.get("data")

    def set(self, namespace: str, key: str, value: Any, ttl: float) -> None:
        """Store ``value`` for ``ttl`` seconds. Cache failures never break the app."""
        path = self._path(namespace, key)
        payload = {"expires_at": time.time() + ttl, "data": value}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(path)  # atomic on POSIX: readers never see half-written JSON
        except OSError:
            pass
