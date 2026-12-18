"""Analyze Android device tree, kernel and vendor repositories.

All parsing functions are pure (text in → values out) so they are easy to test;
``analyze_repository`` only adds the fetching/orchestration around them.
"""

from __future__ import annotations

import re
from collections import Counter

from droidtree.analyzers.version_detection import REPO_NAME_RE, parse_android_products
from droidtree.core.github import GitHubClient, GitHubError
from droidtree.models.analysis import RepositoryAnalysis
from droidtree.models.version import VersionReport

# Files we try at the repository root. Missing files are simply skipped (404s
# are cached), so a single uniform list covers device trees, kernels and
# vendor repositories.
_CANDIDATE_FILES = (
    "AndroidProducts.mk",
    "BoardConfig.mk",
    "device.mk",
    "lineage_device.mk",
    "vendorsetup.sh",
    "proprietary-files.txt",
    "Android.bp",
    "Android.mk",
    "Makefile",
    "BoardConfigVendor.mk",
)
_MAX_PRODUCT_FILES = 4
_MAX_FILES = len(_CANDIDATE_FILES) + _MAX_PRODUCT_FILES
_MAX_LISTED_MODULES = 100

_BOARD_KEYS = (
    "TARGET_BOARD_PLATFORM",
    "TARGET_BOARD_PLATFORM_GPU",
    "TARGET_ARCH",
    "TARGET_ARCH_VARIANT",
    "TARGET_2ND_ARCH",
    "TARGET_2ND_ARCH_VARIANT",
    "TARGET_CPU_ABI",
    "TARGET_CPU_ABI2",
    "TARGET_KERNEL_SOURCE",
    "TARGET_KERNEL_CONFIG",
    "TARGET_KERNEL_CLANG_VERSION",
    "BOARD_KERNEL_IMAGE_NAME",
    "TARGET_KERNEL_NO_GCC",
)

_ROM_INHERIT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("vendor/lineage/", "LineageOS"),
    ("vendor/crdroid/", "crDroid"),
    ("vendor/evolution/", "Evolution X"),
    ("vendor/evolutionx/", "Evolution X"),
    ("vendor/pixelos/", "PixelOS"),
    ("vendor/aosp/", "AOSP"),
    ("vendor/arrow/", "ArrowOS"),
    ("vendor/derp/", "DerpFest"),
    ("vendor/aicp/", "AICP"),
)

_ROM_PREFIX_PATTERNS: tuple[tuple[str, str], ...] = (
    ("lineage_", "LineageOS"),
    ("crdroid_", "crDroid"),
    ("evolution_", "Evolution X"),
    ("aosp_", "AOSP"),
    ("pixelos_", "PixelOS"),
    ("arrow_", "ArrowOS"),
    ("derp_", "DerpFest"),
)

_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.]*)\s*(:=|::=|\?=|\+=|=)\s*(.*?)\s*$")
_INLINE_COMMENT_RE = re.compile(r"\s#.*$")
# Greedy path match so nested make variables like $(SRC_TARGET_DIR) survive.
_INHERIT_PRODUCT_RE = re.compile(
    r"\$\(call\s+inherit-product(?:-if-exists)?\s*,\s*(.+)\)"
)
_LUNCH_COMBO_RE = re.compile(r"^\s*add_lunch_combo\s+(\S+)")
_BP_NAME_RE = re.compile(r'\bname\s*:\s*"([^"]+)"')
# Any top-level Soong block: `<module_type> {`. Counting generically avoids
# maintaining a list of every Blueprint module type (install_symlink, etc.).
_BP_BLOCK_RE = re.compile(r"^([a-z][a-zA-Z0-9_]*)\s*\{", re.M)
_NON_MODULE_BLOCKS = {"soong_namespace", "soong_config_module_type"}
_MK_MODULE_RE = re.compile(r"\bLOCAL_MODULE\s*[:?+]?=\s*([^\s#]+)")
_KERNEL_VERSION_RE = re.compile(r"^VERSION[ \t]*=[ \t]*(\d+)", re.M)
_KERNEL_PATCHLEVEL_RE = re.compile(r"^PATCHLEVEL[ \t]*=[ \t]*(\d+)", re.M)
_KERNEL_SUBLEVEL_RE = re.compile(r"^SUBLEVEL[ \t]*=[ \t]*(\d+)", re.M)
_KERNEL_EXTRA_RE = re.compile(r"^EXTRAVERSION[ \t]*=[ \t]*(.*)$", re.M)
_KERNEL_NAME_RE = re.compile(r"^NAME[ \t]*=[ \t]*(.+)$", re.M)
_SOONG_NAMESPACE_RE = re.compile(r"\bsoong_namespace\s*\{")


