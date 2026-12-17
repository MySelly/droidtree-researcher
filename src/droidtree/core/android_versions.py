"""Pure helpers for interpreting Android version information.

Branch naming conventions differ between ROM projects:
- LineageOS: ``lineage-20`` (Android 13) … ``lineage-23.2`` (Android 16),
  ``lineage-24.0`` (Android 17): Android version = major - 7.
- crDroid: numeric branches such as ``14.0``, ``15.0``, ``16.0``, ``17.0``.
- Evolution X: AOSP dessert codenames ``udc`` (14), ``vic`` (15), ``bka`` (16),
  ``cnb`` (17).
- Generic: ``android-15``, ``a15``, ``v15``, ``15.0`` …
"""

from __future__ import annotations

import re

MIN_ANDROID = 9
MAX_ANDROID = 20

# Newest Android version represented in our branch/version tables (Android 17
# branches are observed in LineageOS/crDroid/Evolution X repositories).
NEWEST_TRACKED_ANDROID = 17

# Approximate API level -> Android release mapping (used only for explanatory
# notes such as PRODUCT_SHIPPING_API_LEVEL; never as a build-target source).
API_LEVEL_TO_ANDROID: dict[int, int] = {
    28: 9,
    29: 10,
    30: 11,
    31: 12,
    32: 12,
    33: 13,
    34: 14,
    35: 15,
    36: 16,
}

EVOLUTION_X_CODENAMES: dict[str, tuple[int, str]] = {
    "udc": (14, "Upside Down Cake"),
    "vic": (15, "Vanilla Ice Cream"),
    "bka": (16, "Baklava"),
    "cnb": (17, "Cinnamon Bun"),
}

_LINEAGE_RE = re.compile(r"^lineage(?:os)?[-_](\d{2})(?:\.\d+)?(?:[-_].*)?$")
_EVO_RE = re.compile(r"^(udc|vic|bka|cnb)(?:[-_].*)?$")
_PREFIXED_RE = re.compile(
    r"^(?:crdroid|android|aosp|pixelos|evolution[-_]?x|evolution|arrow|aospa|"
    r"risingos|derp|and|v|a)[-_.]?(\d{2})(?:\.\d+)?(?:[-_].*)?$"
)
_NUMERIC_RE = re.compile(r"^(\d{2})(?:\.\d+)?(?:[-_].*)?$")


def android_version_label(version: int | None) -> str:
    """Human label such as ``Android 15``."""
    return f"Android {version}" if version is not None else "unknown Android version"


def _valid(version: int) -> bool:
    return MIN_ANDROID <= version <= MAX_ANDROID


def infer_android_version_from_branch(branch: str) -> tuple[int | None, str | None]:
    """Infer the Android version from a branch name.

    Returns ``(version, explanation)`` or ``(None, None)`` when the branch name
    does not follow a recognised convention.
    """
    name = branch.strip().lower()

    match = _LINEAGE_RE.match(name)
    if match:
        major = int(match.group(1))
        version = major - 7
        if _valid(version):
            return version, (
                f"LineageOS branch numbering: lineage-{major} corresponds to Android {version}"
            )

    match = _EVO_RE.match(name)
    if match:
        version, dessert = EVOLUTION_X_CODENAMES[match.group(1)]
        return version, (
            f"Evolution X dessert codename '{match.group(1)}' = {dessert} → Android {version}"
        )

    match = _PREFIXED_RE.match(name)
    if match:
        version = int(match.group(1))
        if _valid(version):
            return version, f"Branch name '{branch}' encodes Android {version}"

    match = _NUMERIC_RE.match(name)
    if match:
        version = int(match.group(1))
        if _valid(version):
            return version, f"Numeric branch name '{branch}' encodes Android {version}"

    return None, None


def android_version_from_api_level(api_level: int) -> int | None:
    """Map an SDK API level to its Android release, when known."""
    return API_LEVEL_TO_ANDROID.get(api_level)
