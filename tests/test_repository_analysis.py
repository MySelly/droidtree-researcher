"""Tests for device tree / kernel / vendor build file analysis."""

from droidtree.analyzers.repository_analysis import (
    analyze_repository,
    detect_rom_flavor,
    parse_android_bp,
    parse_android_mk,
    parse_inherit_products,
    parse_kernel_makefile,
    parse_lunch_targets,
    parse_makefile_assignments,
    parse_proprietary_files,
)

BOARD_CONFIG = """
# Board config
TARGET_ARCH := arm64
TARGET_ARCH_VARIANT := armv8-2a-dotprod
TARGET_CPU_ABI := arm64-v8a
TARGET_CPU_ABI2 :=
TARGET_2ND_ARCH := arm
TARGET_2ND_ARCH_VARIANT := armv8-2a
TARGET_BOARD_PLATFORM := lahaina
TARGET_BOARD_PLATFORM_GPU := qcom-adreno650
TARGET_KERNEL_SOURCE := kernel/nothing/sm7325
TARGET_KERNEL_CONFIG := vendor/lahaina-qgki_defconfig vendor/debugfs.config
TARGET_KERNEL_NO_GCC := true
TARGET_KERNEL_CLANG_VERSION := r596125
BOARD_KERNEL_IMAGE_NAME := Image
BOARD_KERNEL_CMDLINE := \\
    console=ttyMSM0,115200n8 \\
    androidboot.hardware=qcom
"""

DEVICE_MK = """
PRODUCT_SHIPPING_API_LEVEL := 31
PRODUCT_PACKAGES += foo \\
    bar
$(call inherit-product, $(SRC_TARGET_DIR)/product/core_64_bit.mk)
"""

LINEAGE_PRODUCT_MK = """
$(call inherit-product, device/nothing/Spacewar/device.mk)
$(call inherit-product, vendor/lineage/config/common_full_phone.mk)
PRODUCT_NAME := lineage_Spacewar
PRODUCT_DEVICE := Spacewar
PRODUCT_BRAND := Nothing
PRODUCT_MODEL := A063
PRODUCT_MANUFACTURER := Nothing
PRODUCT_CHARACTERISTICS := nosdcard
PRODUCT_BUILD_PROP_OVERRIDES += \\
    BuildFingerprint="Nothing/Spacewar/Spacewar:15/AQ3A.240929.001/2604161140:user/release-keys"
"""

ANDROID_PRODUCTS_MK = """
PRODUCT_MAKEFILES := \\
    $(LOCAL_DIR)/lineage_Spacewar.mk
COMMON_LUNCH_CHOICES := \\
    lineage_Spacewar-userdebug \\
    lineage_Spacewar-user
"""

PROPRIETARY_FILES = """
# comment
vendor/lib64/libfoo.so
-vendor/bin/hw/foo
system/etc/foo.xml
vendor/lib64/libbar.so|abc123
"""

ANDROID_BP = """
soong_namespace {
}

cc_library_shared {
    name: "libfoo",
    srcs: ["foo.c"],
}

cc_binary {
    name: "bar",
}
"""

ANDROID_MK = """
LOCAL_PATH := $(call my-dir)
include $(CLEAR_VARS)
LOCAL_MODULE := mkmod
include $(BUILD_SHARED_LIBRARY)
LOCAL_MODULE := mkmod2
"""

KERNEL_MAKEFILE = """
VERSION = 5
PATCHLEVEL = 10
SUBLEVEL = 198
EXTRAVERSION =
NAME = Baby Opossum Posse
"""


# ---------------------------------------------------------------- pure parsers


def test_parse_makefile_assignments_handles_operators_and_continuations() -> None:
    text = """
    A := one
    A += two
    B ?= default
    B ?= ignored
    C := \\
        multi \\
        line
    D = $(LOCAL_DIR)/x.mk # trailing comment
    """
    values = parse_makefile_assignments(text)
    assert values["A"] == "one two"
    assert values["B"] == "default"
    assert values["C"] == "multi line"
    assert values["D"] == "$(LOCAL_DIR)/x.mk"