# ---------------------------------------------------------------- pure parsers


def _join_continuations(text: str) -> list[str]:
    """Join shell/make backslash-continued lines into logical lines."""
    logical: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if buffer:
            line = f"{buffer} {line.strip()}"
            buffer = ""
        if line.endswith("\\"):
            buffer = line[:-1].rstrip()
            continue
        logical.append(line)
    if buffer:
        logical.append(buffer)
    return logical


def parse_makefile_assignments(text: str) -> dict[str, str]:
    """Parse simple ``NAME := value`` assignments from a makefile.

    Supports ``=``, ``:=``, ``::=``, ``?=`` and ``+=`` as well as backslash
    line continuations.  Make functions and conditionals are not evaluated —
    values are returned literally, which is enough for metadata extraction.
    """
    values: dict[str, str] = {}
    for line in _join_continuations(text):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        stripped = _INLINE_COMMENT_RE.sub("", stripped)
        match = _ASSIGN_RE.match(stripped)
        if not match:
            continue
        name, operator, value = match.groups()
        value = value.strip()
        if operator == "+=":
            existing = values.get(name, "")
            values[name] = f"{existing} {value}".strip()
        elif operator == "?=":
            values.setdefault(name, value)
        else:
            values[name] = value
    return values


def parse_inherit_products(text: str) -> list[str]:
    """Extract paths from ``$(call inherit-product, path)`` calls."""
    paths: list[str] = []
    for line in _join_continuations(text):
        for match in _INHERIT_PRODUCT_RE.finditer(line):
            path = match.group(1).strip()
            if path and path not in paths:
                paths.append(path)
    return paths


def _resolve_simple_variable(value: str | None, *scopes: dict[str, str]) -> str | None:
    """Resolve values like ``$(BOARD_SHIPPING_API_LEVEL)`` through parsed vars."""
    if value is None:
        return None
    current = value.strip()
    for _ in range(4):
        match = re.fullmatch(r"\$\(([A-Za-z_][A-Za-z0-9_]*)\)", current)
        if not match:
            return current
        name = match.group(1)
        resolved = next((scope[name] for scope in scopes if name in scope), None)
        if resolved is None:
            return current
        current = resolved.strip()
    return current


def parse_lunch_targets(
    android_products_text: str | None, vendorsetup_text: str | None
) -> list[str]:
    """Collect lunch targets from AndroidProducts.mk and vendorsetup.sh."""
    targets: list[str] = []
    if android_products_text:
        values = parse_makefile_assignments(android_products_text)
        for target in values.get("COMMON_LUNCH_CHOICES", "").split():
            if target not in targets:
                targets.append(target)
    if vendorsetup_text:
        for line in vendorsetup_text.splitlines():
            match = _LUNCH_COMBO_RE.match(line)
            if match and match.group(1) not in targets:
                targets.append(match.group(1))
    return targets


def parse_proprietary_files(text: str) -> tuple[int, list[str]]:
    """Count proprietary-files.txt entries and their top path prefixes."""
    count = 0
    prefixes: Counter[str] = Counter()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        count += 1
        entry = line.lstrip("-").split("|", 1)[0].strip()
        parts = entry.split("/")
        if parts[0] == "vendor" and len(parts) >= 2:
            prefixes["/".join(parts[:2])] += 1
        elif parts and parts[0]:
            prefixes[parts[0]] += 1
    return count, [prefix for prefix, _ in prefixes.most_common(20)]


def parse_android_bp(text: str) -> tuple[int, list[str], bool]:
    """Extract module names/count and soong_namespace usage from Android.bp."""
    names = _BP_NAME_RE.findall(text)
    block_types = _BP_BLOCK_RE.findall(text)
    module_count = sum(1 for block in block_types if block not in _NON_MODULE_BLOCKS)
    soong_namespace = bool(_SOONG_NAMESPACE_RE.search(text))
    return module_count, names, soong_namespace


def parse_android_mk(text: str) -> tuple[int, list[str]]:
    """Extract LOCAL_MODULE names/count from Android.mk."""
    names = [name.strip('"') for name in _MK_MODULE_RE.findall(text)]
    return len(names), names


