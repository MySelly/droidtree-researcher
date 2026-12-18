"""Models for repository technical analysis (device tree, kernel, vendor)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from droidtree.models.version import VersionReport


class RepositoryAnalysis(BaseModel):
    """Technical facts extracted from Android build configuration files."""

    repository: str
    branch: str
    files_fetched: list[str] = Field(default_factory=list)

    # Device / product identity
    codename: str | None = None
    manufacturer: str | None = None
    brand: str | None = None
    model: str | None = None
    product_name: str | None = None
    characteristics: str | None = None
    lunch_targets: list[str] = Field(default_factory=list)
    shipping_api_level: int | None = None

    # Platform / architecture
    soc_platform: str | None = None
    soc_platform_gpu: str | None = None
    target_arch: str | None = None
    target_arch_variant: str | None = None
    secondary_arch: str | None = None
    abis: list[str] = Field(default_factory=list)

    # Kernel references (in a device tree) and kernel source facts
    kernel_source: str | None = None
    kernel_configs: list[str] = Field(default_factory=list)
    kernel_clang_version: str | None = None
    kernel_image_name: str | None = None
    kernel_version: str | None = None
    kernel_release_name: str | None = None

    # ROM / vendor configuration
    rom_flavor: str | None = None
    rom_evidence: list[str] = Field(default_factory=list)
    inherit_product: list[str] = Field(default_factory=list)
    proprietary_file_count: int | None = None
    proprietary_path_prefixes: list[str] = Field(default_factory=list)

    # Android.bp / Android.mk modules
    android_bp_module_count: int = 0
    android_bp_modules: list[str] = Field(default_factory=list)
    android_mk_module_count: int = 0
    android_mk_modules: list[str] = Field(default_factory=list)
    soong_namespace: bool = False

    # Selected raw build variables for reference
    build_config: dict[str, str] = Field(default_factory=dict)

    version: VersionReport | None = None
    notes: list[str] = Field(default_factory=list)