def test_parse_inherit_products_keeps_nested_variables() -> None:
    paths = parse_inherit_products(DEVICE_MK + LINEAGE_PRODUCT_MK)
    assert "$(SRC_TARGET_DIR)/product/core_64_bit.mk" in paths
    assert "device/nothing/Spacewar/device.mk" in paths
    assert "vendor/lineage/config/common_full_phone.mk" in paths


def test_parse_lunch_targets_dedups_both_sources() -> None:
    targets = parse_lunch_targets(
        ANDROID_PRODUCTS_MK, "add_lunch_combo lineage_Spacewar-user\nadd_lunch_combo lineage_Spacewar-eng\n"
    )
    assert targets == [
        "lineage_Spacewar-userdebug",
        "lineage_Spacewar-user",
        "lineage_Spacewar-eng",
    ]


def test_parse_proprietary_files() -> None:
    count, prefixes = parse_proprietary_files(PROPRIETARY_FILES)
    assert count == 4
    assert prefixes[0] == "vendor/lib64"
    assert "vendor/bin" in prefixes
    assert "system" in prefixes


def test_parse_android_bp() -> None:
    count, names, soong_namespace = parse_android_bp(ANDROID_BP)
    assert count == 2
    assert names == ["libfoo", "bar"]
    assert soong_namespace is True


def test_parse_android_mk() -> None:
    count, names = parse_android_mk(ANDROID_MK)
    assert count == 2
    assert names == ["mkmod", "mkmod2"]


def test_parse_kernel_makefile() -> None:
    version, name = parse_kernel_makefile(KERNEL_MAKEFILE)
    assert version == "5.10.198"
    assert name == "Baby Opossum Posse"


def test_parse_kernel_makefile_extraversion() -> None:
    version, _ = parse_kernel_makefile("VERSION = 4\nPATCHLEVEL = 19\nSUBLEVEL = 1\nEXTRAVERSION =-rc1\n")
    assert version == "4.19.1-rc1"


def test_parse_kernel_makefile_without_version() -> None:
    assert parse_kernel_makefile("all:\n\techo hi\n") == (None, None)


def test_detect_rom_flavor_from_inherit_and_naming() -> None:
    flavor, evidence, notes = detect_rom_flavor(
        ["vendor/crdroid/config/common_full_phone.mk"], "crdroid_garnet", []
    )
    assert flavor == "crDroid"
    assert len(evidence) >= 2
    assert not notes


def test_detect_rom_flavor_conflict_is_noted() -> None:
    flavor, _, notes = detect_rom_flavor(
        ["vendor/lineage/config/common.mk", "vendor/pixelos/config/common.mk"], None, []
    )
    assert flavor in {"LineageOS", "PixelOS"}
    assert any("Conflicting ROM indicators" in note for note in notes)


def test_detect_rom_flavor_none() -> None:
    assert detect_rom_flavor(["vendor/custom/config/common.mk"], "custom_phone", []) == (None, [], [])


# ------------------------------------------------------------------ integration


class FakeAnalysisClient:
    def __init__(self, files: dict[str, str], default_branch: str = "lineage-22.2") -> None:
        self.files = files
        self.default_branch = default_branch
        self.requested: list[str] = []

    def get_repository(self, full_name: str) -> dict:
        return {"default_branch": self.default_branch}

    def get_raw_file(self, full_name: str, ref: str, path: str) -> str | None:
        self.requested.append(path)
        return self.files.get(path)


def spacewar_files() -> dict[str, str]:
    return {
        "AndroidProducts.mk": ANDROID_PRODUCTS_MK,
        "BoardConfig.mk": BOARD_CONFIG,
        "device.mk": DEVICE_MK,
        "lineage_Spacewar.mk": LINEAGE_PRODUCT_MK,
        "vendorsetup.sh": "add_lunch_combo lineage_Spacewar-eng\n",
        "proprietary-files.txt": PROPRIETARY_FILES,
        "Android.bp": ANDROID_BP,
        "Android.mk": ANDROID_MK,
    }