def parse_kernel_makefile(text: str) -> tuple[str | None, str | None]:
    """Extract kernel version and release name from a top-level Makefile."""
    version_match = _KERNEL_VERSION_RE.search(text)
    patch_match = _KERNEL_PATCHLEVEL_RE.search(text)
    if not version_match or not patch_match:
        return None, None

    version = f"{version_match.group(1)}.{patch_match.group(1)}"
    sublevel = _KERNEL_SUBLEVEL_RE.search(text)
    if sublevel:
        version += f".{sublevel.group(1)}"
    extra = _KERNEL_EXTRA_RE.search(text)
    if extra and extra.group(1).strip():
        version += extra.group(1).strip()
    name = _KERNEL_NAME_RE.search(text)
    release_name = name.group(1).strip() if name else None
    return version, release_name


def detect_rom_flavor(
    inherit_products: list[str],
    product_name: str | None,
    product_files: list[str],
) -> tuple[str | None, list[str], list[str]]:
    """Detect the ROM flavor from inherited makefiles and product naming."""
    candidates: list[tuple[str, str]] = []

    for inherited in inherit_products:
        lowered = inherited.lower()
        for prefix, flavor in _ROM_INHERIT_PATTERNS:
            if lowered.startswith(prefix):
                candidates.append((flavor, f"inherits '{inherited}'"))
                break

    names = [product_name] if product_name else []
    names.extend(product_files)
    for name in names:
        lowered = (name or "").lower()
        for prefix, flavor in _ROM_PREFIX_PATTERNS:
            if lowered.startswith(prefix):
                candidates.append((flavor, f"product naming '{name}'"))
                break

    if not candidates:
        return None, [], []

    evidence: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    for flavor, why in candidates:
        if (flavor, why) not in seen_pairs:
            seen_pairs.add((flavor, why))
            evidence.append(f"{flavor}: {why}")

    flavor_counts = Counter(flavor for flavor, _ in candidates)
    chosen = sorted(flavor_counts.items(), key=lambda item: (-item[1], item[0]))[0][0]
    notes: list[str] = []
    if len(flavor_counts) > 1:
        notes.append(
            "Conflicting ROM indicators found ("
            + ", ".join(sorted(flavor_counts))
            + f"); using '{chosen}' as the most frequent indicator."
        )
    return chosen, evidence, notes


# -------------------------------------------------------------------- analysis


