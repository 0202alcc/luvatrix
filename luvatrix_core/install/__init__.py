"""Installed-app registry, pinned SHA-256 snapshots, and editable workspace mode.

Stdlib-only package with zero eager platform or torch imports.
"""

from __future__ import annotations

from luvatrix_core.install.registry import (
    REGISTRY_FILENAME,
    REGISTRY_SCHEMA_VERSION,
    SNAPSHOTS_DIRNAME,
    AppAlreadyInstalledError,
    AppNotInstalledError,
    InstalledAppRecord,
    InstallRegistry,
    InstallRegistryError,
    ReapprovalRequiredError,
    UninstallResult,
    UpdatePlan,
    default_install_root_dir,
)
from luvatrix_core.install.snapshot import (
    INSTALL_METADATA_DIRNAME,
    INSTALL_METADATA_FILENAME,
    SNAPSHOT_IGNORE_NAMES,
    SNAPSHOT_SCHEMA_VERSION,
    InstallMode,
    SnapshotError,
    SnapshotIntegrityError,
    SnapshotRecord,
    SnapshotVerificationResult,
    create_editable_record,
    create_pinned_snapshot,
    is_valid_sha256_hex,
    read_install_provenance,
    verify_snapshot_integrity,
)

__all__ = [
    "AppAlreadyInstalledError",
    "AppNotInstalledError",
    "INSTALL_METADATA_DIRNAME",
    "INSTALL_METADATA_FILENAME",
    "InstallMode",
    "InstallRegistry",
    "InstallRegistryError",
    "InstalledAppRecord",
    "REGISTRY_FILENAME",
    "REGISTRY_SCHEMA_VERSION",
    "ReapprovalRequiredError",
    "SNAPSHOTS_DIRNAME",
    "SNAPSHOT_IGNORE_NAMES",
    "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotError",
    "SnapshotIntegrityError",
    "SnapshotRecord",
    "SnapshotVerificationResult",
    "UninstallResult",
    "UpdatePlan",
    "create_editable_record",
    "create_pinned_snapshot",
    "default_install_root_dir",
    "is_valid_sha256_hex",
    "read_install_provenance",
    "verify_snapshot_integrity",
]