def test_analyze_device_tree_repository() -> None:
    client = FakeAnalysisClient(spacewar_files())
    analysis = analyze_repository("LineageOS/android_device_nothing_Spacewar", client)

    assert analysis.branch == "lineage-22.2"
    assert analysis.codename == "Spacewar"
    assert analysis.manufacturer == "Nothing"
    assert analysis.brand == "Nothing"
    assert analysis.model == "A063"
    assert analysis.product_name == "lineage_Spacewar"
    assert analysis.characteristics == "nosdcard"
    assert analysis.shipping_api_level == 31
    assert any(t.startswith("lineage_Spacewar-") for t in analysis.lunch_targets)
    assert "lineage_Spacewar-eng" in analysis.lunch_targets

    assert analysis.soc_platform == "lahaina"
    assert analysis.soc_platform_gpu == "qcom-adreno650"
    assert analysis.target_arch == "arm64"
    assert analysis.target_arch_variant == "armv8-2a-dotprod"
    assert analysis.secondary_arch == "arm"
    assert analysis.abis == ["arm64-v8a"]

    assert analysis.kernel_source == "kernel/nothing/sm7325"
    assert analysis.kernel_configs == ["vendor/lahaina-qgki_defconfig", "vendor/debugfs.config"]
    assert analysis.kernel_clang_version == "r596125"
    assert analysis.kernel_image_name == "Image"

    assert analysis.rom_flavor == "LineageOS"
    assert any("vendor/lineage/config/common_full_phone.mk" in e for e in analysis.rom_evidence)
    assert "vendor/lineage/config/common_full_phone.mk" in analysis.inherit_product
    assert "device/nothing/Spacewar/device.mk" in analysis.inherit_product

    assert analysis.proprietary_file_count == 4
    assert analysis.proprietary_path_prefixes[0] == "vendor/lib64"

    assert analysis.android_bp_module_count == 2
    assert analysis.android_bp_modules == ["libfoo", "bar"]
    assert analysis.soong_namespace is True
    assert analysis.android_mk_module_count == 2
    assert analysis.android_mk_modules == ["mkmod", "mkmod2"]

    assert analysis.build_config["TARGET_BOARD_PLATFORM"] == "lahaina"
    assert analysis.build_config["TARGET_KERNEL_SOURCE"] == "kernel/nothing/sm7325"
    assert "BoardConfig.mk" in analysis.files_fetched
    # Discontinuation lines are joined before assignment parsing.
    assert "BOARD_KERNEL_CMDLINE" not in analysis.build_config


def test_analyze_kernel_repository() -> None:
    client = FakeAnalysisClient({"Makefile": KERNEL_MAKEFILE}, default_branch="lineage-23.0")
    analysis = analyze_repository("LineageOS/android_kernel_xiaomi_sm7435", client)
    assert analysis.kernel_version == "5.10.198"
    assert analysis.kernel_release_name == "Baby Opossum Posse"
    assert analysis.soc_platform is None
    assert analysis.codename is None


def test_analyze_missing_optional_files_are_skipped() -> None:
    client = FakeAnalysisClient({}, default_branch="main")
    analysis = analyze_repository("o/r", client)
    assert analysis.files_fetched == []
    assert analysis.codename is None
    assert analysis.rom_flavor is None
    assert analysis.proprietary_file_count is None
    assert analysis.android_bp_module_count == 0


def test_analyze_invalid_repo_raises_value_error() -> None:
    client = FakeAnalysisClient({})
    try:
        analyze_repository("bad", client)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_parse_android_bp_counts_generic_module_types() -> None:
    text = 'soong_namespace {\n}\ninstall_symlink {\n    name: "sym1",\n}\nprebuilt_etc {\n    name: "cfg",\n}\n'
    count, names, soong_namespace = parse_android_bp(text)
    assert count == 2
    assert names == ["sym1", "cfg"]
    assert soong_namespace is True


def test_shipping_api_variable_is_resolved() -> None:
    files = spacewar_files()
    files["device.mk"] = (
        "BOARD_SHIPPING_API_LEVEL := 31\n"
        "PRODUCT_SHIPPING_API_LEVEL := $(BOARD_SHIPPING_API_LEVEL)\n"
    )
    analysis = analyze_repository("LineageOS/android_device_nothing_Spacewar", FakeAnalysisClient(files))
    assert analysis.shipping_api_level == 31