def analyze_repository(
    full_name: str,
    client: GitHubClient,
    *,
    branch: str | None = None,
    version_report: VersionReport | None = None,
) -> RepositoryAnalysis:
    """Fetch build files and extract a technical profile of the repository."""
    if not REPO_NAME_RE.fullmatch(full_name):
        raise ValueError(f"Invalid repository name {full_name!r}: expected owner/name")

    repo_data = client.get_repository(full_name)
    selected = branch or repo_data.get("default_branch")
    if not selected:
        raise GitHubError(
            f"Repository {full_name} has no default branch; pass --branch to analyze."
        )

    notes: list[str] = []
    files: dict[str, str] = {}
    attempted = 0

    def fetch(path: str) -> str | None:
        nonlocal attempted
        if path in files or attempted >= _MAX_FILES:
            return files.get(path)
        attempted += 1
        try:
            text = client.get_raw_file(full_name, selected, path)
        except GitHubError as exc:
            notes.append(f"Could not fetch {path}: {exc}")
            return None
        if text is not None:
            files[path] = text
        return text

    android_products = fetch("AndroidProducts.mk")
    product_files: list[str] = []
    if android_products:
        product_files = parse_android_products(android_products)[:_MAX_PRODUCT_FILES]
        for product_file in product_files:
            fetch(product_file)
    for candidate in _CANDIDATE_FILES:
        fetch(candidate)

    board_text = files.get("BoardConfig.mk", "")
    board = parse_makefile_assignments(board_text)

    # Product identity: device.mk first, product makefiles can override.
    product_vars: dict[str, str] = {}
    if "device.mk" in files:
        product_vars.update(parse_makefile_assignments(files["device.mk"]))
    for product_file in product_files:
        if product_file in files:
            product_vars.update(parse_makefile_assignments(files[product_file]))
    if "lineage_device.mk" in files:
        for key, value in parse_makefile_assignments(files["lineage_device.mk"]).items():
            product_vars.setdefault(key, value)

    inherit_products: list[str] = []
    for name in ("device.mk", "lineage_device.mk", *product_files):
        if name in files:
            for path in parse_inherit_products(files[name]):
                if path not in inherit_products:
                    inherit_products.append(path)

    lunch_targets = parse_lunch_targets(
        files.get("AndroidProducts.mk"), files.get("vendorsetup.sh")
    )

    rom_flavor, rom_evidence, rom_notes = detect_rom_flavor(
        inherit_products, product_vars.get("PRODUCT_NAME"), product_files
    )
    notes.extend(rom_notes)

    shipping_api: int | None = None
    shipping_raw = _resolve_simple_variable(
        product_vars.get("PRODUCT_SHIPPING_API_LEVEL")
        or board.get("PRODUCT_SHIPPING_API_LEVEL")
        or product_vars.get("BOARD_SHIPPING_API_LEVEL")
        or board.get("BOARD_SHIPPING_API_LEVEL"),
        product_vars,
        board,
    )
    if shipping_raw and shipping_raw.isdigit():
        shipping_api = int(shipping_raw)

    kernel_configs = board.get("TARGET_KERNEL_CONFIG", "").split()
    if not kernel_configs and "TARGET_KERNEL_CONFIGS" in board:
        kernel_configs = board["TARGET_KERNEL_CONFIGS"].split()

    kernel_version, kernel_release_name = (None, None)
    if "Makefile" in files:
        kernel_version, kernel_release_name = parse_kernel_makefile(files["Makefile"])

    abis: list[str] = []
    for key in ("TARGET_CPU_ABI", "TARGET_CPU_ABI2"):
        for abi in board.get(key, "").split():
            if abi not in abis:
                abis.append(abi)

    proprietary_count: int | None = None
    proprietary_prefixes: list[str] = []
    if "proprietary-files.txt" in files:
        proprietary_count, proprietary_prefixes = parse_proprietary_files(
            files["proprietary-files.txt"]
        )

    bp_count, bp_names, soong_namespace = (0, [], False)
    if "Android.bp" in files:
        bp_count, bp_names, soong_namespace = parse_android_bp(files["Android.bp"])
    mk_count, mk_names = (0, [])
    if "Android.mk" in files:
        mk_count, mk_names = parse_android_mk(files["Android.mk"])

    build_config = {key: board[key] for key in _BOARD_KEYS if key in board}

    return RepositoryAnalysis(
        repository=full_name,
        branch=selected,
        files_fetched=sorted(files),
        codename=product_vars.get("PRODUCT_DEVICE"),
        manufacturer=product_vars.get("PRODUCT_MANUFACTURER"),
        brand=product_vars.get("PRODUCT_BRAND"),
        model=product_vars.get("PRODUCT_MODEL"),
        product_name=product_vars.get("PRODUCT_NAME"),
        characteristics=product_vars.get("PRODUCT_CHARACTERISTICS"),
        lunch_targets=lunch_targets,
        shipping_api_level=shipping_api,
        soc_platform=board.get("TARGET_BOARD_PLATFORM"),
        soc_platform_gpu=board.get("TARGET_BOARD_PLATFORM_GPU"),
        target_arch=board.get("TARGET_ARCH"),
        target_arch_variant=board.get("TARGET_ARCH_VARIANT"),
        secondary_arch=board.get("TARGET_2ND_ARCH"),
        abis=abis,
        kernel_source=board.get("TARGET_KERNEL_SOURCE"),
        kernel_configs=kernel_configs,
        kernel_clang_version=board.get("TARGET_KERNEL_CLANG_VERSION"),
        kernel_image_name=board.get("BOARD_KERNEL_IMAGE_NAME"),
        kernel_version=kernel_version,
        kernel_release_name=kernel_release_name,
        rom_flavor=rom_flavor,
        rom_evidence=rom_evidence,
        inherit_product=inherit_products,
        proprietary_file_count=proprietary_count,
        proprietary_path_prefixes=proprietary_prefixes,
        android_bp_module_count=bp_count,
        android_bp_modules=bp_names[:_MAX_LISTED_MODULES],
        android_mk_module_count=mk_count,
        android_mk_modules=mk_names[:_MAX_LISTED_MODULES],
        soong_namespace=soong_namespace,
        build_config=build_config,
        version=version_report,
        notes=notes,
    )
